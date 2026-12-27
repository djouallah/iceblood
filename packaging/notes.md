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

Loads of many CSV files into tables are several times faster than in 0.2.1.

## Faster

- **`CREATE TABLE AS` and `INSERT .. SELECT` from CSV files with conditions on text columns** test `=`, `IN`, ranges and prefixes on the bytes of a value, and don't build the other values of rows that fail. Rows behind a late file are encoded by all workers while it is still read. With `auto_detect = false`, files are opened together, with one small read each.
- **`MERGE` from many CSV or JSON files** streams them through the join instead of holding them in memory, if the target is smaller.

## Fixed

- **`COPY` of a `UNION ALL`** to CSV and JSON could write the rows of a later branch before those of an earlier one.
- **`read_csv` with `columns`** took a header with an empty name for a row of data.

## Changed

- With `auto_detect = false`, `read_csv` reports a faulty row when the scan reaches it, no longer before the query starts, as in DuckDB. A query that doesn't reach the row succeeds.

Everything else is as in [0.2.1](https://github.com/nicosuave/iceblood/releases/tag/v0.2.1). The notes of [0.2.0](https://github.com/nicosuave/iceblood/releases/tag/v0.2.0) list what is new since 0.1.5.
