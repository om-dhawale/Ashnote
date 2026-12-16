from collections.abc import Callable
import os
import secrets
import sqlite3
import string
import time
from pathlib import Path

import psycopg
from psycopg import errors as pg_errors

DbTarget = Path | str

DEFAULT_DB_PATH = Path("ashnote.db")
ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
RESERVED_NOTE_IDS = frozenset(
    {"health", "static", "api", "docs", "redoc", "openapi.json", "favicon.ico", "robots.txt"}
)


def _generate_note_id() -> str:
    """Return a random 8-character alphanumeric note ID avoiding reserved route names."""
    while True:
        candidate = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
        if candidate.lower() not in RESERVED_NOTE_IDS:
            return candidate


def get_db_path() -> Path:
    """Return the configured SQLite database path."""
    return Path(os.environ.get("ASHNOTE_DB_PATH", str(DEFAULT_DB_PATH)))


def get_database_url() -> str | None:
    """Return the configured Postgres connection URL, normalizing postgres:// schemes."""
    raw = os.environ.get("DATABASE_URL", "").strip()
    if not raw:
        return None
    if raw.startswith("postgres://"):
        return "postgresql://" + raw[len("postgres://") :]
    return raw


def get_db_target() -> DbTarget:
    """Return Postgres DATABASE_URL when configured, otherwise the SQLite path."""
    return get_database_url() or get_db_path()


def _is_postgres(db_target: DbTarget) -> bool:
    return isinstance(db_target, str)


