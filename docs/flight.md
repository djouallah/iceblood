# Arrow Flight and Flight SQL

`iceblood serve` speaks [Apache Arrow Flight](https://arrow.apache.org/docs/format/Flight.html) and [Flight SQL](https://arrow.apache.org/docs/format/FlightSql.html) over HTTP/2 and gRPC on the same `--listen` address as the HTTP/1.1 protocol. No extra port or flag is required: cleartext connections are identified by the HTTP/2 connection preface (`PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n`), and TLS connections (`--cert`, `--key`) negotiate `h2` or `http/1.1` via ALPN.

The HTTP/2, HPACK, gRPC, Protobuf, Flight, and Flight SQL stack is implemented in pure Blood (`pkg/flight`) with zero external dependencies.

## Quick start

### Python (`pyarrow.flight`)

```python
import pyarrow.flight as fl

client = fl.FlightClient("grpc://127.0.0.1:8123")
info = client.get_flight_info(fl.FlightDescriptor.for_command(b"SELECT region, count(*) AS n FROM shop.orders GROUP BY region"))
print(client.do_get(info.endpoints[0].ticket).read_all())
```

### Flight SQL (`adbc-driver-flightsql`)

```python
import adbc_driver_flightsql.dbapi as flightsql

with flightsql.connect("grpc://127.0.0.1:8123", autocommit=True) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT id, total FROM shop.orders WHERE id > ? ORDER BY id", (1,))
        print(cur.fetch_arrow_table())
```

## Supported RPCs

| RPC | Behavior |
|---|---|
| `Handshake` | Validates `Authorization: Bearer <token>`, HTTP Basic, or protobuf `BasicAuth` against `ICEBLOOD_TOKEN` and returns `authorization: Bearer <token>` in response headers. Succeeds without credentials when no token is configured |
| `GetFlightInfo` | Accepts Flight SQL commands (`CommandStatementQuery`, `CommandPreparedStatementQuery`, catalog/metadata commands), raw UTF-8 SQL in `FlightDescriptor.CMD`, or table identifiers in `FlightDescriptor.PATH`. Plans schema without executing and returns a single-endpoint `FlightInfo` |
| `GetSchema` | Same descriptors as `GetFlightInfo`, returning `SchemaResult` |
| `DoGet` | Streams Arrow IPC batches directly from engine subprocesses into `FlightData` frames with HTTP/2 flow control (`WINDOW_UPDATE`) and cooperative cancellation on `RST_STREAM`. Also accepts raw UTF-8 SQL tickets directly |
| `ListFlights` | Lists tables across attached catalogs/folders as `PATH` descriptors (optionally filtered by substring in `Criteria.expression`) |
| `DoPut` | Executes `CommandStatementUpdate`, binds parameter batches on `CommandPreparedStatementQuery`, and executes `CommandPreparedStatementUpdate` |
| `DoAction` | `CreatePreparedStatement`, `ClosePreparedStatement`, `BeginTransaction`, `EndTransaction`, `CancelFlightInfo`, `CancelQuery` |
| `ListActions` | Advertises the supported actions above |
| `DoExchange` | Returns `UNIMPLEMENTED` |

## Flight SQL metadata

| Command | Output |
|---|---|
| `CommandGetCatalogs` | Single unnamed catalog `""` |
| `CommandGetDbSchemas` | Dotted namespace names (plus `""` when top-level tables exist), filtered by SQL `LIKE` pattern |
| `CommandGetTables` | Tables (`table_type = "TABLE"`), with optional encapsulated Arrow IPC `table_schema` when `include_schema = true` |
| `CommandGetTableTypes` | `["TABLE"]` |
| `CommandGetSqlInfo` | Server name, version, read-only status, transaction support, cancellation, identifier quoting, and null ordering |
| `CommandGetPrimaryKeys`, `CommandGetImportedKeys`, `CommandGetExportedKeys`, `CommandGetCrossReference`, `CommandGetXdbcTypeInfo` | Empty result streams with standard Flight SQL schemas |

## Authentication, TLS, and execution limits

- **Tokens**: When `ICEBLOOD_TOKEN` is set, all Flight RPCs except `Handshake` require `authorization: Bearer <token>` (compared in constant time); missing or invalid tokens return gRPC `UNAUTHENTICATED` (16). Clients using basic auth via `Handshake` (such as `FlightClient.authenticate_basic_token`) receive a bearer token in response headers.
- **TLS**: With `--cert` and `--key`, connect using `grpc+tls://host:port`. The listener negotiates `h2` for gRPC/Flight and `http/1.1` for HTTP clients via ALPN.
- **Writes and transactions**: DML/DDL (`CommandStatementUpdate`, `CommandPreparedStatementUpdate`) and Flight SQL transactions (`BeginTransaction` / `EndTransaction`) require `--allow-writes` and share the server's `--transactions` and `--transaction-timeout` limits.
- **Process isolation and memory governance**: Queries execute in the same managed engine subprocesses as HTTP/1.1 queries, with identical `--queries`, `--memory`, `--total-memory`, `--engine-memory`, `--cache-memory`, and `--allow-paths` enforcement.
