"""SQLite connections shared by the local commands and browser."""

import re
import sqlite3
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import msgspec

SCHEMA_SHA256 = "8e6aa9c01ee6f6fba1d715696cadff6463979e3fd3e46f5fef1c479b9c5c7804"


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _set_factory(obj: sqlite3.Connection | sqlite3.Cursor, factory: type[sqlite3.Row] | None) -> None:
    obj.row_factory = factory


def tuple_cursor(conn: sqlite3.Connection) -> sqlite3.Cursor:
    cur = conn.cursor()
    _set_factory(cur, None)
    return cur


def meta(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else ""


def put(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, value))


def put_json(conn: sqlite3.Connection, key: str, value: object) -> None:
    put(conn, key, msgspec.json.encode(value).decode())


def source_digest(conn: sqlite3.Connection, repo: str, path: str) -> str | None:
    row = conn.execute(
        "SELECT blake3_hash FROM indexed_files WHERE repo_id=? AND rel_path=?", (repo, path)
    ).fetchone()
    return str(row[0]) if row and re.fullmatch("[0-9a-f]{64}", row[0]) else None


def fingerprint(*parts: object) -> str:
    return sha256(msgspec.json.encode(parts)).hexdigest()


@contextmanager
def read(conn: sqlite3.Connection) -> Iterator[None]:
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def check_search(path: Path) -> None:
    with closing(connect(path)) as conn, write(conn):
        conn.execute("SELECT 1 FROM findings_fts LIMIT 1")


@contextmanager
def snapshot(
    path: Path, *, seconds: float = 0.25, clock: Callable[[], float] = time.monotonic
) -> Iterator[sqlite3.Connection]:
    """Read existing data only. SQLite may manage auxiliary files for a live WAL."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            info = path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            if suffix:
                continue
            raise
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError
    uri = path.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as conn:
        _set_factory(conn, sqlite3.Row)
        deadline = clock() + seconds
        conn.set_progress_handler(lambda: int(clock() > deadline), 1000)
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        yield conn


@lru_cache(maxsize=1)
def _schema() -> tuple[str, tuple[str, ...]]:
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    if sha256(schema.encode()).hexdigest() != SCHEMA_SHA256:
        raise sqlite3.DatabaseError("Unexpected schema. Check the Dokimos installation.")
    return schema, tuple(re.findall(r"CREATE (?:VIRTUAL )?TABLE (\w+)[^;]+", schema))


def validate_map(conn: sqlite3.Connection) -> None:
    schema, expected = _schema()
    actual = dict(conn.execute("SELECT name,sql FROM sqlite_schema WHERE type='table'"))
    if conn.execute("PRAGMA user_version").fetchone()[0] != 1 or any(
        not actual.get(name) or actual[name] + ";" not in schema for name in expected
    ):
        raise ValueError("Incompatible map")


def inventory(path: Path) -> tuple[int, int, int, int, int, int]:
    with snapshot(path) as conn:
        tables = {r[1] for r in conn.execute("PRAGMA main.table_list") if r[2] == "table" and r[5]}
        required = {"indexed_files", "page_nodes", "locator_cache"}
        if conn.execute("PRAGMA user_version").fetchone()[0] != 1 or not required <= tables:
            raise ValueError
        counts: tuple[int, int, int, int, int, int] | None = conn.execute(
            """SELECT (SELECT count(*) FROM indexed_files), (SELECT count(DISTINCT page_id) FROM page_nodes),
                      count(*), coalesce(sum(hit_count),0), coalesce(sum(heal_count),0),
                      coalesce(sum(a11y_regressed),0) FROM locator_cache
               HAVING count(*) FILTER (WHERE hit_count >= 0 AND heal_count >= 0
                                       AND a11y_regressed IN (0,1)) = count(*)"""
        ).fetchone()
        if counts is None or any(type(count) is not int or count < 0 for count in counts):
            raise ValueError
        return counts[0], counts[1], counts[2], counts[3], counts[4], counts[5]


def busy(exc: sqlite3.Error) -> bool:
    code = getattr(exc, "sqlite_errorcode", 0) or 0
    return isinstance(exc, sqlite3.OperationalError) and code & 255 in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    )


@contextmanager
def write(conn: sqlite3.Connection, *, busy_ms: int | None = None) -> Iterator[None]:
    previous = conn.execute("PRAGMA busy_timeout").fetchone()[0] if busy_ms is not None else None
    if busy_ms is not None:
        conn.execute(f"PRAGMA busy_timeout = {int(busy_ms)}")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        if previous is not None:
            conn.execute(f"PRAGMA busy_timeout = {int(previous)}")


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
    _set_factory(conn, sqlite3.Row)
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
                    conn.executescript(_schema()[0])
        elif version != 1:
            raise sqlite3.DatabaseError("Unsupported database version")
        return conn
    except BaseException:
        conn.close()
        raise
