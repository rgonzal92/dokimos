"""SQLite connections shared by the local commands and browser."""

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def now_ms() -> int:
    return time.time_ns() // 1_000_000


@contextmanager
def write(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _enable_wal(conn: sqlite3.Connection) -> None:
    # Concurrent first opens can return SQLITE_BUSY without waiting for busy_timeout.
    deadline = time.monotonic() + 5
    while True:
        try:
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            break
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
    if mode != "wal":
        raise sqlite3.OperationalError("SQLite WAL mode unavailable")


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, autocommit=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = NORMAL")
        _enable_wal(conn)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            with write(conn):
                # Another process may have initialized the database while we waited.
                if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
                    conn.executescript(Path(__file__).with_name("schema.sql").read_text())
        elif version != 1:
            raise sqlite3.DatabaseError("Unsupported database version")
        return conn
    except BaseException:
        conn.close()
        raise
