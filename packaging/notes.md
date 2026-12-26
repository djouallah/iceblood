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

**Upgrade from 0.2.0 if you load many CSV, JSON or Avro files at once.** 0.2.0 can run out of memory where 0.1.5 did not.

## Fixed

- **Memory**: `CREATE TABLE AS` and `INSERT .. SELECT` from many CSV, JSON or Avro files held nearly all rows until the query ended, a regression in 0.2.0. 100 CSV files, 8 GB in total, now peak at 3.2 GB instead of 8.2 GB, and load in 45 s instead of 61 s, on 4 cores. The rows that wait behind one slow or very large first file have a limit too.
- **Memory between statements**: the shell, the Python and Node packages and dbt return freed memory to the system once no statement follows.
- **`COPY` to CSV and JSON** keeps the order of its source, as `COPY` to Parquet does. Earlier versions could mix the rows. Keeping the order makes these copies somewhat slower, most of all with little memory.
- **Quantiles of `FLOAT`**: `median`, `quantile_cont`, `mad` and `approx_quantile` returned values that no `FLOAT` is, so values that print alike stayed apart in `DISTINCT`, `GROUP BY` and joins.
- **`product(x ORDER BY y)`** keeps its order for integers too, which decides between 0 and `NaN` when a product overflows.
- **Quoted numbers in `IN` lists** with a text column and a number, such as `'1.5' IN (y, 10)`, are read as the type of the number, as in DuckDB.
- **REST catalogs**: when a catalog refuses a commit, the error carries the catalog's reason instead of blaming another writer. `CREATE OR REPLACE TABLE` no longer sends a redundant removal of the branch `main`, which some catalogs may refuse.

Everything else is as in [0.2.0](https://github.com/nicosuave/iceblood/releases/tag/v0.2.0), whose notes list what is new since 0.1.5.
