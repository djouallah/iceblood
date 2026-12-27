| System | Download |
|---|---|
| macOS 15 or newer, Apple Silicon | `macos-arm64.tar.gz` |
| Debian 12, Ubuntu 22.04 or newer | `.deb`: `sudo apt install ./iceblood_*.deb` |
| Fedora, RHEL 9 or newer | `.rpm`: `sudo dnf install ./iceblood-*.rpm` |
| Other Linux with glibc 2.34 or newer | `linux-x86_64.tar.gz`, `linux-arm64.tar.gz` |
| Windows, x86-64 | `windows-x86_64.zip` |
| [Notebook](https://github.com/nicosuave/iceblood/blob/main/docs/notebook.md), macOS 15 or newer, Apple Silicon | `notebook-…-macos-arm64.zip` |
| Notebook, Windows, x86-64 | `notebook-…-windows-x86_64.zip` |

x86-64 processors need AVX2. Every file has its SHA-256 in a file of the same name with `.sha256` after it.

The macOS command isn't notarized by Apple, unlike the notebook's app, so macOS refuses to open it when a browser downloaded it.

[Getting started](https://github.com/nicosuave/iceblood/blob/main/docs/getting-started.md) · [Documentation](https://iceblood.org)

## New

- **[Iceberg SQL catalogs in PostgreSQL](https://github.com/nicosuave/iceblood/blob/main/docs/storage.md#iceberg-sql-catalogs-postgresql)**: `ATTACH` reads and writes the catalogs of PyIceberg's `SqlCatalog` and Iceberg Java's `JdbcCatalog`, without a catalog service. TLS 1.3 only.
- **[DuckLake](https://github.com/nicosuave/iceblood/blob/main/docs/storage.md#ducklake)** 1.0 and 1.1 catalogs in SQLite and PostgreSQL, read-only: `ATTACH 'ducklake:sqlite:..'`, `ATTACH 'ducklake:postgres:..'` and `read_ducklake(..)`.
- **`INSERT OVERWRITE`** replaces a table, or with `SET iceberg_partition_overwrite_mode = 'dynamic'` the partitions that receive rows, in one snapshot.
- **Sequences are stored** in the catalog or folder and shared by all sessions, those of `iceblood serve` included. `CREATE TEMP SEQUENCE` makes one for the session.
- **`ALTER TABLE .. RENAME TO`** and `ALTER VIEW .. RENAME TO` work in a local `--folder`.
- **Indexes**: `CREATE INDEX` writes Parquet Bloom filters for lookups by value, and `CREATE UNIQUE INDEX` takes expressions such as `lower(name)`. 0.2.2 and older refuse to write to a table with a unique index over expressions.
- **Geometry**: `ST_Intersects`, `ST_Contains`, `ST_Within`, `ST_DWithin` and `ST_MakeEnvelope`. GeoParquet columns are read as `GEOMETRY`, and filters by place skip row groups by GeoParquet's covering columns.
- **Collations** of 140 languages and regions, such as `COLLATE de`, with `PRAGMA collations` and `icu_sort_key`.
- **Secrets and settings**: `CREATE SECRET (TYPE http, ..)` for files behind a token, `max_temp_directory_size`, `home_directory`, and expressions in `ATTACH`, `CREATE SECRET` and `SET`.
- **Smaller additions**: `PARTITION_PATH` in `COPY`, `MERGE .. INSERT DEFAULT VALUES`, `DELETE .. RETURNING rowid`, `ALTER COLUMN .. TYPE .. USING` with more expressions, lists of fixed-length lists, and `TIMESTAMP(0)` and `TIMESTAMP(3)`, which keep their precision.

## Faster, in less memory

- **`iceblood serve` with many clients**: short queries no longer wait behind long ones, equal queries that are in flight run once, and all queries share one request limit and the ranges that they download. Queries wait for the memory that they need, use what others leave, and spill before the machine or its container runs out. A client with many queries doesn't hold up one with a few. Slow readers no longer fill the disk, and connections past the limit wait instead of being dropped.
- **Queries**: the first or last rows per key, medians and modes over partitions, `ASOF`, `LATERAL` and `FULL` joins below a `WHERE`, range joins, `UNPIVOT` and `UNNEST`, `list(DISTINCT x)`, groupings by nearly unique texts, and text functions.
- **Tables**: files written with an `ORDER BY` declare their order, so later sorts by it are skipped. `min` and `max` over whole Iceberg tables are answered from manifests. `rewrite_data_files` encodes while it reads, in the memory of an `INSERT`.
- **Object storage**: fewer requests to open lists of files, and needed reads go before reads ahead.

## Fixed

- **`IN` and `BETWEEN` with numbers of different types**: with a `DOUBLE` or `FLOAT` among them, such as `x IN (0.1, 1e1)`, each value was compared in a type of its own, so rows could match that don't, or the other way round. All earlier versions have this fault.
- **Geometries**: boxes over the antimeridian lost rows, and `ORDER BY`, `min` and `max` of geometries compared their stored bytes.
- **Files that differ**: a Parquet column without any value, as pandas writes it, could make the values of other files read as `NULL` or fail the query. Columns of other types than in the first file are cast, as in DuckDB, for up to 64 files.
- **`TIMETZ`**: offsets with seconds are read, and only `Z` stands for UTC.
- **`DISTINCT`, `GROUP BY`, `UNION`, `EXCEPT` and `INTERSECT`** over more than 63 columns failed.
- **Errors**: a failed read of metadata is no longer taken for a missing file, and a `COMMIT` whose answer was lost keeps its files.

## Changed

- `CREATE SEQUENCE` stores the sequence. Scripts that make one per session should use `CREATE TEMP SEQUENCE`.
- `current_schema()` is `main` if no schema is set, before an empty text.
- `st_asgeojson` returns `JSON`, before `VARCHAR`.
- GeoParquet columns are `GEOMETRY`, before `BLOB`. `SET enable_geoparquet_conversion = false` restores that.
- `--trials 0` of `iceblood serve` also turns off the places kept for short queries.

Differences from DuckDB that remain are listed in the [SQL reference](https://github.com/nicosuave/iceblood/blob/main/docs/sql.md).
