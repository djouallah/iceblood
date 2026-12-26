"""Interoperability and fault tests for pkg/objstore HTTP/2 against real nginx and Python h2 TLS peers.

usage: python3 tests/remote/http2_peers.py ICEBLOOD [--bench]

Needs:
  - openssl (usually preinstalled; `brew install openssl` or `apt install openssl`)
  - nginx (`brew install nginx` or `apt install nginx`; falls back to `docker run nginx:alpine`)
  - Python `h2` (`pip install h2`, or run with `uv run --with h2 python3 tests/remote/http2_peers.py ICEBLOOD`)

Not in CI. Checks fetches, calls, uploads, GOAWAY mid-batch, MAX_CONCURRENT_STREAMS=1 with
small flow-control windows, and a peer that negotiates h2 via ALPN then answers rubbish.
Pass `--bench` to also time medians of 5 against nginx (TLS without h2) and plain HTTP.
"""
import hashlib
import os
import platform
import shutil
import socket
import ssl
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

try:
    import h2.config
    import h2.connection
    import h2.errors
    import h2.events
    import h2.settings
    import hyperframe.frame
except ImportError as exc:
    raise SystemExit(
        "Missing Python `h2` package. Install with `pip install h2` or run via "
        "`uv run --with h2 python3 tests/remote/http2_peers.py ICEBLOOD`."
    ) from exc


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_certs(root: str) -> None:
    def o(*args: str) -> None:
        subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=root)

    o("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
      "-nodes", "-days", "2", "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=iceblood h2 test CA")
    o("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
      "-nodes", "-days", "2", "-keyout", "s.key", "-out", "s.csr", "-subj", "/CN=localhost")
    with open(os.path.join(root, "ext"), "w") as f:
        f.write("subjectAltName=DNS:localhost,IP:127.0.0.1\n")
    o("x509", "-req", "-in", "s.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
      "-CAcreateserial", "-days", "2", "-out", "s.pem", "-extfile", "ext")
    os.chmod(os.path.join(root, "s.key"), 0o644)


