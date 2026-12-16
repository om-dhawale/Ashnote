from contextlib import contextmanager
from pathlib import Path

import pytest
from psycopg import errors as pg_errors

from app import db


class _FakeResult:
    def __init__(self, row=None, rowcount: int = 0) -> None:
        self._row = row
        self.rowcount = rowcount

    def fetchone(self):
        return self._row


class _FakePgConn:
    def __init__(self) -> None:
        self.rows: dict[str, tuple[bytes, int, int, int]] = {}
        self.statements: list[str] = []
        self.fail_first_insert = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    @contextmanager
    def transaction(self):
        yield

    def execute(self, sql: str, params=()):
        normalized = " ".join(sql.split())
        self.statements.append(normalized)

        if normalized.startswith("CREATE TABLE") or normalized.startswith("CREATE INDEX"):
            return _FakeResult()

        if normalized.startswith("INSERT INTO notes"):
            if self.fail_first_insert:
                self.fail_first_insert = False
                raise pg_errors.UniqueViolation("duplicate id")
            note_id, ciphertext, expires_at, views_left, created_at = params
            self.rows[note_id] = (bytes(ciphertext), expires_at, views_left, created_at)
            return _FakeResult(rowcount=1)

        if normalized.startswith("SELECT 1 FROM notes"):
            note_id, now = params
            row = self.rows.get(note_id)
            if row and row[1] > now and row[2] > 0:
                return _FakeResult(row=(1,))
            return _FakeResult(row=None)

        if normalized.startswith("SELECT ciphertext, expires_at, views_left FROM notes"):
            (note_id,) = params
            row = self.rows.get(note_id)
            if row is None:
                return _FakeResult(row=None)
            return _FakeResult(row=(row[0], row[1], row[2]))

        if normalized.startswith("UPDATE notes SET views_left"):
            views, note_id = params
            ciphertext, expires_at, _, created_at = self.rows[note_id]
            self.rows[note_id] = (ciphertext, expires_at, views, created_at)
            return _FakeResult(rowcount=1)

        if normalized.startswith("DELETE FROM notes WHERE id ="):
            (note_id,) = params
            existed = self.rows.pop(note_id, None) is not None
            return _FakeResult(rowcount=1 if existed else 0)

        if normalized.startswith("DELETE FROM notes WHERE expires_at <="):
            (now,) = params
            dead = [k for k, v in self.rows.items() if v[1] <= now or v[2] <= 0]
            for k in dead:
                del self.rows[k]
            return _FakeResult(rowcount=len(dead))

        raise AssertionError(f"Unexpected SQL: {normalized}")


def test_get_database_url_normalizes_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert db.get_database_url() is None
    assert isinstance(db.get_db_target(), Path)

    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@ep-demo.neon.tech/neondb")
    assert db.get_database_url() == "postgresql://user:pass@ep-demo.neon.tech/neondb"
    assert db.get_db_target() == "postgresql://user:pass@ep-demo.neon.tech/neondb"


def test_postgres_crud_atomic_consume_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_conn = _FakePgConn()
    fake_conn.fail_first_insert = True
    monkeypatch.setattr(db, "_connect_postgres", lambda _url: fake_conn)

    target = "postgresql://user:pass@ep-demo.neon.tech/neondb?sslmode=require"
    db.init_db(target)
    assert any("ciphertext BYTEA NOT NULL" in s for s in fake_conn.statements)

    note_id = db.create_note(target, b"pg-secret", expires_at=2000, max_views=2, now=1000)
    assert len(note_id) == 8
    assert db.note_exists(target, note_id, now=1500) is True

    first = db.consume_note(target, note_id, now=1500)
    assert first == (b"pg-secret", 1)
    assert any("FOR UPDATE" in s for s in fake_conn.statements)

    second = db.consume_note(target, note_id, now=1500)
    assert second == (b"pg-secret", 0)
    assert db.consume_note(target, note_id, now=1500) is None
    assert db.note_exists(target, note_id, now=1500) is False

    # Cleanup removes expired rows while leaving active ones intact.
    expired_id = db.create_note(target, b"old", expires_at=1000, max_views=1, now=900)
    active_id = db.create_note(target, b"live", expires_at=3000, max_views=1, now=1500)
    assert db.cleanup_expired_notes(target, now=1500) == 1
    assert expired_id not in fake_conn.rows
    assert active_id in fake_conn.rows
