"""End-to-end Arrow Flight and Flight SQL tests against `iceblood serve` using pyarrow.flight and adbc_driver_flightsql."""
import os, pathlib, socket, subprocess, sys, tempfile, time, urllib.request
import pyarrow as pa
import pyarrow.flight as fl

try:
    import adbc_driver_flightsql.dbapi as flightsql
except ImportError:
    flightsql = None


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_ready(port, token=None, tls_ctx=None, timeout=15.0):
    scheme = "https" if tls_ctx else "http"
    url = f"{scheme}://127.0.0.1:{port}/v1/server"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        req = urllib.request.Request(url)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=1.0, context=tls_ctx) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"server on port {port} did not become ready")


def start_server(binary, folder, port, extra_args=(), token=None):
    env = dict(os.environ)
    if token:
        env["ICEBLOOD_TOKEN"] = token
    else:
        env.pop("ICEBLOOD_TOKEN", None)
    cmd = [binary, "serve", "--no-init", "--folder", folder, "--listen", f"127.0.0.1:{port}", *extra_args]
    return subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def test_core_flight(port):
    client = fl.FlightClient(f"grpc://127.0.0.1:{port}")
    # 1. Raw SQL GetFlightInfo + DoGet
    desc = fl.FlightDescriptor.for_command(b"SELECT 40 + 2 AS answer, 'hello' AS greeting, CAST(12.34 AS DECIMAL(10, 2)) AS price")
    info = client.get_flight_info(desc)
    assert info.schema.names == ["answer", "greeting", "price"], info.schema
    table = client.do_get(info.endpoints[0].ticket).read_all()
    assert table.to_pydict() == {"answer": [42], "greeting": ["hello"], "price": [table["price"][0].as_py()]}
    assert str(table["price"][0].as_py()) == "12.34"

    # 2. GetSchema
    sr = client.get_schema(desc)
    assert sr.schema.names == ["answer", "greeting", "price"]

    # 3. Direct DoGet with raw SQL ticket
    t2 = client.do_get(fl.Ticket(b"SELECT 1 AS a, 2 AS b")).read_all()
    assert t2.to_pydict() == {"a": [1], "b": [2]}

    # 4. Large streaming query exercising HTTP/2 flow control (WINDOW_UPDATE) across many frames/batches
    big_info = client.get_flight_info(fl.FlightDescriptor.for_command(
        b"SELECT i, 'payload-value-' || CAST(i AS VARCHAR) AS txt FROM generate_series(1, 150000) AS g(i)"
    ))
    big = client.do_get(big_info.endpoints[0].ticket).read_all()
    assert big.num_rows == 150000, f"expected 150000 rows, got {big.num_rows}"
    assert big["i"][0].as_py() == 1 and big["i"][-1].as_py() == 150000

    # 5. ListActions
    actions = [a.type for a in client.list_actions()]
    for expected in ("CreatePreparedStatement", "ClosePreparedStatement", "BeginTransaction", "EndTransaction", "CancelFlightInfo", "CancelQuery"):
        assert expected in actions, f"missing action {expected} in {actions}"

    # 6. Error propagation (bad SQL returns NOT_FOUND/FlightError, connection stays reusable)
    try:
        client.get_flight_info(fl.FlightDescriptor.for_command(b"SELECT * FROM nonexistent_table_xyz"))
        assert False, "expected FlightError for missing table"
    except (fl.FlightError, pa.ArrowException):
        pass
    ok_after = client.do_get(fl.Ticket(b"SELECT 99 AS ok")).read_all()
    assert ok_after.to_pydict() == {"ok": [99]}

    # 7. HTTP/1.1 still works on the exact same port!
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/server") as r:
        assert r.status == 200 and b"iceblood" in r.read()
    client.close()


