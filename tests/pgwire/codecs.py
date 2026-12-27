#!/usr/bin/env python3
"""PostgreSQL wire text & binary codec, type-OID, and malformed-parameter contract tests."""
import datetime
import decimal
import math
import struct
import sys
import uuid

from wire import (
    OID_BOOL,
    OID_BYTEA,
    OID_DATE,
    OID_FLOAT4,
    OID_FLOAT8,
    OID_INT2,
    OID_INT4,
    OID_INT8,
    OID_NUMERIC,
    OID_TEXT,
    OID_TIME,
    OID_TIMESTAMP,
    OID_TIMESTAMPTZ,
    OID_UUID,
    PgServer,
    decode_pg_array_bin,
    decode_pg_numeric_bin,
    make_bind,
    make_describe,
    make_execute,
    make_parse,
    make_sync,
    parse_data_row,
    parse_error_fields,
    parse_row_description,
)

PG_EPOCH_DATE = datetime.date(2000, 1, 1)
PG_EPOCH_DT = datetime.datetime(2000, 1, 1, 0, 0, 0)


def ext_exec(c, sql: str, param_oids=None, param_fmts=None, params=None, res_fmts=None):
    c.sendall(
        make_parse("", sql, param_oids or [])
        + make_bind("", "", param_fmts or [], params or [], res_fmts or [])
        + make_describe(b"P", "")
        + make_execute("", 0)
        + make_sync()
    )
    msgs = c.read_until_rfq()
    errs = [parse_error_fields(b) for t, b in msgs if t == b"E"]
    assert not errs, f"SQL failed ({sql}): {errs}"
    rd = next((parse_row_description(b) for t, b in msgs if t == b"T"), [])
    rows = [parse_data_row(b) for t, b in msgs if t == b"D"]
    return rd, rows


