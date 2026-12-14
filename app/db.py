import os
import secrets
import sqlite3
import string
import time
from pathlib import Path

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


def _connect(db_path: Path) -> sqlite3.Connection:
    """Open a short-lived SQLite connection configured for explicit transactions."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(db_path: Path) -> None:
    """Initialize SQLite pragmas and create the notes table if needed."""
    conn = _connect(db_path)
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
    db_path: Path,
    ciphertext: bytes,
    expires_at: int,
    max_views: int,
    now: int | None = None,
) -> str:
    """Store an encrypted note blob and return its random 8-char alphanumeric ID."""
    created_at = int(time.time()) if now is None else now
    conn = _connect(db_path)
    try:
        for _ in range(5):
            note_id = _generate_note_id()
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
                return note_id
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK")
        raise RuntimeError("Failed to allocate unique note ID")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def note_exists(db_path: Path, note_id: str, now: int | None = None) -> bool:
    """Check whether a note exists and is still active without consuming a view."""
    current_time = int(time.time()) if now is None else now
    conn = _connect(db_path)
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
    db_path: Path,
    note_id: str,
    now: int | None = None,
) -> tuple[bytes, int] | None:
    """Atomically validate, decrement or delete a note, and return (ciphertext, views_remaining)."""
    current_time = int(time.time()) if now is None else now
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT ciphertext, expires_at, views_left FROM notes WHERE id = ?",
            (note_id,),
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None

        ciphertext, expires_at, views_left = row
        if expires_at <= current_time or views_left <= 0:
            conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            conn.execute("COMMIT")
            return None

        views_remaining = views_left - 1
        if views_remaining == 0:
            conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        else:
            conn.execute(
                "UPDATE notes SET views_left = ? WHERE id = ?",
                (views_remaining, note_id),
            )
        conn.execute("COMMIT")
        return bytes(ciphertext), views_remaining
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def cleanup_expired_notes(db_path: Path, now: int | None = None) -> int:
    """Delete expired or exhausted notes and reclaim freed pages."""
    current_time = int(time.time()) if now is None else now
    conn = _connect(db_path)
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
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