def _connect_sqlite(db_path: Path) -> sqlite3.Connection:
    """Open a short-lived SQLite connection configured for explicit transactions."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _connect_postgres(database_url: str) -> psycopg.Connection:
    """Open a short-lived Postgres connection (compatible with serverless auto-suspend)."""
    return psycopg.connect(database_url, connect_timeout=10)


def _create_with_retries(
    insert_fn: Callable[[str], None],
    unique_error: type[Exception],
) -> str:
    for _ in range(5):
        note_id = _generate_note_id()
        try:
            insert_fn(note_id)
            return note_id
        except unique_error:
            continue
    raise RuntimeError("Failed to allocate unique note ID")


def _consume_core(
    fetch_row: Callable[[str], tuple[bytes, int, int] | None],
    delete_row: Callable[[str], object],
    update_views: Callable[[str, int], object],
    note_id: str,
    current_time: int,
) -> tuple[bytes, int] | None:
    row = fetch_row(note_id)
    if row is None:
        return None

    ciphertext, expires_at, views_left = row
    if expires_at <= current_time or views_left <= 0:
        delete_row(note_id)
        return None

    views_remaining = views_left - 1
    if views_remaining == 0:
        delete_row(note_id)
    else:
        update_views(note_id, views_remaining)
    return bytes(ciphertext), views_remaining


def init_db(db_target: DbTarget) -> None:
    """Initialize database pragmas/schema for Postgres or SQLite."""
    if _is_postgres(db_target):
        assert isinstance(db_target, str)
        with _connect_postgres(db_target) as conn:
            with conn.transaction():
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS notes (
                        id TEXT PRIMARY KEY,
                        ciphertext BYTEA NOT NULL,
                        expires_at BIGINT NOT NULL,
                        views_left INTEGER NOT NULL,
                        created_at BIGINT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_notes_expires_at ON notes (expires_at)"
                )
        return

    assert isinstance(db_target, Path)
    conn = _connect_sqlite(db_target)
    try:
        conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY,
                ciphertext BLOB NOT NULL,
                expires_at INTEGER NOT NULL,
                views_left INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_notes_expires_at ON notes (expires_at)"
        )
    finally:
        conn.close()


def create_note(
    db_target: DbTarget,
    ciphertext: bytes,
    expires_at: int,
    max_views: int,
    now: int | None = None,
) -> str:
    """Store an encrypted note blob and return its random 8-char alphanumeric ID."""
    created_at = int(time.time()) if now is None else now
    if _is_postgres(db_target):
        assert isinstance(db_target, str)
        with _connect_postgres(db_target) as conn:
            def _insert_pg(note_id: str) -> None:
                with conn.transaction():
                    conn.execute(
                        """
                        INSERT INTO notes (id, ciphertext, expires_at, views_left, created_at)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (note_id, bytes(ciphertext), expires_at, max_views, created_at),
                    )

            return _create_with_retries(_insert_pg, pg_errors.UniqueViolation)

    assert isinstance(db_target, Path)
    conn = _connect_sqlite(db_target)
    try:
        def _insert_sqlite(note_id: str) -> None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO notes (id, ciphertext, expires_at, views_left, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (note_id, sqlite3.Binary(ciphertext), expires_at, max_views, created_at),
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        return _create_with_retries(_insert_sqlite, sqlite3.IntegrityError)
    finally:
        conn.close()


def note_exists(db_target: DbTarget, note_id: str, now: int | None = None) -> bool:
    """Check whether a note exists and is still active without consuming a view."""
    current_time = int(time.time()) if now is None else now
    if _is_postgres(db_target):
        assert isinstance(db_target, str)
        with _connect_postgres(db_target) as conn:
            row = conn.execute(
                """
                SELECT 1 FROM notes
                WHERE id = %s AND expires_at > %s AND views_left > 0
                """,
                (note_id, current_time),
            ).fetchone()
            return row is not None

    assert isinstance(db_target, Path)
    conn = _connect_sqlite(db_target)
    try:
        row = conn.execute(
            """
            SELECT 1 FROM notes
            WHERE id = ? AND expires_at > ? AND views_left > 0
            """,
            (note_id, current_time),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def consume_note(
    db_target: DbTarget,
    note_id: str,
    now: int | None = None,
) -> tuple[bytes, int] | None:
    """Atomically validate, decrement or delete a note, and return (ciphertext, views_remaining)."""
    current_time = int(time.time()) if now is None else now
    if _is_postgres(db_target):
        assert isinstance(db_target, str)
        with _connect_postgres(db_target) as conn:
            with conn.transaction():
                return _consume_core(
                    fetch_row=lambda nid: conn.execute(
                        "SELECT ciphertext, expires_at, views_left FROM notes WHERE id = %s FOR UPDATE",
                        (nid,),
                    ).fetchone(),
                    delete_row=lambda nid: conn.execute(
                        "DELETE FROM notes WHERE id = %s",
                        (nid,),
                    ),
                    update_views=lambda nid, views: conn.execute(
                        "UPDATE notes SET views_left = %s WHERE id = %s",
                        (views, nid),
                    ),
                    note_id=note_id,
                    current_time=current_time,
                )

    assert isinstance(db_target, Path)
    conn = _connect_sqlite(db_target)
    try:
        conn.execute("BEGIN IMMEDIATE")
        result = _consume_core(
            fetch_row=lambda nid: conn.execute(
                "SELECT ciphertext, expires_at, views_left FROM notes WHERE id = ?",
                (nid,),
            ).fetchone(),
            delete_row=lambda nid: conn.execute(
                "DELETE FROM notes WHERE id = ?",
                (nid,),
            ),
            update_views=lambda nid, views: conn.execute(
                "UPDATE notes SET views_left = ? WHERE id = ?",
                (views, nid),
            ),
            note_id=note_id,
            current_time=current_time,
        )
        conn.execute("COMMIT")
        return result
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def cleanup_expired_notes(db_target: DbTarget, now: int | None = None) -> int:
    """Delete expired or exhausted notes and reclaim freed pages on SQLite."""
    current_time = int(time.time()) if now is None else now
    if _is_postgres(db_target):
        assert isinstance(db_target, str)
        with _connect_postgres(db_target) as conn:
            with conn.transaction():
                cur = conn.execute(
                    "DELETE FROM notes WHERE expires_at <= %s OR views_left <= 0",
                    (current_time,),
                )
                return cur.rowcount

    assert isinstance(db_target, Path)
    conn = _connect_sqlite(db_target)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "DELETE FROM notes WHERE expires_at <= ? OR views_left <= 0",
            (current_time,),
        )
        deleted = cursor.rowcount
        conn.execute("COMMIT")
        if deleted > 0:
            conn.execute("PRAGMA incremental_vacuum")
        return deleted
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