class MemStore:
    """Thread-safe in-memory S3-compatible object store supporting GET/HEAD/PUT/DELETE/LIST."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.objs: dict[str, tuple[bytes, str]] = {}
        self.req_count = 0

    def put(self, key: str, data: bytes) -> str:
        etag = f'"{hashlib.md5(data).hexdigest()}"'
        with self.lock:
            self.objs[key.lstrip("/")] = (data, etag)
        return etag

    def delete(self, key: str) -> None:
        with self.lock:
            self.objs.pop(key.lstrip("/"), None)

    def handle(self, method: str, target: str, headers: dict[str, str], body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        with self.lock:
            self.req_count += 1
        u = urllib.parse.urlparse(target)
        q = urllib.parse.parse_qs(u.query)
        key = urllib.parse.unquote(u.path).lstrip("/")

        if method == "PUT":
            etag = self.put(key, body)
            return 200, [("etag", etag), ("content-length", "0")], b""

        if method == "DELETE":
            self.delete(key)
            return 204, [], b""

        if method == "GET" and "list-type" in q:
            bucket = key.rstrip("/")
            prefix = q.get("prefix", [""])[0]
            full_prefix = f"{bucket}/{prefix}" if bucket else prefix
            items = []
            with self.lock:
                for k in sorted(self.objs):
                    if k.startswith(full_prefix):
                        rel = k[len(bucket) + 1:] if bucket else k
                        data, etag = self.objs[k]
                        items.append(
                            f"<Contents><Key>{escape(rel)}</Key>"
                            f"<LastModified>2026-01-01T00:00:00.000Z</LastModified>"
                            f"<ETag>{escape(etag)}</ETag><Size>{len(data)}</Size></Contents>"
                        )
            xml = f"<ListBucketResult><IsTruncated>false</IsTruncated>{''.join(items)}</ListBucketResult>".encode()
            return 200, [("content-type", "application/xml"), ("content-length", str(len(xml)))], xml

        with self.lock:
            found = self.objs.get(key)
        if found is None:
            return 404, [("content-length", "0")], b""
        data, etag = found
        n = len(data)
        rng = headers.get("range")
        if method == "HEAD":
            return 200, [("content-length", str(n)), ("etag", etag)], b""
        if not rng or not rng.startswith("bytes="):
            return 200, [("content-length", str(n)), ("etag", etag)], data
        a_s, z_s = rng[6:].split("-", 1)
        if a_s == "":
            tail = int(z_s)
            a, z = max(n - tail, 0), n - 1
        else:
            a = int(a_s)
            z = min(int(z_s) if z_s else n - 1, n - 1)
        if a >= n or a > z:
            return 416, [("content-range", f"bytes */{n}"), ("content-length", "0")], b""
        chunk = data[a:z + 1]
        return 206, [
            ("content-length", str(len(chunk))),
            ("content-range", f"bytes {a}-{z}/{n}"),
            ("etag", etag),
        ], chunk


def start_http1_backend(store: MemStore, bind_host: str = "127.0.0.1") -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:
            pass

        def _dispatch(self, method: str) -> None:
            cl = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(cl) if cl > 0 else b""
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            code, resp_hdrs, resp_body = store.handle(method, self.path, hdrs, body)
            self.send_response(code)
            has_cl = any(k == "content-length" for k, _ in resp_hdrs)
            for k, v in resp_hdrs:
                self.send_header(k, v)
            if not has_cl and code != 204:
                self.send_header("content-length", str(len(resp_body)))
            self.end_headers()
            if method != "HEAD" and resp_body:
                self.wfile.write(resp_body)

        def do_GET(self) -> None: self._dispatch("GET")
        def do_HEAD(self) -> None: self._dispatch("HEAD")
        def do_PUT(self) -> None: self._dispatch("PUT")
        def do_DELETE(self) -> None: self._dispatch("DELETE")

    class Srv(ThreadingHTTPServer):
        request_queue_size = 256
        daemon_threads = True
        handle_error = lambda *a: None

    srv = Srv((bind_host, 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_port


class NginxPeer:
    """Starts real nginx (local binary or Docker nginx:alpine) fronting the HTTP/1.1 backend."""

    def __init__(self, root: str, backend_port: int, enable_h2: bool, tag: str) -> None:
        self.root = root
        self.port = free_port()
        self.enable_h2 = enable_h2
        self.log_path = os.path.join(root, f"nginx-{tag}.log")
        self.conf_path = os.path.join(root, f"nginx-{tag}.conf")
        self.pid_path = os.path.join(root, f"nginx-{tag}.pid")
        self.proc: subprocess.Popen | None = None
        self.docker_id: str | None = None
        self._log_pos = 0

        use_local = shutil.which("nginx") is not None
        upstream_host = "127.0.0.1" if use_local else (
            "127.0.0.1" if platform.system() == "Linux" else "host.docker.internal"
        )
        listen_addr = f"127.0.0.1:{self.port}" if use_local else f"0.0.0.0:{self.port}"
        cert_dir = root if use_local else "/etc/nginx/certs"
        h2_line = "http2 on;" if enable_h2 else "http2 off;"

        conf = f"""worker_processes 1;
