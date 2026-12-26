"""End-to-end multi-process auth/OIDC/ACL integration tests for `iceblood serve` and `iceblood auth`.

Usage: python3 tests/server/auth.py /path/to/iceblood
Requires: python3, openssl
"""
import atexit, base64, hashlib, http.client, http.server, json, os, re, socket, subprocess, sys, tempfile, threading, time
import urllib.parse

BIN = os.path.abspath(sys.argv[1])
failed = 0


def check(what, ok, got=""):
    global failed
    if not ok:
        failed += 1
    print(("ok    " if ok else "WRONG ") + what + ("" if ok else f": {str(got)[:600]}"), flush=True)


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def openssl(*args, given=b""):
    return subprocess.run(["openssl", *args], input=given, capture_output=True, check=True).stdout


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RsaKey:
    def __init__(self, folder, kid):
        self.kid = kid
        self.path = os.path.join(folder, kid + ".pem")
        openssl("genrsa", "-out", self.path, "2048")
        self.n = bytes.fromhex(openssl("rsa", "-in", self.path, "-noout", "-modulus").decode().split("=")[1].strip())

    def public(self):
        return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": self.kid, "n": b64u(self.n), "e": "AQAB"}

    def sign(self, claims, typ="JWT"):
        head = b64u(json.dumps({"alg": "RS256", "typ": typ, "kid": self.kid}).encode())
        pay = b64u(json.dumps(claims).encode())
        msg = f"{head}.{pay}"
        sig = openssl("dgst", "-sha256", "-sign", self.path, given=msg.encode())
        return f"{msg}.{b64u(sig)}"


def make_p256_jwk(folder, kid):
    pem = os.path.join(folder, kid + "_ec.pem")
    openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", pem)
    txt = openssl("ec", "-in", pem, "-text", "-noout").decode()
    priv_m = re.search(r"priv:\s*([0-9a-fA-F:\s]+?)pub:", txt, re.S)
    pub_m = re.search(r"pub:\s*([0-9a-fA-F:\s]+?)ASN1", txt, re.S)
    priv_b = bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", priv_m.group(1)))
    pub_b = bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", pub_m.group(1)))
    assert len(pub_b) == 65 and pub_b[0] == 4
    priv_b = priv_b.rjust(32, b"\x00")[-32:]
    x, y = pub_b[1:33], pub_b[33:65]
    return {"kty": "EC", "crv": "P-256", "alg": "ES256", "kid": kid, "x": b64u(x), "y": b64u(y), "d": b64u(priv_b)}