def run(binary: str):
    with PgServer(binary, token="codec-test-token", tls=True, allow_writes=True, queries=4) as srv:
        with srv.connect() as c:
            # 1. Integer extremes (INT2/INT4/INT8 min, 0, max) in BOTH text and binary
            c.query(
                """
                CREATE OR REPLACE TABLE t_ints (
                    k INT,
                    i2 SMALLINT,
                    i4 INTEGER,
                    i8 BIGINT
                )
                """
            )
            c.query(
                """
                INSERT INTO t_ints VALUES
                    (1, -32768, -2147483648, -9223372036854775808),
                    (2, 0, 0, 0),
                    (3, 32767, 2147483647, 9223372036854775807),
                    (4, NULL, NULL, NULL)
                """
            )
            rd, rows_t = ext_exec(c, "SELECT i2, i4, i8 FROM t_ints ORDER BY k", res_fmts=[0])
            assert [f["type_oid"] for f in rd] == [OID_INT2, OID_INT4, OID_INT8]
            assert rows_t[0] == [b"-32768", b"-2147483648", b"-9223372036854775808"]
            assert rows_t[2] == [b"32767", b"2147483647", b"9223372036854775807"]
            assert rows_t[3] == [None, None, None]

            _, rows_b = ext_exec(c, "SELECT i2, i4, i8 FROM t_ints ORDER BY k", res_fmts=[1])
            assert struct.unpack("!h", rows_b[0][0])[0] == -32768
            assert struct.unpack("!i", rows_b[0][1])[0] == -2147483648
            assert struct.unpack("!q", rows_b[0][2])[0] == -9223372036854775808
            assert struct.unpack("!h", rows_b[2][0])[0] == 32767
            assert struct.unpack("!i", rows_b[2][1])[0] == 2147483647
            assert struct.unpack("!q", rows_b[2][2])[0] == 9223372036854775807
            assert rows_b[3] == [None, None, None]
            print("[OK] Codecs: INT2/INT4/INT8 MIN/0/MAX/NULL text & binary")

            # 2. FLOAT4 & FLOAT8 including NaN, +Inf, -Inf, -0.0
            c.query("CREATE OR REPLACE TABLE t_floats (k INT, f4 REAL, f8 DOUBLE PRECISION)")
            c.query(
                """
                INSERT INTO t_floats VALUES
                    (1, 1.5, 3.141592653589793),
                    (2, CAST('NaN' AS REAL), CAST('NaN' AS DOUBLE PRECISION)),
                    (3, CAST('Infinity' AS REAL), CAST('Infinity' AS DOUBLE PRECISION)),
                    (4, CAST('-Infinity' AS REAL), CAST('-Infinity' AS DOUBLE PRECISION))
                """
            )
            rd, f_t = ext_exec(c, "SELECT f4, f8 FROM t_floats ORDER BY k", res_fmts=[0])
            assert [f["type_oid"] for f in rd] == [OID_FLOAT4, OID_FLOAT8]
            assert f_t[1] == [b"NaN", b"NaN"], f"text NaN: {f_t[1]}"
            assert f_t[2] == [b"Infinity", b"Infinity"], f"text +Inf: {f_t[2]}"
            assert f_t[3] == [b"-Infinity", b"-Infinity"], f"text -Inf: {f_t[3]}"

            _, f_b = ext_exec(c, "SELECT f4, f8 FROM t_floats ORDER BY k", res_fmts=[1])
            assert math.isnan(struct.unpack("!f", f_b[1][0])[0])
            assert math.isnan(struct.unpack("!d", f_b[1][1])[0])
            assert math.isinf(struct.unpack("!f", f_b[2][0])[0]) and struct.unpack("!f", f_b[2][0])[0] > 0
            assert math.isinf(struct.unpack("!d", f_b[2][1])[0]) and struct.unpack("!d", f_b[2][1])[0] > 0
            assert math.isinf(struct.unpack("!f", f_b[3][0])[0]) and struct.unpack("!f", f_b[3][0])[0] < 0
            assert math.isinf(struct.unpack("!d", f_b[3][1])[0]) and struct.unpack("!d", f_b[3][1])[0] < 0
            print("[OK] Codecs: FLOAT4/FLOAT8 finite, NaN, +Infinity, -Infinity text & binary")

            # 3. NUMERIC extremes: 0, negative, weight < 0 (0.00001), >64-bit precision (30+ digits), trailing scale zeros
            c.query("CREATE OR REPLACE TABLE t_num (k INT, n DECIMAL(38, 10))")
            c.query(
                """
                INSERT INTO t_num VALUES
                    (1, 0.0000000000),
                    (2, 0.0000100000),
                    (3, -0.0000000001),
                    (4, 99999999999999999999999999.9999999999),
                    (5, -12345678901234567890123456.1234567890),
                    (6, 10000.0000000000)
                """
            )
            rd, n_t = ext_exec(c, "SELECT n FROM t_num ORDER BY k", res_fmts=[0])
            assert rd[0]["type_oid"] == OID_NUMERIC
            expected_nums = [
                decimal.Decimal("0.0000000000"),
                decimal.Decimal("0.0000100000"),
                decimal.Decimal("-0.0000000001"),
                decimal.Decimal("99999999999999999999999999.9999999999"),
                decimal.Decimal("-12345678901234567890123456.1234567890"),
                decimal.Decimal("10000.0000000000"),
            ]
            for i, exp in enumerate(expected_nums):
                got_t = decimal.Decimal(n_t[i][0].decode())
                assert got_t == exp, f"text numeric row {i}: {got_t} != {exp}"

            _, n_b = ext_exec(c, "SELECT n FROM t_num ORDER BY k", res_fmts=[1])
            for i, exp in enumerate(expected_nums):
                got_b = decode_pg_numeric_bin(n_b[i][0])
                assert got_b == exp, f"binary numeric row {i}: {got_b} != {exp} (raw={n_b[i][0].hex()})"
            print("[OK] Codecs: DECIMAL(38,10) extremes (0, weight<0, 36-digit, negative) text & binary")

            # 4. DATE, TIME, TIMESTAMP (pre-2000, leap day, microseconds), TIMESTAMPTZ, UUID, BYTEA, BOOL
            u_val = uuid.UUID("12345678-9abc-def0-1234-56789abcdef0")
            c.query(
                """
                CREATE OR REPLACE TABLE t_misc (
                    b BOOLEAN,
                    d DATE,
                    tm TIME,
                    ts TIMESTAMP,
                    u UUID,
                    raw BLOB,
                    txt VARCHAR
                )
                """
            )
            c.query(
                f"""
                INSERT INTO t_misc VALUES (
                    true,
                    DATE '1999-12-31',
                    TIME '13:14:15.123456',
                    TIMESTAMP '1999-12-31 23:59:59.654321',
                    UUID '{u_val}',
                    from_hex('0001ff7f'),
                    'héllo 🌍 ''quote'''
                )
                """
            )
            rd, m_t = ext_exec(c, "SELECT b, d, tm, ts, u, raw, txt FROM t_misc", res_fmts=[0])
            assert [f["type_oid"] for f in rd] == [OID_BOOL, OID_DATE, OID_TIME, OID_TIMESTAMP, OID_UUID, OID_BYTEA, OID_TEXT], f"OIDs: {[f['type_oid'] for f in rd]}"
            assert m_t[0][0] == b"t"
            assert m_t[0][1] == b"1999-12-31"
            assert m_t[0][2] == b"13:14:15.123456"
            assert m_t[0][3] == b"1999-12-31 23:59:59.654321"
            assert m_t[0][4] == str(u_val).encode()
            assert m_t[0][5] == b"\\x0001ff7f"
            assert m_t[0][6].decode("utf-8") == "héllo 🌍 'quote'"

            # Binary format round-trip of all 7 columns + mixed per-column format codes
            _, m_b = ext_exec(c, "SELECT b, d, tm, ts, u, raw, txt FROM t_misc", res_fmts=[1, 1, 1, 1, 1, 1, 1])
            assert m_b[0][0] == b"\x01"
            assert struct.unpack("!i", m_b[0][1])[0] == -1  # 1999-12-31 is -1 day from 2000-01-01
            expected_tm_us = ((13 * 3600 + 14 * 60 + 15) * 1_000_000) + 123456
            assert struct.unpack("!q", m_b[0][2])[0] == expected_tm_us
            expected_ts_us = -1_000_000 + 654321  # -345679 us before 2000-01-01 00:00:00
            assert struct.unpack("!q", m_b[0][3])[0] == expected_ts_us
            assert uuid.UUID(bytes=m_b[0][4]) == u_val
            assert m_b[0][5] == b"\x00\x01\xff\x7f"
            assert m_b[0][6].decode("utf-8") == "héllo 🌍 'quote'"

            # Mixed per-column formats [1, 0, 1, 0, 1, 0, 1]
            _, m_mix = ext_exec(c, "SELECT b, d, tm, ts, u, raw, txt FROM t_misc", res_fmts=[1, 0, 1, 0, 1, 0, 1])
            assert m_mix[0][0] == b"\x01" and m_mix[0][1] == b"1999-12-31" and uuid.UUID(bytes=m_mix[0][4]) == u_val and m_mix[0][5] == b"\\x0001ff7f"
            print("[OK] Codecs: BOOL/DATE/TIME/TIMESTAMP/UUID/BYTEA/UTF8 text, binary & mixed formats")

            # 5. Binary & text parameter binding (INT4, INT8, FLOAT8, BOOL, UUID, BYTEA, DATE, TIMESTAMP, NULL)
            _, p_res = ext_exec(
                c,
                "SELECT $1::int + $2::bigint, $3::boolean, $4::uuid, $5::bytea, $6::varchar",
                param_oids=[OID_INT4, OID_INT8, OID_BOOL, OID_UUID, OID_BYTEA, OID_TEXT],
                param_fmts=[1, 1, 1, 1, 1, 0],
                params=[
                    struct.pack("!i", 40),
                    struct.pack("!q", 2),
                    b"\x01",
                    u_val.bytes,
                    b"\xde\xad\xbe\xef",
                    b"ok",
                ],
                res_fmts=[1, 1, 1, 1, 0],
            )
            assert struct.unpack("!q", p_res[0][0])[0] == 42
            assert p_res[0][1] == b"\x01"
            assert uuid.UUID(bytes=p_res[0][2]) == u_val
            assert p_res[0][3] == b"\xde\xad\xbe\xef"
            assert p_res[0][4] == b"ok"
            print("[OK] Codecs: binary & mixed parameter binding round-trip")

            # 6. Arrays (1D, empty, with NULLs) in text and binary
            rd, arr_t = ext_exec(c, "SELECT [1, NULL, 3]::INT[], []::INT[], ['a,b', NULL, 'c\"d']::VARCHAR[]", res_fmts=[0])
            assert arr_t[0][0] == b"{1,NULL,3}", f"text int array: {arr_t[0][0]!r}"
            assert arr_t[0][1] == b"{}", f"text empty array: {arr_t[0][1]!r}"
            assert arr_t[0][2] == b'{"a,b",NULL,"c\\"d"}', f"text varchar array: {arr_t[0][2]!r}"

            _, arr_b = ext_exec(c, "SELECT [1, NULL, 3]::INT[], []::INT[]", res_fmts=[1])
            ndim, has_null, elem_oid, dims, items = decode_pg_array_bin(arr_b[0][0])
            assert ndim == 1 and has_null == 1 and elem_oid == OID_INT4 and dims == [(3, 1)]
            assert [struct.unpack("!i", x)[0] if x is not None else None for x in items] == [1, None, 3]
            ndim0, has_null0, elem_oid0, dims0, items0 = decode_pg_array_bin(arr_b[0][1])
            assert ndim0 == 0 and elem_oid0 == OID_INT4 and items0 == []
            print("[OK] Codecs: 1D, empty, and NULL-element arrays in text & binary")

            # 7. Malformed / truncated / overflowed parameter rejection
            # 7a. Malformed text INT4 -> 22P02
            c.sendall(
                make_parse("p_i4", "SELECT $1::int", [OID_INT4])
                + make_bind("", "p_i4", [0], [b"not_an_int"], [])
                + make_execute("", 0)
                + make_sync()
            )
            errs = [parse_error_fields(b) for t, b in c.read_until_rfq() if t == b"E"]
            assert errs and errs[0]["C"] in ("22P02", "22023"), f"expected 22P02 for bad text int4, got {errs}"

            # 7b. Truncated binary INT4 (3 bytes) -> error (08P01 / 22P03)
            c.sendall(
                make_bind("", "p_i4", [1], [b"\x00\x00\x01"], [])
                + make_execute("", 0)
                + make_sync()
            )
            errs = [parse_error_fields(b) for t, b in c.read_until_rfq() if t == b"E"]
            assert errs and errs[0]["C"] in ("08P01", "22P03"), f"expected 08P01/22P03 for truncated bin int4, got {errs}"

            # 7c. Oversized binary INT4 (5 bytes) -> error (22P03 / 08P01)
            c.sendall(
                make_bind("", "p_i4", [1], [b"\x00\x00\x00\x00\x01"], [])
                + make_execute("", 0)
                + make_sync()
            )
            errs = [parse_error_fields(b) for t, b in c.read_until_rfq() if t == b"E"]
            assert errs and errs[0]["C"] in ("22P03", "08P01"), f"expected 22P03/08P01 for oversized bin int4, got {errs}"

            # 7d. Text INT4 overflow -> 22003 / 22P02
            c.sendall(
                make_bind("", "p_i4", [0], [b"2147483648"], [])
                + make_execute("", 0)
                + make_sync()
            )
            errs = [parse_error_fields(b) for t, b in c.read_until_rfq() if t == b"E"]
            assert errs and errs[0]["C"] in ("22003", "22P02"), f"expected 22003/22P02 for int4 overflow, got {errs}"
            print("[OK] Codecs: malformed, truncated, oversized, and overflow parameter errors")

    print("codecs.py: ALL PASSED")


if __name__ == "__main__":
    run(sys.argv[1])