daemon off;
pid {self.pid_path if use_local else '/tmp/nginx.pid'};
error_log {os.path.join(root, f'nginx-{tag}-err.log') if use_local else '/tmp/nginx-err.log'} warn;
events {{ worker_connections 1024; }}
http {{
    log_format proto '$server_protocol $request_method $uri $status';
    access_log {self.log_path if use_local else f'/etc/nginx/certs/nginx-{tag}.log'} proto;
    keepalive_requests 100000;
    keepalive_timeout 60s;
    client_max_body_size 0;
    upstream backend {{
        server {upstream_host}:{backend_port};
        keepalive 64;
    }}
    server {{
        listen {listen_addr} ssl;
        {h2_line}
        ssl_certificate {cert_dir}/s.pem;
        ssl_certificate_key {cert_dir}/s.key;
        ssl_protocols TLSv1.3;
        location / {{
            proxy_pass http://backend;
            proxy_http_version 1.1;
            proxy_set_header Connection "";
            proxy_set_header Host $http_host;
            proxy_buffering off;
        }}
    }}
}}
"""
        with open(self.conf_path, "w") as f:
            f.write(conf)
        with open(self.log_path, "w") as f:
            pass
        os.chmod(self.log_path, 0o666)

        if use_local:
            self.proc = subprocess.Popen(
                ["nginx", "-c", self.conf_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        else:
            if shutil.which("docker") is None:
                raise SystemExit("Neither `nginx` nor `docker` is on PATH. Install nginx to run this test.")
            cmd = ["docker", "run", "--rm", "-d"]
            if platform.system() == "Linux":
                cmd += ["--network", "host"]
            else:
                cmd += ["-p", f"127.0.0.1:{self.port}:{self.port}",
                        "--add-host", "host.docker.internal:host-gateway"]
            cmd += [
                "-v", f"{root}:/etc/nginx/certs",
                "nginx:alpine",
                "nginx", "-c", f"/etc/nginx/certs/nginx-{tag}.conf",
            ]
            r = subprocess.run(cmd, check=True, capture_output=True, text=True)
            self.docker_id = r.stdout.strip()

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            self.close()
            raise RuntimeError(f"nginx ({tag}) failed to listen on port {self.port}")

    def read_log(self) -> list[str]:
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, "rb") as f:
            f.seek(self._log_pos)
            chunk = f.read()
        return [line.strip() for line in chunk.decode("utf-8", errors="replace").splitlines() if line.strip()]

    def clear_log(self) -> None:
        if os.path.exists(self.log_path):
            self._log_pos = os.path.getsize(self.log_path)
        else:
            self._log_pos = 0

    def close(self) -> None:
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None
        if self.docker_id is not None:
            subprocess.run(["docker", "rm", "-f", self.docker_id],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.docker_id = None


class H2Peer:
    """Python `h2` TLS 1.3 peer supporting normal, GOAWAY mid-batch, tight limits, and ALPN-h2 rubbish."""

    def __init__(self, root: str, store: MemStore, mode: str) -> None:
        self.store = store
        self.mode = mode
        self.port = free_port()
        self.stop_ev = threading.Event()
        self.lock = threading.Lock()
        self.h2_conns = 0
        self.h1_conns = 0
        self.goaways_sent = 0
        self.rubbish_sent = 0
        self.h2_streams = 0

        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        self.ctx.load_cert_chain(os.path.join(root, "s.pem"), os.path.join(root, "s.key"))
        self.ctx.set_alpn_protocols(["h2", "http/1.1"])

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(128)
        self.sock.settimeout(0.2)
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.thread.start()

    def _accept_loop(self) -> None:
        while not self.stop_ev.is_set():
            try:
                raw, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve_conn, args=(raw,), daemon=True).start()

    def _serve_conn(self, raw: socket.socket) -> None:
        try:
            raw.settimeout(10.0)
            tls = self.ctx.wrap_socket(raw, server_side=True)
        except OSError:
            raw.close()
            return
        try:
            proto = tls.selected_alpn_protocol()
            if proto == "h2":
                with self.lock:
                    self.h2_conns += 1
                    conn_no = self.h2_conns
                if self.mode == "rubbish":
                    with self.lock:
                        self.rubbish_sent += 1
                    tls.sendall(b"NOT HTTP/2 RUBBISH\r\n\x00\xff\xfe\xfd")
                    return
                self._serve_h2(tls, conn_no)
            else:
                with self.lock:
                    self.h1_conns += 1
                self._serve_h1(tls)
        except OSError:
            pass
        finally:
            try:
                tls.close()
            except OSError:
                pass

    def _serve_h1(self, conn: ssl.SSLSocket) -> None:
        buf = b""
        while True:
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            head_raw, buf = buf.split(b"\r\n\r\n", 1)
            lines = head_raw.decode("latin1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            hdrs = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    hdrs[k.strip().lower()] = v.strip()
            cl = int(hdrs.get("content-length", "0"))
            while len(buf) < cl:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            body, buf = buf[:cl], buf[cl:]
            code, resp_hdrs, resp_body = self.store.handle(method, target, hdrs, body)
            out = [f"HTTP/1.1 {code} OK\r\n"]
            for k, v in resp_hdrs:
                out.append(f"{k}: {v}\r\n")
            out.append("\r\n")
            conn.sendall("".join(out).encode("latin1") + (b"" if method == "HEAD" else resp_body))

    def _serve_h2(self, conn: ssl.SSLSocket, conn_no: int) -> None:
        cfg = h2.config.H2Configuration(client_side=False, header_encoding="utf-8")
        h2c = h2.connection.H2Connection(config=cfg)
        h2c.initiate_connection()
        if self.mode == "tight":
            h2c.update_settings({
                h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: 1,
                h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: 4096,
            })
        conn.sendall(h2c.data_to_send())

        streams: dict[int, dict] = {}
        pending_send: dict[int, bytearray] = {}
        goaway_sent_here = False
        goaway_last = 0
        seen_on_conn = 0

        def flush_out() -> None:
            data = h2c.data_to_send()
            if data:
                conn.sendall(data)

        def push_body(sid: int) -> None:
            buf = pending_send.get(sid)
            if buf is None:
                return
            chunk_cap = 4096 if self.mode == "tight" else h2c.max_outbound_frame_size
            while buf:
                win = h2c.local_flow_control_window(sid)
                if win <= 0:
                    return
                take = min(len(buf), win, chunk_cap)
                part = bytes(buf[:take])
                del buf[:take]
                end = len(buf) == 0
                h2c.send_data(sid, part, end_stream=end)
                if end:
                    del pending_send[sid]
            if sid in pending_send and len(pending_send[sid]) == 0:
                h2c.send_data(sid, b"", end_stream=True)
                del pending_send[sid]

        def finish_request(sid: int) -> None:
            nonlocal goaway_sent_here, goaway_last
            st = streams.pop(sid, None)
            if st is None:
                return
            if goaway_sent_here and sid > goaway_last:
                h2c.reset_stream(sid, error_code=h2.errors.ErrorCodes.REFUSED_STREAM)
                return
            code, resp_hdrs, resp_body = self.store.handle(
                st["method"], st["path"], st["headers"], bytes(st["body"])
            )
            out_hdrs = [(":status", str(code))] + [(k.lower(), v) for k, v in resp_hdrs]
            send_body = b"" if st["method"] == "HEAD" else resp_body
            h2c.send_headers(sid, out_hdrs, end_stream=(len(send_body) == 0))
            if send_body:
                pending_send[sid] = bytearray(send_body)
                push_body(sid)

        while not self.stop_ev.is_set():
            data = conn.recv(65536)
            if not data:
                return
            events = h2c.receive_data(data)
            for ev in events:
                if isinstance(ev, h2.events.RequestReceived):
                    with self.lock:
                        self.h2_streams += 1
                    seen_on_conn += 1
                    hdrs = dict(ev.headers)
                    method = hdrs.pop(":method")
                    path = hdrs.pop(":path")
                    hdrs.pop(":scheme", None)
                    hdrs.pop(":authority", None)
                    if self.mode == "goaway" and conn_no == 1 and not goaway_sent_here and seen_on_conn >= 6:
                        goaway_last = ev.stream_id
                        goaway_sent_here = True
                        with self.lock:
                            self.goaways_sent += 1
                        # Send raw GOAWAY so active streams <= goaway_last still finish cleanly.
                        conn.sendall(
                            hyperframe.frame.GoAwayFrame(
                                stream_id=0,
                                last_stream_id=goaway_last,
                                error_code=h2.errors.ErrorCodes.NO_ERROR,
                            ).serialize()
                        )
                    streams[ev.stream_id] = {
                        "method": method,
                        "path": path,
                        "headers": hdrs,
                        "body": bytearray(),
                    }
                elif isinstance(ev, h2.events.DataReceived):
                    st = streams.get(ev.stream_id)
                    if st is not None:
                        st["body"].extend(ev.data)
                    if ev.flow_controlled_length > 0:
                        h2c.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
                elif isinstance(ev, h2.events.StreamEnded):
                    finish_request(ev.stream_id)
                elif isinstance(ev, h2.events.WindowUpdated):
                    for sid in list(pending_send):
                        push_body(sid)
                elif isinstance(ev, h2.events.StreamReset):
                    streams.pop(ev.stream_id, None)
                    pending_send.pop(ev.stream_id, None)
                elif isinstance(ev, h2.events.ConnectionTerminated):
                    return
            flush_out()
            if goaway_sent_here and not streams and not pending_send:
                return

    def close(self) -> None:
        self.stop_ev.set()
        try:
            self.sock.close()
        except OSError:
            pass


def run_iceblood(bin_path: str, args: list[str], env: dict[str, str]) -> tuple[str, float]:
    t0 = time.monotonic()
    r = subprocess.run([bin_path, *args], capture_output=True, text=True, env=env)
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    if r.returncode != 0:
        raise RuntimeError(f"iceblood failed ({args}):\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}")
    return r.stdout, elapsed_ms


def parse_fetch(out: str) -> tuple[int, str]:
    line = out.strip().splitlines()[-1]
    n_s, digest = line.split()
    return int(n_s), digest


def parse_sql_last(out: str) -> str:
    lines = [ln for ln in out.splitlines() if ln and not ln.startswith("time_us")]
    return lines[-1]


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: http2_peers.py ICEBLOOD [--bench]", file=sys.stderr)
        return 2
    bin_path = os.path.abspath(sys.argv[1])
    do_bench = "--bench" in sys.argv[2:]
    root = tempfile.mkdtemp(prefix="iceblood-h2-peers-")
    bad = 0

    def check(name: str, got, want) -> None:
        nonlocal bad
        ok = got == want
        bad += not ok
        print(f"{'ok  ' if ok else 'BAD '} {name}: {got}" + ("" if ok else f" (expected {want})"), flush=True)

    try:
        make_certs(root)
        ca_pem = os.path.join(root, "ca.pem")
        blob = bytes((i * 131 + 17) & 255 for i in range(512 * 1024))
        blob_sha = hashlib.sha256(blob).hexdigest()

        base_env = {
            "PATH": os.environ["PATH"],
            "HOME": root,
            "AWS_CA_BUNDLE": ca_pem,
            "AWS_ACCESS_KEY_ID": "test",
            "AWS_SECRET_ACCESS_KEY": "test",
            "AWS_REGION": "us-east-1",
        }

        def env_for(url_base: str) -> dict[str, str]:
            return {**base_env, "AWS_ENDPOINT_URL": url_base}

        sql_write_read = (
            "create table t (a bigint, b varchar); "
            "insert into t select i, 'row-' || i from range(200) r(i); "
            "select sum(a), count(b) from t;"
        )
        want_sql = "19900,200"

        # ------------------------------------------------------------------
        # 1. Real nginx with TLS 1.3 + HTTP/2
        # ------------------------------------------------------------------
        store_ng = MemStore()
        store_ng.put("bucket/blob", blob)
        bind_host = "127.0.0.1" if shutil.which("nginx") or platform.system() == "Linux" else "0.0.0.0"
        back_ng, back_ng_port = start_http1_backend(store_ng, bind_host=bind_host)
        ng_h2 = NginxPeer(root, back_ng_port, enable_h2=True, tag="h2")
        try:
            ng_env = env_for(f"https://localhost:{ng_h2.port}")
            ng_h2.clear_log()
            out, _ = run_iceblood(bin_path, ["fetch", f"https://localhost:{ng_h2.port}/bucket/blob", "16"], ng_env)
            check("nginx h2 fetch (32x16KiB)", parse_fetch(out), (len(blob), blob_sha))
            log_fetch = ng_h2.read_log()
            check("nginx h2 fetch used HTTP/2.0", any(ln.startswith("HTTP/2.0 ") for ln in log_fetch), True)

            ng_h2.clear_log()
            out, _ = run_iceblood(bin_path, ["--no-init", "--folder", "s3://wh-ng", sql_write_read], ng_env)
            check("nginx h2 upload+calls+query", parse_sql_last(out), want_sql)
            log_sql = ng_h2.read_log()
            check("nginx h2 upload used PUT over HTTP/2.0", any(ln.startswith("HTTP/2.0 PUT ") for ln in log_sql), True)
            check("nginx h2 calls/reads used GET over HTTP/2.0", any(ln.startswith("HTTP/2.0 GET ") for ln in log_sql), True)

            ng_h2.clear_log()
            out, _ = run_iceblood(
                bin_path,
                ["--without", "http2", "fetch", f"https://localhost:{ng_h2.port}/bucket/blob", "16"],
                ng_env,
            )
            check("nginx --without http2 fetch", parse_fetch(out), (len(blob), blob_sha))
            log_no = ng_h2.read_log()
            check("nginx --without http2 used HTTP/1.1 only",
                  len(log_no) > 0 and all(ln.startswith("HTTP/1.1 ") for ln in log_no), True)
        finally:
            ng_h2.close()
            back_ng.shutdown()

        # ------------------------------------------------------------------
        # 2. Python `h2` peer: fetches, calls, uploads
        # ------------------------------------------------------------------
        store_h2 = MemStore()
        store_h2.put("bucket/blob", blob)
        peer_ok = H2Peer(root, store_h2, mode="normal")
        try:
            p_env = env_for(f"https://localhost:{peer_ok.port}")
            out, _ = run_iceblood(bin_path, ["fetch", f"https://localhost:{peer_ok.port}/bucket/blob", "16"], p_env)
            check("py-h2 fetch (32x16KiB)", parse_fetch(out), (len(blob), blob_sha))
            out, _ = run_iceblood(bin_path, ["--no-init", "--folder", "s3://wh-h2", sql_write_read], p_env)
            check("py-h2 upload+calls+query", parse_sql_last(out), want_sql)
            check("py-h2 negotiated h2", peer_ok.h2_conns >= 1 and peer_ok.h2_streams >= 32, True)
        finally:
            peer_ok.close()

        # ------------------------------------------------------------------
        # 3. Python `h2` peer: GOAWAY mid-batch
        # ------------------------------------------------------------------
        store_go = MemStore()
        store_go.put("bucket/blob", blob)
        peer_go = H2Peer(root, store_go, mode="goaway")
        try:
            p_env = env_for(f"https://localhost:{peer_go.port}")
            out, _ = run_iceblood(bin_path, ["fetch", f"https://localhost:{peer_go.port}/bucket/blob", "16"], p_env)
            check("py-h2 GOAWAY mid-batch fetch", parse_fetch(out), (len(blob), blob_sha))
            check("py-h2 GOAWAY actually fired", peer_go.goaways_sent >= 1, True)
        finally:
            peer_go.close()

        # ------------------------------------------------------------------
        # 4. Python `h2` peer: MAX_CONCURRENT_STREAMS=1 and 4096-byte windows
        # ------------------------------------------------------------------
        store_tight = MemStore()
        store_tight.put("bucket/blob", blob)
        peer_tight = H2Peer(root, store_tight, mode="tight")
        try:
            p_env = env_for(f"https://localhost:{peer_tight.port}")
            out, _ = run_iceblood(bin_path, ["fetch", f"https://localhost:{peer_tight.port}/bucket/blob", "16"], p_env)
            check("py-h2 MAX_CONCURRENT_STREAMS=1 small-window fetch", parse_fetch(out), (len(blob), blob_sha))
            out, _ = run_iceblood(bin_path, ["--no-init", "--folder", "s3://wh-tight", sql_write_read], p_env)
            check("py-h2 MAX_CONCURRENT_STREAMS=1 small-window upload+query", parse_sql_last(out), want_sql)
        finally:
            peer_tight.close()

        # ------------------------------------------------------------------
        # 5. Python `h2` peer: offers h2 via ALPN then answers rubbish -> HTTP/1.1 fallback
        # ------------------------------------------------------------------
        store_rub = MemStore()
        store_rub.put("bucket/blob", blob)
        peer_rub = H2Peer(root, store_rub, mode="rubbish")
        try:
            p_env = env_for(f"https://localhost:{peer_rub.port}")
            out, _ = run_iceblood(bin_path, ["fetch", f"https://localhost:{peer_rub.port}/bucket/blob", "16"], p_env)
            check("py-h2 rubbish fallback fetch", parse_fetch(out), (len(blob), blob_sha))
            check("py-h2 rubbish fired then fell back to HTTP/1.1",
                  peer_rub.rubbish_sent >= 1 and peer_rub.h1_conns >= 1, True)
        finally:
            peer_rub.close()

        # ------------------------------------------------------------------
        # 6. Optional --bench: nginx TLS without h2 and plain HTTP (default vs --without http2)
        # ------------------------------------------------------------------
        if do_bench:
            store_b = MemStore()
            big = bytes((i * 73 + 5) & 255 for i in range(4 * 1024 * 1024))  # 4 MiB = 128 x 32 KiB
            store_b.put("bucket/big", big)
            back_b, back_b_port = start_http1_backend(store_b, bind_host=bind_host)
            ng_h1 = NginxPeer(root, back_b_port, enable_h2=False, tag="h1only")
            try:
                for label, url, env in [
                    ("nginx TLS without h2 (128x32KiB)", f"https://localhost:{ng_h1.port}/bucket/big",
                     env_for(f"https://localhost:{ng_h1.port}")),
                    ("plain HTTP (128x32KiB)", f"http://127.0.0.1:{back_b_port}/bucket/big",
                     env_for(f"http://127.0.0.1:{back_b_port}")),
                ]:
                    times = {"default": [], "without": []}
                    reqs = {"default": [], "without": []}
                    for r in range(7):
                        order = ("default", "without") if r % 2 == 0 else ("without", "default")
                        for mode in order:
                            before = store_b.req_count
                            args = (["--without", "http2"] if mode == "without" else []) + ["fetch", url, "32"]
                            _, ms = run_iceblood(bin_path, args, env)
                            times[mode].append(ms)
                            reqs[mode].append(store_b.req_count - before)
                    d_med = statistics.median(times["default"])
                    w_med = statistics.median(times["without"])
                    print(
                        f"bench {label}: default={d_med:.1f}ms ({min(times['default']):.1f}..{max(times['default']):.1f}, reqs={set(reqs['default'])}) "
                        f"vs --without http2={w_med:.1f}ms ({min(times['without']):.1f}..{max(times['without']):.1f}, reqs={set(reqs['without'])})",
                        flush=True,
                    )
                    check(f"{label} identical request counts", set(reqs["default"]), set(reqs["without"]))
            finally:
                ng_h1.close()
                back_b.shutdown()
    finally:
        shutil.rmtree(root, ignore_errors=True)

    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