class MockIdp(http.server.ThreadingHTTPServer):
    def __init__(self, port):
        self.issuer = f"http://127.0.0.1:{port}"
        self.keys = []
        self.codes = {}
        super().__init__(("127.0.0.1", port), MockIdp.Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            p = self.server
            if self.path == "/.well-known/openid-configuration":
                body = {
                    "issuer": p.issuer,
                    "jwks_uri": f"{p.issuer}/keys",
                    "authorization_endpoint": f"{p.issuer}/authorize",
                    "token_endpoint": f"{p.issuer}/token",
                }
                self._send_json(200, body)
            elif self.path == "/keys":
                self._send_json(200, {"keys": [k.public() for k in p.keys]})
            else:
                self._send_json(404, {"error": "not_found"})

        def do_POST(self):
            p = self.server
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode()
            if self.path == "/token":
                form = dict(urllib.parse.parse_qsl(raw))
                entry = p.codes.pop(form.get("code", ""), None)
                if not entry:
                    self._send_json(400, {"error": "invalid_grant"})
                    return
                expected_ch = b64u(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
                if expected_ch != entry["challenge"]:
                    self._send_json(400, {"error": "invalid_grant", "detail": "pkce"})
                    return
                self._send_json(200, {"id_token": entry["id_token"], "token_type": "Bearer"})
            else:
                self._send_json(404, {"error": "not_found"})

        def _send_json(self, status, obj):
            out = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass


def req(port, method, path, headers=None, body=b""):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    hdrs = dict(resp.getheaders())
    conn.close()
    return resp.status, hdrs, data


def run():
    tmp = tempfile.TemporaryDirectory()
    atexit.register(tmp.cleanup)
    folder = tmp.name

    # 1. CLI subcommands: iceblood auth gen-key & hash-password
    gen_out = subprocess.run([BIN, "auth", "gen-key", "--kid", "cap-1"], capture_output=True, text=True, check=True)
    gen_json = json.loads(gen_out.stdout)
    check("cli auth gen-key emits ES256 signing_jwk and verify_jwks",
          gen_json.get("signing_jwk", {}).get("crv") == "P-256" and len(gen_json.get("verify_jwks", {}).get("keys", [])) == 1,
          gen_out.stdout)

    hp_out = subprocess.run([BIN, "auth", "hash-password", "--password", "s3cret!pass"], capture_output=True, text=True, check=True)
    hp_json = json.loads(hp_out.stdout)
    check("cli auth hash-password emits SCRAM verifier",
          len(hp_json.get("stored_key", "")) == 64 and len(hp_json.get("server_key", "")) == 64 and hp_json.get("iterations", 0) >= 4096,
          hp_out.stdout)

    # 2. Seed local tables inside --folder using `iceblood` CLI so we can test ACLs over real multi-process serve!
    data_dir = os.path.join(folder, "warehouse")
    os.makedirs(data_dir)
    seed_sql = (
        "CREATE TABLE customers (id BIGINT, tenant TEXT, email TEXT); "
        "INSERT INTO customers VALUES "
        "(1, 'acme', 'alice@acme.com'), "
        "(2, 'acme', 'ops@acme.com'), "
        "(3, 'beta', 'bob@beta.io'); "
        "CREATE TABLE secrets (id BIGINT, note TEXT); "
        "INSERT INTO secrets VALUES (1, 'top-secret');"
    )
    subprocess.run([BIN, "--no-init", "--folder", data_dir, seed_sql], capture_output=True, text=True, check=True)

    # 3. Start mock OIDC IdP + prepare auth.json config
    idp_port = free_port()
    idp = MockIdp(idp_port)
    k1 = RsaKey(folder, "idp-k1")
    k2 = RsaKey(folder, "idp-k2")
    idp.keys = [k1]
    cap_jwk = gen_json["signing_jwk"]
    srv_port = free_port()

    auth_cfg = {
        "oidc": [{
            "name": "corp",
            "issuer": idp.issuer,
            "audiences": ["iceblood-api", "cli-app"],
            "allow_http": True,
            "algorithms": ["RS256"],
            "groups_claim": "groups",
            "tenant_claim": "tenant_id",
            "email_claim": "email",
        }],
        "api_keys": {
            "ib_cli_bot_secret_key": {
                "subject": "cli-bot",
                "tenant_id": "acme",
                "scopes": ["query:execute", "query:mutate", "transaction:manage"],
            }
        },
        "users": {
            "carol": {**hp_json, "scopes": ["query:execute"]},
        },
        "authorization": {
            "rules": [
                {"provider": "oidc:corp", "group": "analysts", "scopes": ["query:execute", "transaction:manage"]},
                {"provider": "oidc:corp", "group": "admins", "scopes": ["query:execute", "query:mutate", "transaction:manage", "query:admin"]},
            ]
        },
        "capability": {
            "issuer": "iceblood:e2e-cap",
            "audience": "iceblood-api",
            "ttl_seconds": 60,
            "signing_jwk": cap_jwk,
        },
        "browser_sso": {
            "profile": "corp",
            "client_id": "cli-app",
            "authorization_endpoint": f"{idp.issuer}/authorize",
            "token_endpoint": f"{idp.issuer}/token",
            "redirect_uri": f"http://127.0.0.1:{srv_port}/auth/browser/callback",
            "allow_loopback_http": True,
        },
        "temp_scram": {
            "enabled": True,
            "ttl_seconds": 120,
            "max_credentials": 32,
            "max_per_binding": 4,
        },
        "acl": {
            "enabled": True,
            "roles": [{
                "name": "analyst",
                "tables": [{
                    "table": "customers",
                    "ops": ["select"],
                    "columns": ["id", "tenant", "email"],
                    "masks": {"email": "email_domain"},
                }],
            }],
            "bindings": [
                {"provider": "oidc:corp", "group": "analysts", "role": "analyst"},
                {"provider": "api_key", "principal": "cli-bot", "role": "analyst"},
            ],
            "tenant_policies": [
                {"table": "customers", "column": "tenant"},
            ],
        },
    }
    cfg_path = os.path.join(folder, "auth.json")
    with open(cfg_path, "w") as f:
        json.dump(auth_cfg, f)

    srv = subprocess.Popen(
        [BIN, "serve", "--no-init", "--folder", data_dir, "--allow-writes",
         "--auth-config", cfg_path, "--listen", f"127.0.0.1:{srv_port}", "--queries", "2"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    atexit.register(lambda: (srv.terminate(), srv.wait(timeout=5)))

    # Wait for server ready
    ready = False
    for _ in range(100):
        try:
            st, _, _ = req(srv_port, "GET", "/v1/server")
            if st in (200, 401):
                ready = True
                break
        except OSError:
            time.sleep(0.1)
    check("iceblood serve started with --auth-config", ready)
    if not ready:
        sys.exit(1)

    now = int(time.time())
    alice_jwt = k1.sign({
        "iss": idp.issuer, "sub": "alice", "aud": "iceblood-api",
        "exp": now + 300, "iat": now,
        "tenant_id": "acme", "email": "alice@acme.com", "groups": ["analysts"],
        "scope": "query:admin",
    })
    bob_jwt = k1.sign({
        "iss": idp.issuer, "sub": "bob", "aud": "iceblood-api",
        "exp": now + 300, "iat": now,
        "tenant_id": "beta", "email": "bob@beta.io", "groups": ["analysts"],
    })

    # 4. OIDC live JWKS fetch + /v1/auth/whoami (external scope ignored)
    st, _, body = req(srv_port, "GET", "/v1/auth/whoami", {"Authorization": f"Bearer {alice_jwt}"})
    who = json.loads(body) if st == 200 else {}
    check("OIDC whoami resolves alice via live JWKS and ignores external admin scope",
          st == 200 and who.get("subject") == "alice" and who.get("tenant_id") == "acme"
          and "query:execute" in who.get("scopes", []) and "query:admin" not in who.get("scopes", []),
          (st, body))

    # 5. Unknown kid within JWKS refresh cooldown returns 401 without flooding IdP /keys
    alice_k2 = k2.sign({
        "iss": idp.issuer, "sub": "alice", "aud": "iceblood-api",
        "exp": now + 300, "iat": now, "tenant_id": "acme", "groups": ["analysts"],
    })
    st, _, _ = req(srv_port, "GET", "/v1/auth/whoami", {"Authorization": f"Bearer {alice_k2}"})
    check("OIDC unknown kid within refresh cooldown returns 401", st == 401, st)

    # 6. Multi-process front -> engine Principal Seam + Native ACL + Plan.Secure barrier
    # Note: Arrow IPC stream contains plain UTF-8 bytes of returned text values.
    st, _, data = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"}, b"SELECT current_user, iceblood_principal_tenant()")
    check("front -> engine subprocess propagates Iceblood-Principal", st == 200 and b"alice" in data and b"acme" in data, (st, data[:200]))

    st, _, data = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"}, b"SELECT id, tenant, email FROM customers ORDER BY id")
    check("native ACL masks email and filters tenant rows in engine subprocess",
          st == 200 and b"***@acme.com" in data and b"alice@acme.com" not in data and b"beta" not in data,
          (st, data[:300]))

    # Plan.Secure oracle test: probing raw unmasked email must not trigger division by zero!
    st, _, data = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"},
                      b"SELECT id FROM customers WHERE 1 / CASE WHEN email = 'alice@acme.com' THEN 0 ELSE 1 END = 1")
    check("Plan.Secure prevents error-oracle probing of masked email", st == 200, (st, data[:200]))

    # Ungranted table `secrets` is hidden in /v1/tables and denied with 403 42501 on SELECT
    st, _, tbls = req(srv_port, "GET", "/v1/tables", {"Authorization": f"Bearer {alice_jwt}"})
    check("GET /v1/tables filters ungranted tables by ACL", st == 200 and b"customers" in tbls and b"secrets" not in tbls, (st, tbls))
    st, _, err = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"}, b"SELECT * FROM secrets")
    check("ungranted table denied with 403 42501", st == 403 and b"42501" in err, (st, err))

    # 7. ES256 Capability exchange + non-chaining
    st, hdrs, body = req(srv_port, "POST", "/auth/token", {"Authorization": f"Bearer {alice_jwt}"})
    cap_resp = json.loads(body) if st == 200 else {}
    cap_tok = cap_resp.get("access_token", "")
    check("POST /auth/token mints ES256 capability with Cache-Control: no-store",
          st == 200 and len(cap_tok.split(".")) == 3 and "no-store" in hdrs.get("Cache-Control", ""),
          (st, hdrs, body))
    st, _, _ = req(srv_port, "POST", "/auth/token", {"Authorization": f"Bearer {cap_tok}"})
    check("capability token cannot chain to mint another capability (403)", st == 403, st)

    # 8. Temp SCRAM + Basic auth (both static SCRAM user carol and temp df_*)
    st, _, body = req(srv_port, "POST", "/auth/pgwire-credentials", {"Authorization": f"Bearer {alice_jwt}"})
    ts = json.loads(body) if st == 200 else {}
    check("POST /auth/pgwire-credentials mints df_* temporary credential",
          st == 200 and ts.get("username", "").startswith("df_"), (st, body))
    basic_temp = base64.b64encode(f"{ts['username']}:{ts['password']}".encode()).decode()
    st, _, body = req(srv_port, "GET", "/v1/auth/whoami", {"Authorization": f"Basic {basic_temp}"})
    check("temp SCRAM credential works via Basic and preserves alice identity",
          st == 200 and json.loads(body).get("subject") == "alice", (st, body))

    basic_carol = base64.b64encode(b"carol:s3cret!pass").decode()
    st, _, body = req(srv_port, "GET", "/v1/auth/whoami", {"Authorization": f"Basic {basic_carol}"})
    check("static SCRAM user from `iceblood auth hash-password` works via Basic",
          st == 200 and json.loads(body).get("subject") == "carol", (st, body))

    # 9. Full Browser SSO flow (/auth/browser/start -> callback -> /auth/browser/token -> renewal)
    verifier = b64u(os.urandom(32))
    challenge = b64u(hashlib.sha256(verifier.encode()).digest())
    st, _, body = req(srv_port, "POST", "/auth/browser/start", {}, json.dumps({"code_challenge": challenge}).encode())
    started = json.loads(body) if st == 200 else {}
    auth_url = started.get("authorization_url", "")
    qs = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(auth_url).query))
    check("POST /auth/browser/start returns authorization_url with state/nonce/PKCE",
          st == 200 and "state" in qs and "nonce" in qs and "code_challenge" in qs, (st, body))

    # Simulate IdP login issuing auth code bound to provider PKCE challenge + nonce
    idp_code = "code_e2e_123"
    id_tok = k1.sign({
        "iss": idp.issuer, "sub": "alice", "aud": "cli-app", "nonce": qs["nonce"],
        "exp": now + 600, "iat": now, "tenant_id": "acme", "groups": ["analysts"],
    })
    idp.codes[idp_code] = {"challenge": qs["code_challenge"], "id_token": id_tok}

    # Hit /auth/browser/callback as browser would
    cb_path = f"/auth/browser/callback?code={urllib.parse.quote(idp_code)}&state={urllib.parse.quote(qs['state'])}"
    st, hdrs, html = req(srv_port, "GET", cb_path)
    m = re.search(r"<strong>([A-Z0-9]{4}-[A-Z0-9]{4})</strong>", html.decode())
    check("GET /auth/browser/callback exchanges IdP code and returns 40-bit Crockford code",
          st == 200 and m is not None and "no-store" in hdrs.get("Cache-Control", ""), (st, html[:300]))
    confirm_code = m.group(1) if m else ""

    # Confirm via /auth/browser/token
    st, _, body = req(srv_port, "POST", "/auth/browser/token", {}, json.dumps({
        "login_id": started["login_id"], "code_verifier": verifier, "confirmation_code": confirm_code,
    }).encode())
    btok = json.loads(body) if st == 200 else {}
    check("POST /auth/browser/token confirms PKCE + Crockford code and mints capability",
          st == 200 and len(btok.get("access_token", "").split(".")) == 3, (st, body))

    # Renew via /auth/browser/token without confirmation_code
    st, _, body = req(srv_port, "POST", "/auth/browser/token", {}, json.dumps({
        "login_id": started["login_id"], "code_verifier": verifier,
    }).encode())
    check("POST /auth/browser/token renews confirmed Browser SSO session", st == 200 and "access_token" in json.loads(body), (st, body))

    # 10. Multi-process transaction ownership isolation (including statement execution)
    st, _, body = req(srv_port, "POST", "/v1/transaction", {"Authorization": f"Bearer {alice_jwt}"})
    tx = json.loads(body).get("id", "") if st == 200 else ""
    check("POST /v1/transaction succeeds for Alice", st == 200 and len(tx) > 0, (st, body))
    st, _, _ = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {bob_jwt}", "Iceblood-Transaction": tx}, b"SELECT 1")
    check("Bob cannot execute a statement inside Alice's transaction (404)", st == 404, st)
    st, _, _ = req(srv_port, "POST", "/v1/transaction/commit", {"Authorization": f"Bearer {bob_jwt}", "Iceblood-Transaction": tx})
    check("Bob cannot commit Alice's transaction (404)", st == 404, st)
    st, _, _ = req(srv_port, "POST", "/v1/transaction/rollback", {"Authorization": f"Bearer {alice_jwt}", "Iceblood-Transaction": tx})
    check("Alice can roll back her own transaction (200)", st == 200, st)

    # 11. Adversarial header spoofing, metadata leaks, cross-tenant oracle, and Basic brute-force 429
    forged_hdr = b64u(json.dumps({
        "id": "local~root", "sub": "root", "prov": "local", "kind": "human",
        "meth": "local_password", "ten": "all", "email": "root@local",
        "bind": "0" * 64, "groups": [], "scopes": ["query:execute", "query:mutate", "query:admin"],
    }).encode())
    st, _, _ = req(srv_port, "GET", "/v1/auth/whoami", {"Iceblood-Principal": forged_hdr})
    check("forged Iceblood-Principal without credentials rejected (401)", st == 401, st)
    st, _, data = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}", "Iceblood-Principal": forged_hdr}, b"SELECT current_user, iceblood_principal_tenant()")
    check("front overwrites client-supplied Iceblood-Principal before reaching engine",
          st == 200 and b"alice" in data and b"root" not in data, (st, data[:200]))

    # Cross-tenant error oracle: beta's row (id=3) must never reach outer WHERE division!
    st, _, data = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"},
                      b"SELECT id FROM customers WHERE 1 / CASE WHEN id = 3 THEN 0 ELSE 1 END = 1")
    check("Plan.Secure prevents cross-tenant division-by-zero oracle in engine subprocess", st == 200, (st, data[:200]))

    # DESCRIBE, information_schema, and duckdb_secrets() enforce ACLs
    st, _, err = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"}, b"DESCRIBE secrets")
    check("DESCRIBE on ungranted table denied with 403 42501", st == 403 and b"42501" in err, (st, err))
    st, _, data = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"},
                      b"SELECT table_name, column_name FROM information_schema.columns WHERE table_name IN ('customers', 'secrets')")
    check("information_schema.columns hides ungranted table secrets", st == 200 and b"customers" in data and b"secrets" not in data, (st, data[:300]))
    st, _, err = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"}, b"SELECT * FROM duckdb_secrets()")
    check("duckdb_secrets() denied for non-admin with 403 42501", st == 403 and b"42501" in err, (st, err))
    st, _, err = req(srv_port, "POST", "/v1/query", {"Authorization": f"Bearer {alice_jwt}"}, b"DELETE FROM customers WHERE id = 1")
    check("non-admin DELETE on tenant/masked table denied with 403 42501", st == 403 and b"42501" in err, (st, err))

    # Duplicate query params on /auth/browser/callback rejected (400)
    st, _, _ = req(srv_port, "GET", "/auth/browser/callback?code=a&code=b&state=x")
    check("duplicate code param on /auth/browser/callback rejected (400)", st == 400, st)

    # HTTP Basic brute-force throttling triggers 429
    bad_carol = base64.b64encode(b"carol:wrongpassword").decode()
    saw_429 = False
    for _ in range(8):
        st, _, _ = req(srv_port, "GET", "/v1/auth/whoami", {"Authorization": f"Basic {bad_carol}"})
        if st == 429:
            saw_429 = True
            break
    check("repeated failed Basic logins trigger 429 Too Many Requests", saw_429)

    # 12. Real `iceblood login --no-open` CLI end-to-end flow + 0600 permissions + no-overwrite guard
    sess_path = os.path.join(folder, "session.json")
    login_proc = subprocess.Popen(
        [BIN, "login", "--no-open", "--endpoint", f"http://127.0.0.1:{srv_port}", "--output", sess_path],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    cli_auth_url = ""
    while True:
        line = login_proc.stderr.readline()
        if not line:
            break
        if "http://" in line or "https://" in line:
            cli_auth_url = line.strip()
            break
    cli_qs = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(cli_auth_url).query))
    cli_code = "code_cli_456"
    idp.codes[cli_code] = {
        "challenge": cli_qs.get("code_challenge", ""),
        "id_token": k1.sign({
            "iss": idp.issuer, "sub": "alice", "aud": "cli-app", "nonce": cli_qs.get("nonce", ""),
            "exp": now + 600, "iat": now, "tenant_id": "acme", "groups": ["analysts"],
        }),
    }
    st, _, cb_html = req(srv_port, "GET", f"/auth/browser/callback?code={cli_code}&state={urllib.parse.quote(cli_qs.get('state', ''))}")
    cm = re.search(r"<strong>([A-Z0-9]{4}-[A-Z0-9]{4})</strong>", cb_html.decode())
    cli_confirm = cm.group(1) if cm else ""
    login_proc.stdin.write(cli_confirm + "\n")
    login_proc.stdin.flush()
    login_proc.stdin.close()
    rc = login_proc.wait(timeout=15)
    sess = json.loads(open(sess_path).read()) if rc == 0 and os.path.exists(sess_path) else {}
    mode_ok = True if os.name == "nt" else ((os.stat(sess_path).st_mode & 0o777) == 0o600 if os.path.exists(sess_path) else False)
    check("`iceblood login --no-open` completes Browser SSO and writes 0600 session JSON",
          rc == 0 and mode_ok and len(sess.get("access_token", "").split(".")) == 3,
          (rc, mode_ok, sess))
    if sess.get("access_token"):
        st, _, body = req(srv_port, "GET", "/v1/auth/whoami", {"Authorization": f"Bearer {sess['access_token']}"})
        check("capability token written by `iceblood login` authenticates /v1/auth/whoami",
              st == 200 and json.loads(body).get("subject") == "alice", (st, body))
    dup_login = subprocess.run(
        [BIN, "login", "--no-open", "--endpoint", f"http://127.0.0.1:{srv_port}", "--output", sess_path],
        capture_output=True, text=True,
    )
    check("`iceblood login` refuses to overwrite an existing session file (exit 2)", dup_login.returncode == 2, dup_login.returncode)

    if failed:
        print(f"FAILED: {failed} check(s)", file=sys.stderr)
        sys.exit(1)
    print("ALL AUTH E2E CHECKS PASSED")


if __name__ == "__main__":
    run()
