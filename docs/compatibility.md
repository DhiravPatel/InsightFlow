# Connector compatibility matrix

Measured by `scripts/compat_matrix.py` on 2026-12-01 (Darwin arm64, Python 3.13.11). Each server is a throwaway instance on loopback; each pack's seeded fixture is loaded, discovered with a **read-only** credential, and every golden metric test of the pack is run through the compiler and connector for that dialect. Expected values come from the pure-Python reference (packs), not from another database.

| Source | Server version | Driver | Packs | Golden metric tests | Failed |
|---|---|---|---|---|---|
| SQLite (core) | bundled | sqlite3 3.53.4 | 12 | 849/849 | 0 |
| DuckDB (core) | 2.0.1 | duckdb 2.0.1 | 12 | 849/849 | 0 |
| Files: CSV folder | 2.0.1 | duckdb 2.0.1 | 12 | 849/849 | 0 |
| Files: Parquet folder | 2.0.1 | duckdb 2.0.1 | 12 | 849/849 | 0 |
| PostgreSQL (postgresql@14) | PostgreSQL 14.21 (Homebrew) | pg8000 1.31.6 | 12 | 849/849 | 0 |
| PostgreSQL (postgresql@18) | PostgreSQL 18.3 (Homebrew) | pg8000 1.31.6 | 12 | 849/849 | 0 |
| MySQL | 9.5.0 | pymysql 1.2.4 | 12 | 849/849 | 0 |

Per pack:

| Source | crm | ecm | fin | hrp | inv | log | mfg | mkt | rst | rtl | sas | sup |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| SQLite (core) | 63/63 | 96/96 | 60/60 | 57/57 | 66/66 | 60/60 | 72/72 | 45/45 | 111/111 | 84/84 | 87/87 | 48/48 |
| DuckDB (core) | 63/63 | 96/96 | 60/60 | 57/57 | 66/66 | 60/60 | 72/72 | 45/45 | 111/111 | 84/84 | 87/87 | 48/48 |
| Files: CSV folder | 63/63 | 96/96 | 60/60 | 57/57 | 66/66 | 60/60 | 72/72 | 45/45 | 111/111 | 84/84 | 87/87 | 48/48 |
| Files: Parquet folder | 63/63 | 96/96 | 60/60 | 57/57 | 66/66 | 60/60 | 72/72 | 45/45 | 111/111 | 84/84 | 87/87 | 48/48 |
| PostgreSQL (postgresql@14) | 63/63 | 96/96 | 60/60 | 57/57 | 66/66 | 60/60 | 72/72 | 45/45 | 111/111 | 84/84 | 87/87 | 48/48 |
| PostgreSQL (postgresql@18) | 63/63 | 96/96 | 60/60 | 57/57 | 66/66 | 60/60 | 72/72 | 45/45 | 111/111 | 84/84 | 87/87 | 48/48 |
| MySQL | 63/63 | 96/96 | 60/60 | 57/57 | 66/66 | 60/60 | 72/72 | 45/45 | 111/111 | 84/84 | 87/87 | 48/48 |

Not covered: MariaDB, Amazon Aurora, PostgreSQL < 14 and MySQL < 8.0 (not installed here; MySQL 8.0.17+ is required for `CAST(... AS DOUBLE)`), SQL Server, Snowflake, BigQuery (later connectors through the connector SDK).
