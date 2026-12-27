# DuckLake

Compares the reader in [pkg/ducklake](../../pkg/ducklake) with DuckDB's `ducklake` extension. The scripts need the Python package `duckdb`,
and for `--postgres` a server on which they may create schemas (`dl1`, `dl2`, .., and `dllive`).

`compare.py ICEBLOOD` writes random catalogs of version 1.0 and 1.1: inlined rows and deletes, delete files and deletion vectors, partitions,
columns that are added, dropped, renamed and widened, merged and rewritten files, files from elsewhere, and expired snapshots, with every
type that DuckLake has, and views that read tables, versions of them and other views. Both engines answer the same queries, now and at older snapshots. 10 rounds take about 40 seconds.

```sh
python3 compare.py ./iceblood --rounds 10
python3 compare.py ./iceblood --rounds 10 --postgres 'host=127.0.0.1 port=5432 user=postgres dbname=lake'
```

`encrypted.py ICEBLOOD SEED N` asks N random queries of larger tables in encrypted files: several row groups and many pages per column chunk,
every codec, both page versions, delete files, partitions and a column added later.

`live.py ICEBLOOD` reads a catalog while DuckDB commits to it, with SQLite's rollback journal, with its write-ahead log and on PostgreSQL.
Each snapshot has 10 rows in succession, so an answer that mixes two of them shows.

`crashes.py ICEBLOOD` lets several processes write to a catalog at once, SQLite's own among them, and kills a write at each of its system calls
(with `strace`). Every change that was reported as done must be there, and SQLite, DuckDB and iceblood must find the state before or after it.

`codecs.py ICEBLOOD` compares rows that are inlined in catalogs in DuckDB files, with each of DuckDB's codecs, in blocks of 16 and 256 KiB
and with texts longer than a block.

`hostile.py ICEBLOOD` attaches PostgreSQL servers that break the protocol. Each has to end in an error, without the password in it.
