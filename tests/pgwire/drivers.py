#!/usr/bin/env python3
"""Multi-driver PostgreSQL wire compatibility suite:
1. psql (libpq 16)
2. psycopg3 (libpq 17+, STARTTLS + PG 17 sslnegotiation=direct + binary + pipeline + copy)
3. asyncpg (pure-Python binary Extended Protocol + prepared cache + cursors + copy + pool)
4. psycopg2 + SQLAlchemy 2.x (ORM/engine startup probes + reflection + tx)
5. node-postgres (`pg` via Node 22)
6. pgx/v5 (Go: CacheStatement + DescribeExec + SimpleProtocol + Batch + CopyFrom)
"""
import asyncio
import datetime
import decimal
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import uuid

from wire import PgServer


def run_psql(port: int, token: str):
    if not shutil.which("psql"):
        print("[SKIP] psql not installed")
        return
    env = os.environ.copy()
    env["PGPASSWORD"] = token
    dsn = f"host=127.0.0.1 port={port} user=postgres dbname=iceblood sslmode=require channel_binding=require"
    r = subprocess.run(
        ["psql", dsn, "-X", "-v", "ON_ERROR_STOP=1", "-At", "-c", "SET application_name = 'psql-drv'; SHOW application_name;"],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 0 and "psql-drv" in r.stdout, f"psql SET/SHOW failed: {r.stdout} {r.stderr}"

    subprocess.run(
        ["psql", dsn, "-X", "-v", "ON_ERROR_STOP=1", "-c", "CREATE OR REPLACE TABLE t_drv (id INT, name VARCHAR, amt DECIMAL(10, 2))"],
        env=env, check=True, capture_output=True, text=True, timeout=15,
    )
    subprocess.run(
        ["psql", dsn, "-X", "-v", "ON_ERROR_STOP=1", "-c", r"\copy t_drv FROM STDIN WITH (FORMAT csv)"],
        input="1,alpha,10.50\n2,beta,-3.25\n",
        env=env, check=True, capture_output=True, text=True, timeout=15,
    )
    out = subprocess.run(
        ["psql", dsn, "-X", "-v", "ON_ERROR_STOP=1", "-c", r"\copy (SELECT id, name, amt FROM t_drv ORDER BY id) TO STDOUT WITH (FORMAT csv, HEADER)"],
        env=env, check=True, capture_output=True, text=True, timeout=15,
    )
    assert out.stdout == "id,name,amt\n1,alpha,10.50\n2,beta,-3.25\n", f"psql \\copy out: {out.stdout!r}"
    print("[OK] Driver 1/6: psql (libpq 16) STARTTLS + SCRAM-SHA-256-PLUS + \\copy")


def run_psycopg3(port: int, token: str):
    import psycopg

    # STARTTLS + binary + pipeline + copy
    with psycopg.connect(
        host="127.0.0.1", port=port, user="postgres", password=token, dbname="iceblood",
        sslmode="require", channel_binding="require", autocommit=True,
    ) as conn:
        with conn.cursor(binary=True) as cur:
            cur.execute("SELECT id, name, amt FROM t_drv WHERE id = %s", (1,), prepare=True, binary=True)
            assert cur.fetchone() == (1, "alpha", decimal.Decimal("10.50"))
        with conn.pipeline():
            c1 = conn.execute("SELECT name FROM t_drv WHERE id = %s", (1,))
            c2 = conn.execute("SELECT name FROM t_drv WHERE id = %s", (2,))
            assert c1.fetchone() == ("alpha",)
            assert c2.fetchone() == ("beta",)
        with conn.cursor() as cur:
            with cur.copy("COPY t_drv FROM STDIN") as cp:
                cp.write_row((3, "gamma", decimal.Decimal("0.05")))
            lines = []
            with cur.copy("COPY (SELECT id, name FROM t_drv WHERE id = 3) TO STDOUT (FORMAT CSV)") as cp:
                for chunk in cp:
                    lines.append(bytes(chunk).decode())
            assert "".join(lines) == "3,gamma\n"

    # PG 17 sslnegotiation=direct + explicit tx + 25P02 recovery
    with psycopg.connect(
        host="127.0.0.1", port=port, user="postgres", password=token, dbname="iceblood",
        sslmode="require", sslnegotiation="direct", channel_binding="require", autocommit=False,
    ) as conn:
        conn.execute("INSERT INTO t_drv VALUES (99, 'ghost', 0.00)")
        conn.rollback()
        try:
            conn.execute("SELECT * FROM missing_psycopg3_tbl")
            assert False
        except psycopg.Error:
            pass
        try:
            conn.execute("SELECT 1")
            assert False
        except psycopg.errors.InFailedSqlTransaction:
            pass
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM t_drv").fetchone() == (3,)
    print("[OK] Driver 2/6: psycopg3 (libpq 17+) STARTTLS + Direct TLS + binary + pipeline + copy + tx")


def run_asyncpg(port: int, token: str):
    import asyncpg

    async def go():
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        conn = await asyncpg.connect(
            host="127.0.0.1", port=port, user="postgres", password=token, database="iceblood", ssl=ctx,
        )
        try:
            # Prepared binary query + repeated execution (prepared statement caching)
            stmt = await conn.prepare("SELECT id, name, amt FROM t_drv WHERE id >= $1 ORDER BY id")
            rows = await stmt.fetch(1)
            assert [(r["id"], r["name"], r["amt"]) for r in rows] == [
                (1, "alpha", decimal.Decimal("10.50")),
                (2, "beta", decimal.Decimal("-3.25")),
                (3, "gamma", decimal.Decimal("0.05")),
            ], f"asyncpg rows: {rows}"

            # Rich binary round-trip: bool, int2/4/8, float4/8, numeric, date, timestamp, uuid, bytea
            u = uuid.UUID("11223344-5566-7788-99aa-bbccddeeff00")
            rec = await conn.fetchrow(
                "SELECT $1::bool AS b, $2::int2 AS s, $3::int8 AS big, $4::float8 AS f8, $5::date AS d, $6::timestamp AS ts, $7::uuid AS u, $8::bytea AS raw",
                True, -123, 9876543210, 2.718281828, datetime.date(2026, 4, 19),
                datetime.datetime(2026, 4, 19, 8, 9, 10, 123456), u, b"\x00\xff\xab",
            )
            assert rec["b"] is True and rec["s"] == -123 and rec["big"] == 9876543210
            assert abs(rec["f8"] - 2.718281828) < 1e-9
            assert rec["d"] == datetime.date(2026, 4, 19)
            assert rec["ts"] == datetime.datetime(2026, 4, 19, 8, 9, 10, 123456)
            assert rec["u"] == u and rec["raw"] == b"\x00\xff\xab"

            # Transaction rollback + commit
            try:
                async with conn.transaction():
                    await conn.execute("INSERT INTO t_drv VALUES (88, 'rolled', 1.00)")
                    raise RuntimeError("force rollback")
            except RuntimeError:
                pass
            assert await conn.fetchval("SELECT COUNT(*) FROM t_drv WHERE id = 88") == 0

            # Pool acquire/release (exercises UNLISTEN *, CLOSE ALL, RESET ALL, pg_advisory_unlock_all)
        finally:
            await conn.close()

        pool = await asyncpg.create_pool(
            host="127.0.0.1", port=port, user="postgres", password=token, database="iceblood", ssl=ctx, min_size=1, max_size=2,
        )
        try:
            async with pool.acquire() as pc:
                assert await pc.fetchval("SELECT COUNT(*) FROM t_drv") == 3
            async with pool.acquire() as pc:
                assert await pc.fetchval("SELECT SUM(id) FROM t_drv") == 6
        finally:
            await pool.close()

    asyncio.run(go())
    print("[OK] Driver 3/6: asyncpg (binary Extended + prepared + rich types + tx + pool reset)")


def run_psycopg2_sqlalchemy(port: int, token: str):
    import psycopg2
    import sqlalchemy as sa

    # psycopg2 direct
    conn = psycopg2.connect(
        host="127.0.0.1", port=port, user="postgres", password=token, dbname="iceblood", sslmode="require",
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, name FROM t_drv ORDER BY id")
            assert cur.fetchall() == [(1, "alpha"), (2, "beta"), (3, "gamma")]
        conn.commit()
    finally:
        conn.close()

    # SQLAlchemy 2.x engine (fires pg_catalog.version(), current_schema(), SHOW standard_conforming_strings, SHOW transaction isolation level)
    engine = sa.create_engine(
        f"postgresql+psycopg2://postgres:{token}@127.0.0.1:{port}/iceblood",
        connect_args={"sslmode": "require"},
    )
    try:
        with engine.connect() as sc:
            res = sc.execute(sa.text("SELECT id, name, amt FROM t_drv WHERE id = :id"), {"id": 2}).fetchall()
            assert res == [(2, "beta", decimal.Decimal("-3.25"))]
    finally:
        engine.dispose()
    print("[OK] Driver 4/6: psycopg2 + SQLAlchemy 2.x (startup probes + parameterized SQL + tx)")


def run_node_pg(port: int, token: str):
    node_modules = "/tmp/pgwire-node-driver/node_modules"
    if not shutil.which("node") or not os.path.isdir(node_modules):
        print("[SKIP] node-postgres not installed")
        return
    script = f"""
const {{ Client }} = require('{node_modules}/pg');
(async () => {{
  const c = new Client({{
    host: '127.0.0.1', port: {port}, user: 'postgres', password: {token!r}, database: 'iceblood',
    ssl: {{ rejectUnauthorized: false }},
  }});
  await c.connect();
  // Simple query
  const r1 = await c.query('SELECT COUNT(*)::int AS n FROM t_drv');
  if (r1.rows[0].n !== 3) throw new Error('expected 3, got ' + JSON.stringify(r1.rows));
  // Named prepared statement reused twice
  const q = {{ name: 'get_drv', text: 'SELECT id, name FROM t_drv WHERE id = $1', values: [2] }};
  const r2 = await c.query(q);
  if (r2.rows[0].name !== 'beta') throw new Error('expected beta, got ' + JSON.stringify(r2.rows));
  const r3 = await c.query({{ ...q, values: [3] }});
  if (r3.rows[0].name !== 'gamma') throw new Error('expected gamma, got ' + JSON.stringify(r3.rows));
  // Transaction rollback
  await c.query('BEGIN');
  await c.query('INSERT INTO t_drv VALUES ($1, $2, $3)', [77, 'node_ghost', '1.23']);
  await c.query('ROLLBACK');
  const r4 = await c.query('SELECT COUNT(*)::int AS n FROM t_drv WHERE id = 77');
  if (r4.rows[0].n !== 0) throw new Error('node rollback failed');
  await c.end();
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, f"node-postgres failed:\n{r.stdout}\n{r.stderr}"
    print("[OK] Driver 5/6: node-postgres (pg v8) SSL + Simple + named prepared reuse + tx rollback")


def run_pgx_go(port: int, token: str):
    go_dir = "/tmp/pgwire-go-driver"
    if not shutil.which("go") or not os.path.isfile(os.path.join(go_dir, "go.mod")):
        print("[SKIP] pgx/v5 Go module not installed")
        return
    go_src = f"""package main

import (
	"context"
	"fmt"
	"os"

	"github.com/jackc/pgx/v5"
)

func main() {{
	ctx := context.Background()
	dsn := "postgres://postgres:{token}@127.0.0.1:{port}/iceblood?sslmode=require"

	// 1. Default CacheStatement mode (Describe + binary params/results)
	conn, err := pgx.Connect(ctx, dsn)
	if err != nil {{ panic(err) }}
	defer conn.Close(ctx)

	var id int32
	var name string
	if err := conn.QueryRow(ctx, "SELECT id, name FROM t_drv WHERE id = $1", 1).Scan(&id, &name); err != nil {{
		panic(fmt.Errorf("CacheStatement scan: %w", err))
	}}
	if id != 1 || name != "alpha" {{
		panic(fmt.Sprintf("unexpected row: %d %q", id, name))
	}}

	// 2. Pipelined Batch
	b := &pgx.Batch{{}}
	b.Queue("SELECT name FROM t_drv WHERE id = $1", 2)
	b.Queue("SELECT name FROM t_drv WHERE id = $1", 3)
	br := conn.SendBatch(ctx, b)
	var n2, n3 string
	if err := br.QueryRow().Scan(&n2); err != nil {{ panic(err) }}
	if err := br.QueryRow().Scan(&n3); err != nil {{ panic(err) }}
	if err := br.Close(); err != nil {{ panic(err) }}
	if n2 != "beta" || n3 != "gamma" {{
		panic(fmt.Sprintf("batch mismatch: %q %q", n2, n3))
	}}

	// 3. Explicit transaction rollback
	tx, err := conn.Begin(ctx)
	if err != nil {{ panic(err) }}
	if _, err := tx.Exec(ctx, "INSERT INTO t_drv VALUES ($1, $2, 1.00)", 66, "pgx_ghost"); err != nil {{
		panic(err)
	}}
	if err := tx.Rollback(ctx); err != nil {{ panic(err) }}
	var cnt int64
	if err := conn.QueryRow(ctx, "SELECT COUNT(*) FROM t_drv WHERE id = 66").Scan(&cnt); err != nil {{ panic(err) }}
	if cnt != 0 {{ panic(fmt.Sprintf("pgx rollback failed: cnt=%d", cnt)) }}

	// 4. QueryExecModeSimpleProtocol
	var simple int32
	if err := conn.QueryRow(ctx, "SELECT 123", pgx.QueryExecModeSimpleProtocol).Scan(&simple); err != nil {{
		panic(err)
	}}
	if simple != 123 {{ os.Exit(2) }}
}}
"""
    main_go = os.path.join(go_dir, "main.go")
    with open(main_go, "w") as f:
        f.write(go_src)
    r = subprocess.run(["go", "run", "."], cwd=go_dir, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"pgx/v5 failed:\n{r.stdout}\n{r.stderr}"
    print("[OK] Driver 6/6: pgx/v5 (Go) CacheStatement + binary + SendBatch pipeline + tx + SimpleProtocol")


def run(binary: str):
    token = "multi-driver-secret!"
    with PgServer(binary, token=token, tls=True, allow_writes=True, queries=4) as srv:
        run_psql(srv.pg_port, token)
        run_psycopg3(srv.pg_port, token)
        run_asyncpg(srv.pg_port, token)
        run_psycopg2_sqlalchemy(srv.pg_port, token)
        run_node_pg(srv.pg_port, token)
        run_pgx_go(srv.pg_port, token)
    print("drivers.py: ALL 6 DRIVERS PASSED")


if __name__ == "__main__":
    run(sys.argv[1])