def test_flightsql_adbc(port):
    if flightsql is None:
        print("skipping adbc_driver_flightsql checks (not installed)")
        return
    with flightsql.connect(f"grpc://127.0.0.1:{port}", autocommit=True) as conn:
        with conn.cursor() as cur:
            # 1. Basic query
            cur.execute("SELECT 10 AS a, 'ice' AS b, true AS flag")
            tbl = cur.fetch_arrow_table()
            assert tbl.to_pydict() == {"a": [10], "b": ["ice"], "flag": [True]}

            # 2. DML CREATE TABLE + INSERT + SELECT + UPDATE + DELETE
            cur.execute("CREATE TABLE items (id BIGINT, name VARCHAR)")
            cur.execute("INSERT INTO items VALUES (1, 'alpha'), (2, 'beta'), (3, 'gamma')")
            cur.execute("SELECT id, name FROM items ORDER BY id")
            assert cur.fetch_arrow_table().to_pydict() == {"id": [1, 2, 3], "name": ["alpha", "beta", "gamma"]}

            # 3. Prepared statement with bound parameters
            cur.execute("SELECT id, name FROM items WHERE id >= ? AND name != ? ORDER BY id", (2, "gamma"))
            assert cur.fetch_arrow_table().to_pydict() == {"id": [2], "name": ["beta"]}

            # 4. Flight SQL metadata (GetSqlInfo, GetCatalogs, GetDbSchemas, GetTables, GetTableTypes)
            info = conn.adbc_get_info()
            assert info["vendor_name"] == "iceblood", info

            objs = conn.adbc_get_objects().read_all()
            assert objs.num_rows >= 1

            # 5. Path FlightDescriptor + ListFlights + CancelFlightInfo
            fc = fl.FlightClient(f"grpc://127.0.0.1:{port}")
            flights = list(fc.list_flights())
            paths = [tuple(p.decode() for p in f.descriptor.path) for f in flights]
            assert ("items",) in paths, f"expected ('items',) in {paths}"
            path_info = fc.get_flight_info(fl.FlightDescriptor.for_path("items"))
            path_tbl = fc.do_get(path_info.endpoints[0].ticket).read_all()
            assert path_tbl.num_rows == 3
            cancel_info = fc.get_flight_info(fl.FlightDescriptor.for_command(b"SELECT 1 AS c"))
            raw_info = cancel_info.serialize()
            # CancelFlightInfoRequest { bytes info = 1; }
            vlen = bytearray()
            n = len(raw_info)
            while n >= 0x80:
                vlen.append((n & 0x7f) | 0x80); n >>= 7
            vlen.append(n)
            cancel_results = list(fc.do_action(fl.Action("CancelFlightInfo", b"\x0a" + bytes(vlen) + raw_info)))
            assert cancel_results[0].body.to_pybytes() == b"\x08\x01", cancel_results[0].body.to_pybytes()
            fc.close()

    # 6. Multi-statement transactions: rollback and commit
    with flightsql.connect(f"grpc://127.0.0.1:{port}", autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO items VALUES (4, 'rolled_back')")
            cur.execute("SELECT count(*) AS c FROM items")
            assert cur.fetch_arrow_table()["c"][0].as_py() == 4
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) AS c FROM items")
            assert cur.fetch_arrow_table()["c"][0].as_py() == 3
            cur.execute("INSERT INTO items VALUES (5, 'committed')")
        conn.commit()

    with flightsql.connect(f"grpc://127.0.0.1:{port}", autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) AS c FROM items")
            assert cur.fetch_arrow_table()["c"][0].as_py() == 4


def test_auth_and_tls(binary, folder):
    import ssl
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        cert, key = f"{td}/cert.pem", f"{td}/key.pem"
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-nodes", "-days", "1", "-keyout", key, "-out", cert, "-subj", "/CN=localhost",
            "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-addext", "basicConstraints=critical,CA:FALSE",
        ], check=True, capture_output=True)
        srv = start_server(binary, folder, port, extra_args=("--cert", cert, "--key", key), token="secret-flight-token")
        try:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            wait_ready(port, token="secret-flight-token", tls_ctx=ctx)
            cert_pem = pathlib.Path(cert).read_bytes()
            client = fl.FlightClient(f"grpc+tls://localhost:{port}", tls_root_certs=cert_pem)

            # Unauthenticated call must fail with FlightUnauthenticatedError
            try:
                client.get_flight_info(fl.FlightDescriptor.for_command(b"SELECT 1"))
                assert False, "expected FlightUnauthenticatedError"
            except fl.FlightUnauthenticatedError:
                pass

            # Authenticate via Handshake BasicAuth -> receives Bearer token
            header = client.authenticate_basic_token("user", "secret-flight-token")
            opts = fl.FlightCallOptions(headers=[header])
            info = client.get_flight_info(fl.FlightDescriptor.for_command(b"SELECT 7 * 6 AS v"), opts)
            tbl = client.do_get(info.endpoints[0].ticket, opts).read_all()
            assert tbl.to_pydict() == {"v": [42]}
            client.close()
        finally:
            srv.kill()
            srv.wait()


def main():
    binary = os.environ.get("ICEBLOOD") or (sys.argv[1] if len(sys.argv) > 1 else None)
    if not binary:
        sys.exit("usage: ICEBLOOD=/path/to/iceblood python flight.py")
    with tempfile.TemporaryDirectory() as folder:
        port = free_port()
        srv = start_server(binary, folder, port, extra_args=("--allow-writes",))
        try:
            wait_ready(port)
            test_core_flight(port)
            print("core Arrow Flight checks passed")
            test_flightsql_adbc(port)
            print("Flight SQL (ADBC) checks passed")
        finally:
            srv.kill()
            srv.wait()
        test_auth_and_tls(binary, folder)
        print("Arrow Flight TLS + auth checks passed")


if __name__ == "__main__":
    main()
