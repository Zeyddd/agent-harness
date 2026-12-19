---
name: sqlite
description: "Configures and reviews SQLite in services and tools: WAL, busy_timeout, foreign_keys, STRICT tables, Python sqlite3 transactions, safe ALTER TABLE migrations, live backups (VACUUM INTO, backup API) and deciding when SQLite is the wrong database."
disable-model-invocation: true
---

# Using SQLite well

## When to use

Opening SQLite from a service, CLI, test suite or desktop/edge tool; changing its schema; backing up a live file; or diagnosing `database is locked`, a growing `-wal` file or lost writes. For PostgreSQL work use the Postgres guidance instead.

## Decide first: is SQLite the right engine?

From sqlite.org "Appropriate Uses": choose a client/server database when
- the data is separated from the application by a network (many machines writing the same file directly);
- many writers must write at the same instant and cannot queue;
- data heads toward terabytes or past one file's limits.

SQLite fits device-local or single-host storage with low writer concurrency, per-user/per-tenant files, caches and tools; sqlite.org calls fewer than 100K hits/day a conservative bound for websites. Keep the file on local disk: WAL does not work over a network filesystem, and network-filesystem locking is often buggy.

## Connection setup (every connection)

```python
import sqlite3

def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=5.0, autocommit=True)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA synchronous=FULL")
    return con
```

- `journal_mode=WAL`: readers and the writer don't block each other; still one writer at a time. It persists in the file. Check the returned value is `wal`.
- `foreign_keys` is off by default, per connection, and is a no-op inside a transaction; set it before `BEGIN`.
- `busy_timeout` makes a connection wait for a lock instead of failing at once; Python's `timeout=` (default 5.0 s) documents the same wait. `autocommit=` needs Python 3.12+.
- `synchronous`: in WAL, `NORMAL` stays consistent but a commit can roll back after power loss or OS crash (application crashes are safe); `FULL` is durable. Pick `FULL` for records you cannot recreate. Never `OFF` or `journal_mode=OFF|MEMORY` for real data.
- Run `PRAGMA optimize` before closing short-lived connections; long-lived ones run `PRAGMA optimize=0x10002` at open and `PRAGMA optimize` periodically and after creating indexes.
- Open connections after `fork()`, never before; don't share one connection across threads unless you serialize writes (`check_same_thread=False` only removes the guard).

## Transactions in Python

- Python 3.12+ has `autocommit`. Default is still `LEGACY_TRANSACTION_CONTROL` (implicit `BEGIN` only before INSERT/UPDATE/DELETE/REPLACE). `autocommit=False` gives PEP 249 behavior and always opens `BEGIN DEFERRED`.
- Write transactions should start with `BEGIN IMMEDIATE`. A deferred transaction that reads first and then writes fails with `SQLITE_BUSY` when another connection wrote meanwhile, and SQLite skips the busy handler in that case to avoid deadlock, so `busy_timeout` does not help.
- With `autocommit=True` (above) issue it explicitly; `commit()`/`rollback()` do nothing in this mode:

```python
def write_tx(con, fn):
    con.execute("BEGIN IMMEDIATE")
    try:
        fn(con)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
```
- Keep write transactions short; do network calls outside them. With legacy control, `isolation_level="IMMEDIATE"` gives implicit `BEGIN IMMEDIATE`.
- With `autocommit=False` or legacy control, `with con:` commits or rolls back an open transaction; with `autocommit=True` (as above) it does nothing, so use `write_tx`. It never closes the connection.
- `executescript()` commits any pending legacy transaction first; put `BEGIN`/`COMMIT` inside the script.
- Python 3.12 deprecates the default date/timestamp adapters and converters; store ISO-8601 text or integers and convert explicitly.
- Always bind values with `?` or `:name` placeholders.

## Schema

- New tables: `CREATE TABLE ... ( ... ) STRICT` (3.37.0+) rejects values that cannot be losslessly coerced to `INT|INTEGER|REAL|TEXT|BLOB|ANY`. Older SQLite cannot open a database containing STRICT tables; check the oldest reader. `INTEGER PRIMARY KEY` aliases rowid; `INT PRIMARY KEY` does not.
- Track schema version with `PRAGMA user_version` and apply numbered migrations in one transaction each.

## Safe migrations

Native `ALTER TABLE` supports RENAME TABLE, RENAME COLUMN, ADD COLUMN and DROP COLUMN, plus setting/dropping NOT NULL with ALTER COLUMN from 3.53.0. Restrictions:
- ADD COLUMN: no PRIMARY KEY/UNIQUE, no `CURRENT_TIMESTAMP` or parenthesized default, NOT NULL needs a non-NULL default, a REFERENCES column needs default NULL when foreign keys are on, no STORED generated column.
- DROP COLUMN fails if the column is a key, UNIQUE, indexed, in a partial-index WHERE, CHECK, foreign key, generated column, trigger or view; it rewrites the table.

