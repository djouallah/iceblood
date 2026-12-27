# TPC-H SF100 on local Parquet

Warm and first-run latency on an Apple M5 Pro laptop (18 threads, 64 GB), warm with iceblood c9bea8d4 on 2026-12-25, first runs with 0ea162d1 on 2026-12-27, run in [Quixote](https://quixote.sh)'s own benchmark suite with iceblood and [blood_sql](https://github.com/pauldix/blood_sql) added, on first runs also [Lakeserve](https://github.com/contrastdata/lakeserve). All engines read the same local Parquet files (600 million lineitem rows, 24.3 GB); no Iceberg metadata or object storage is involved. All 22 results are correct in every engine.

## Warm runs

Versions: iceblood c9bea8d4, Quixote 0.5.1 (main, aed2abd9), Polars 2.2.0, DuckDB 2.0.1, DataFusion 56.0.0, blood_sql 0.1.0 (adf9c346) · [Methodology](methodology.md#local-parquet-laptop)

<!-- chart: bars of Total -->

| Engine | Total | iceblood's speedup | iceblood's speedup, no data cache | Data cache | Peak memory |
|---|---:|---:|---:|---|---:|
| **iceblood c9bea8d4** | **9.7 s** | | | 25% of RAM | 21.3 GiB |
| **iceblood c9bea8d4, no data cache** | **14.3 s** | | | off | 3.8 GiB |
| Quixote 0.5.1 (aed2abd9), hand-written plans | 15.8 s | 1.63x | 1.13x | | 1.9 GiB |
| Quixote 0.5.1 (aed2abd9), SQL | 18.5 s | 1.90x | 1.32x | | 3.3 GiB |
| blood_sql 0.1.0 (adf9c346) | 21.8 s | 2.15x | 1.50x | | 16.1 GiB |
| Polars 2.2.0, hand-written plans | 23.2 s | 2.25x | 1.56x | | 13.3 GiB |
| DuckDB 2.0.1, metadata cache | 25.6 s | 2.60x | 1.81x | | 7.9 GiB |
| DuckDB 2.0.1 | 27.9 s | 2.83x | 1.97x | | 7.0 GiB |
| DataFusion 56.0.0, filter pushdown | 40.9 s | 3.82x | 2.66x | | 24.6 GiB |
| DataFusion 56.0.0 | 50.7 s | 4.15x | 2.89x | | 35.0 GiB |

- **Total** is the sum of the query times. **Speedup** is the geometric mean over the queries of the engine's time divided by iceblood's; below 1x iceblood is slower.
- **With the data cache**, iceblood is faster than every other engine on all 22 queries.
- **Without it**, iceblood is slower than Quixote's hand-written plans on three queries, Q21 (1,636 ms vs. 1,455 ms), Q13 (824 ms vs. 814 ms) and Q16 (144 ms vs. 143 ms), and than blood_sql on two, Q20 (755 ms vs. 737 ms) and Q14 (677 ms vs. 675 ms). It is faster than the other engines on all 22.

## First runs

Each query runs in a new process, or on a new server for Lakeserve, with the files in the OS page cache. The times include registering the tables, not starting the process. iceblood is main at 0ea162d1, a newer build than that of the warm runs.

Versions: iceblood 0ea162d1, Quixote 0.5.1 (main, aed2abd9), Lakeserve 0.2.1, Polars 2.2.0, DuckDB 2.0.1, DataFusion 56.0.0, blood_sql 0.1.0 (adf9c346) · [Methodology](methodology.md#local-parquet-laptop)

<!-- chart: bars of Total -->

| Engine | Total | iceblood's speedup | iceblood's speedup, no data cache |
|---|---:|---:|---:|
| **iceblood 0ea162d1** | **13.86 s** | | |
| **iceblood 0ea162d1, no data cache** | **13.74 s** | | |
| Quixote 0.5.1 (aed2abd9), hand-written plans | 15.52 s | 1.10x (slower on 2) | 1.11x (slower on 2) |
| Quixote 0.5.1 (aed2abd9), SQL | 18.25 s | 1.31x (slower on 1) | 1.32x (slower on 1) |
| Polars 2.2.0, hand-written plans | 22.99 s | 1.54x (slower on 0) | 1.55x (slower on 0) |
| blood_sql 0.1.0 (adf9c346) | 23.76 s | 1.62x (slower on 1) | 1.63x (slower on 1) |
| DuckDB 2.0.1, metadata cache | 27.65 s | 1.95x (slower on 0) | 1.97x (slower on 0) |
| DuckDB 2.0.1 | 29.67 s | 2.09x (slower on 0) | 2.11x (slower on 0) |
| Lakeserve 0.2.1 | 32.53 s | 2.25x (slower on 0) | 2.26x (slower on 0) |
| Lakeserve 0.2.1, no data cache | 32.54 s | 2.24x (slower on 0) | 2.26x (slower on 0) |
| DataFusion 56.0.0, filter pushdown | 39.04 s | 2.61x (slower on 0) | 2.63x (slower on 0) |
| DataFusion 56.0.0 | 48.01 s | 2.82x (slower on 0) | 2.84x (slower on 0) |

- **iceblood is slower than Quixote's hand-written plans** on Q22 (183 ms vs. 167 ms) and Q4 (400 ms vs. 394 ms), than Quixote's SQL on Q4 (400 ms vs. 372 ms), and than blood_sql on Q22, by 2 ms. It is faster than the other engines on all 22 queries.
- **The data cache** doesn't help a first run: the total is 1% lower without it.
- **Lakeserve** is a server, asked over a local connection. Its reuse of results and its condition cache are off; see [Methodology](methodology.md#local-parquet-laptop).

## Method

- **Rounds**: three, with the engine order forward, reversed and rotated. Before every engine the laptop cools down to about 45 °C, because an engine that starts on a cool laptop is otherwise favored.
- **File reload**: before every engine in every round, the Parquet files are dropped from memory and read again in order. Where macOS keeps their pages otherwise changes scan times; see [Methodology](methodology.md#local-parquet-laptop).
- **Runs**: each engine runs all queries in one process per round, blood_sql each query in its own; each query once untimed and then three times timed. Query times are medians of the nine timed runs.
- **Files**: written by DuckDB 2.0.1 with ZSTD, 65,536 rows per row group, and no page index.
- **Data cache**: by default iceblood keeps data read from files in memory, decompressed pages included, up to a quarter of the machine's memory (`--cache-memory`). The other engines read the files again from the OS page cache. The rows without the data cache (`--cache-memory 0`) are the like-for-like comparison. Peak memory is 21.3 GiB with the data cache, and 3.8 GiB without it, twice that of Quixote's hand-written plans.
- **Hand-written plans**: Quixote and Polars run query plans written by hand for TPC-H, which skips SQL parsing and optimization. iceblood, DuckDB, DataFusion, blood_sql and Quixote's SQL row start from SQL text and go through their planners.
- **blood_sql**: its author runs it on Linux ARM64 only; the macOS build leaves out two glibc calls (`mallopt`) that macOS lacks. It runs with `map_files = false`, in a later session with iceblood as control (0.5% lower than in the first). With its defaults it maps the files, which is much slower on macOS: 41.5 s in total.
- **DataFusion** ran in a later session on the same day, with iceblood and DuckDB as controls: their totals were 0.9% lower and 0.5% higher than in the first, which the tables show. The filter pushdown row comes from a repeat, because its rounds had differed by 8.2% (42.1 s); iceblood's total beside it was 1.0% lower than in the first. DataFusion's own benchmarks have no filter pushdown row for TPC-H; it is our addition.
- **First runs**: three rounds with three first runs of each query; the tables show the median of the nine. iceblood ran on 2026-12-27, the other engines on the 26th and 27th, with DuckDB as the control in both sessions: its totals agree within 0.4%. Totals differ by 3.8% between rounds for DataFusion and at most 1.3% for the others. In an earlier run at SF10 on this laptop, iceblood 2bb1fd09 was slower than Quixote on the first run (0.77x to 0.82x with opened scans), see [Quixote on local Parquet](quixote.md).

### Spread between rounds

Total of the per-query medians in each round:

Versions: iceblood c9bea8d4, Quixote 0.5.1 (main, aed2abd9), Polars 2.2.0, DuckDB 2.0.1, DataFusion 56.0.0, blood_sql 0.1.0 (adf9c346) · [Methodology](methodology.md#local-parquet-laptop)

| Engine | Round 1 | Round 2 | Round 3 |
|---|---:|---:|---:|
| iceblood | 9.90 s | 9.64 s | 9.60 s |
| iceblood, no data cache | 14.33 s | 14.37 s | 14.35 s |
| Quixote, hand-written plans | 15.85 s | 15.77 s | 15.96 s |
| Quixote, SQL | 18.61 s | 18.34 s | 18.52 s |
| blood_sql | 21.80 s | 21.69 s | 21.81 s |
| Polars, hand-written plans | 23.21 s | 23.22 s | 23.29 s |
| DuckDB, metadata cache | 25.58 s | 25.57 s | 25.78 s |
| DuckDB | 27.80 s | 27.97 s | 27.89 s |
| DataFusion, filter pushdown | 41.03 s | 40.10 s | 41.22 s |
| DataFusion | 49.99 s | 50.39 s | 51.60 s |

Totals differ by 3.0% between rounds for iceblood, 3.2% for DataFusion, 2.8% for DataFusion with filter pushdown, and at most 1.5% for the other engines. Single queries can differ more: the largest gaps are 37% on Q20 (DataFusion with filter pushdown) and 23% on Q22 (DuckDB).

## Setup

| Engine | Version | Configuration |
|---|---|---|
| iceblood | main, c9bea8d4 | Defaults; `--cache-memory 0` without the data cache |
| Quixote | main, aed2abd9 (reports 0.5.1) | SQL over opened scans; one runtime, no memory limit |
| DuckDB | 2.0.1 | Defaults; the metadata cache row sets `parquet_metadata_cache = true` |
| Polars | 2.2.0 | Hand-written plans |
| DataFusion | 56.0.0 | Defaults; the filter pushdown row sets `pushdown_filters` and `reorder_filters` |
| blood_sql | 0.1.0, adf9c346 | `BLOOD_THREADS=18`, `SET blood_sql.map_files = false`; a process per query |

macOS 27.2.1.

## Per-query latency

### Warm

Medians of nine runs, ms:

Versions: iceblood c9bea8d4, Quixote 0.5.1 (main, aed2abd9), Polars 2.2.0, DuckDB 2.0.1, DataFusion 56.0.0, blood_sql 0.1.0 (adf9c346) · [Methodology](methodology.md#local-parquet-laptop)

<!-- chart: queries -->

| Query | iceblood | iceblood, no data cache | Quixote, hand-written plans | Quixote, SQL | blood_sql | Polars, hand-written plans | DuckDB, metadata cache | DuckDB | DataFusion, filter pushdown | DataFusion |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Q1 | 631 | 723 | 809 | 800 | 1,035 | 2,084 | 1,031 | 1,098 | 1,621 | 1,689 |
| Q2 | 46 | 99 | 139 | 195 | 202 | 142 | 213 | 223 | 362 | 416 |
| Q3 | 422 | 643 | 696 | 696 | 943 | 1,108 | 1,062 | 1,167 | 1,464 | 1,316 |
| Q4 | 289 | 328 | 380 | 356 | 765 | 578 | 596 | 687 | 860 | 645 |
| Q5 | 566 | 826 | 873 | 954 | 1,215 | 1,302 | 1,344 | 1,433 | 1,593 | 2,244 |
| Q6 | 252 | 382 | 444 | 446 | 403 | 553 | 570 | 667 | 877 | 553 |
| Q7 | 421 | 839 | 971 | 1,015 | 947 | 1,303 | 1,325 | 1,391 | 1,849 | 3,570 |
| Q8 | 601 | 1,112 | 1,259 | 1,271 | 1,114 | 1,618 | 1,699 | 1,875 | 2,416 | 1,740 |
| Q9 | 964 | 1,460 | 1,561 | 1,695 | 2,036 | 2,375 | 2,671 | 2,859 | 5,321 | 3,797 |
| Q10 | 474 | 740 | 865 | 1,171 | 1,407 | 1,084 | 1,409 | 1,475 | 1,874 | 1,950 |
| Q11 | 87 | 93 | 123 | 231 | 173 | 131 | 231 | 257 | 316 | 488 |
| Q12 | 386 | 456 | 585 | 601 | 708 | 603 | 663 | 787 | 1,095 | 820 |
| Q13 | 690 | 824 | 814 | 1,119 | 1,142 | 1,295 | 2,066 | 2,136 | 2,277 | 2,020 |
| Q14 | 481 | 677 | 862 | 816 | 675 | 977 | 1,044 | 1,170 | 927 | 1,049 |
| Q15 | 417 | 659 | 767 | 732 | 1,320 | 965 | 991 | 1,029 | 2,042 | 1,997 |
| Q16 | 136 | 144 | 143 | 160 | 204 | 200 | 243 | 245 | 348 | 267 |
| Q17 | 364 | 621 | 800 | 1,202 | 1,136 | 864 | 1,386 | 1,621 | 1,811 | 4,499 |
| Q18 | 402 | 478 | 499 | 855 | 1,379 | 1,697 | 1,821 | 2,050 | 3,128 | 8,322 |
| Q19 | 331 | 672 | 762 | 816 | 810 | 983 | 1,119 | 1,213 | 1,869 | 1,535 |
| Q20 | 524 | 755 | 856 | 906 | 737 | 1,069 | 1,249 | 1,222 | 1,521 | 2,317 |
| Q21 | 1,050 | 1,636 | 1,455 | 2,220 | 3,201 | 2,123 | 2,578 | 2,899 | 6,953 | 9,164 |
| Q22 | 160 | 174 | 180 | 204 | 194 | 183 | 318 | 372 | 380 | 327 |

### First runs

Medians of nine first runs, ms:

Versions: iceblood 0ea162d1, Quixote 0.5.1 (main, aed2abd9), Lakeserve 0.2.1, Polars 2.2.0, DuckDB 2.0.1, DataFusion 56.0.0, blood_sql 0.1.0 (adf9c346) · [Methodology](methodology.md#local-parquet-laptop)

<!-- chart: queries -->

| Query | iceblood | iceblood, no data cache | Quixote, hand-written plans | Quixote, SQL | blood_sql | Polars, hand-written plans | DuckDB, metadata cache | DuckDB | DataFusion, filter pushdown | DataFusion | Lakeserve | Lakeserve, no data cache |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Q1 | 784 | 772 | 828 | 853 | 1,271 | 2,339 | 1,232 | 1,315 | 1,927 | 2,050 | 1,630 | 1,617 |
| Q2 | 128 | 128 | 150 | 217 | 232 | 157 | 245 | 254 | 390 | 435 | 257 | 256 |
| Q3 | 712 | 703 | 726 | 756 | 1,140 | 1,170 | 1,249 | 1,358 | 1,652 | 1,463 | 1,398 | 1,400 |
| Q4 | 400 | 397 | 394 | 372 | 864 | 606 | 714 | 816 | 969 | 736 | 905 | 907 |
| Q5 | 901 | 896 | 904 | 1,010 | 1,345 | 1,280 | 1,483 | 1,593 | 1,714 | 2,340 | 1,624 | 1,623 |
| Q6 | 395 | 392 | 452 | 452 | 493 | 560 | 655 | 743 | 990 | 641 | 893 | 887 |
| Q7 | 945 | 938 | 971 | 1,040 | 1,070 | 1,265 | 1,440 | 1,544 | 1,889 | 3,655 | 2,003 | 1,988 |
| Q8 | 1,162 | 1,149 | 1,227 | 1,252 | 1,276 | 1,573 | 1,848 | 1,969 | 2,392 | 1,781 | 1,984 | 1,997 |
| Q9 | 1,508 | 1,495 | 1,562 | 1,656 | 2,370 | 2,288 | 2,779 | 2,878 | 5,304 | 3,952 | 2,997 | 2,993 |
| Q10 | 768 | 776 | 862 | 1,131 | 1,458 | 1,080 | 1,508 | 1,618 | 1,930 | 1,985 | 1,889 | 1,935 |
| Q11 | 110 | 109 | 115 | 211 | 172 | 127 | 247 | 245 | 307 | 501 | 238 | 230 |
| Q12 | 453 | 458 | 566 | 591 | 763 | 583 | 794 | 862 | 1,150 | 821 | 1,010 | 1,006 |
| Q13 | 707 | 702 | 781 | 1,064 | 1,167 | 1,273 | 2,111 | 2,053 | 2,111 | 1,846 | 1,425 | 1,424 |
| Q14 | 640 | 621 | 792 | 771 | 760 | 935 | 1,140 | 1,204 | 1,050 | 904 | 1,117 | 1,122 |
| Q15 | 644 | 638 | 690 | 727 | 1,382 | 927 | 998 | 1,113 | 2,043 | 1,795 | 2,309 | 2,313 |
| Q16 | 155 | 155 | 156 | 173 | 213 | 203 | 252 | 261 | 305 | 286 | 270 | 265 |
| Q17 | 603 | 601 | 786 | 1,172 | 1,132 | 870 | 1,451 | 1,650 | 1,539 | 4,217 | 1,923 | 1,932 |
| Q18 | 453 | 446 | 469 | 825 | 1,544 | 1,663 | 1,978 | 2,192 | 2,871 | 6,771 | 1,858 | 1,865 |
| Q19 | 644 | 638 | 714 | 771 | 907 | 933 | 1,151 | 1,249 | 1,580 | 1,478 | 1,515 | 1,526 |
| Q20 | 766 | 751 | 818 | 877 | 777 | 1,012 | 1,245 | 1,344 | 1,255 | 1,499 | 1,448 | 1,452 |
| Q21 | 796 | 788 | 1,387 | 2,132 | 3,246 | 1,957 | 2,768 | 3,043 | 5,270 | 8,515 | 3,563 | 3,538 |
| Q22 | 183 | 183 | 167 | 200 | 181 | 185 | 363 | 369 | 401 | 334 | 268 | 268 |