For anything else (change type, add constraint, reorder) use the generalized 12-step procedure, in this order:
1. `PRAGMA foreign_keys=OFF` (outside any transaction).
2. `BEGIN`.
3. Save `SELECT type, sql FROM sqlite_schema WHERE tbl_name='X'`.
4. `CREATE TABLE new_X (...)` in the new shape.
5. `INSERT INTO new_X (...) SELECT ... FROM X`.
6. `DROP TABLE X`.
7. `ALTER TABLE new_X RENAME TO X`.
8. Recreate indexes and triggers from step 3.
9. Drop and recreate affected views.
10. `PRAGMA foreign_key_check` returns no rows.
11. `COMMIT`.
12. `PRAGMA foreign_keys=ON`.

Do not rename the old table first and then create the new one; since 3.25/3.26 that rewrites references in triggers, views and foreign keys to the temporary name. Run `PRAGMA optimize` afterwards. Rehearse on a copy made with `VACUUM INTO`.

## Backups of a live database

- Do not `cp` the database file during writes; a mid-transaction copy can be corrupt, and copying the `-wal` alongside does not give the two files a common snapshot. Raw copies (main file plus `-wal` together) are safe only when no transaction is in progress.
- `VACUUM INTO '/backups/app-20261125.db'` gives a consistent, compacted snapshot; the target must not exist or must be empty. Unlike plain `VACUUM` it is not a write operation, so WAL writers continue.
- `src.backup(dst, pages=N, sleep=0.25)` (online backup API) copies a live database, but a write through any other connection restarts it, so a constantly written database may never finish; schedule it in a quiet period or use `VACUUM INTO`. `sqlite3_rsync` (3.47.0+, local or over SSH; both files in WAL mode before 3.50.0) instead keeps the snapshot from when it started while others write; later writes are not copied.
- Verify each backup: open it and run `PRAGMA integrity_check` (expect `ok`) and `PRAGMA foreign_key_check`.
- Before shipping a database on read-only media, switch to `journal_mode=DELETE`.

## WAL file growth

The WAL checkpoints automatically at about 1000 pages (~4 MB) when no reader blocks it. It grows without bound if autocheckpoint is disabled, readers always overlap (checkpoint starvation), or one transaction is huge. Fixes: leave reader gaps, close idle read transactions, run `PRAGMA wal_checkpoint(TRUNCATE)` in a quiet moment, set `PRAGMA journal_size_limit`. Delete a `-wal` file only by opening and closing the database with SQLite.

With several connections writing or checkpointing one WAL file from separate threads or processes, check `sqlite3.sqlite_version`: 3.7.0 through 3.51.2 have the rare WAL-reset corruption bug, fixed in 3.51.3 and backported to 3.44.6 and 3.50.7.

## Testing

- Use a temp-directory file for tests that exercise WAL, locking or multiple connections; each `:memory:` connection is a separate private database, so it cannot reproduce them.
- Test migrations against a copy of real data and assert `integrity_check` and `foreign_key_check` afterwards.
- Add a two-connection test where both write: with `BEGIN IMMEDIATE`, the second writer waits and succeeds when the first commits within `busy_timeout`, and gets `database is locked` (`SQLITE_BUSY`) when the first holds the lock longer. Test both outcomes and handle the error.

## Pitfalls

- Opening one database through different paths (hard links) gives each name its own journal/WAL; use one canonical path.
- Non-SQLite code in the same process that opens and closes the database file (copying, header sniffing) cancels SQLite's POSIX locks for all connections.
- Mixing a WAL database with a tool that copies only the main file. For a live database use `VACUUM INTO` or the backup API; copy the main file and `-wal` together only from a quiesced database.

## Verify

```sql
PRAGMA journal_mode;      -- wal
PRAGMA foreign_keys;      -- 1 (on this connection)
PRAGMA busy_timeout;      -- > 0
PRAGMA integrity_check;   -- ok
```
Check `sqlite3.sqlite_version` against the features used (STRICT 3.37.0, ALTER COLUMN 3.53.0).

## Sources

- https://www.sqlite.org/whentouse.html
- https://www.sqlite.org/wal.html
- https://www.sqlite.org/pragma.html
- https://www.sqlite.org/lang_transaction.html
- https://www.sqlite.org/c3ref/busy_handler.html
- https://www.sqlite.org/c3ref/busy_timeout.html
- https://www.sqlite.org/stricttables.html
- https://www.sqlite.org/lang_altertable.html
- https://www.sqlite.org/lang_vacuum.html
- https://www.sqlite.org/backup.html
- https://www.sqlite.org/rsync.html
- https://www.sqlite.org/howtocorrupt.html
- https://www.sqlite.org/inmemorydb.html
- https://docs.python.org/3/library/sqlite3.html
