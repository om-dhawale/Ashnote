import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import cleanup_expired_notes, create_note, init_db, note_exists
from app.main import app
from app.ratelimit import SlidingWindowLimiter


def test_cleanup_expired_notes_removes_dead_rows_and_keeps_active(tmp_path: Path) -> None:
    db_path = tmp_path / "cleanup.db"
    init_db(db_path)
    now = int(time.time())

    expired_id = create_note(db_path, b"old", expires_at=now - 10, max_views=1, now=now - 20)
    exhausted_id = create_note(db_path, b"zero", expires_at=now + 600, max_views=0, now=now)
    active_id = create_note(db_path, b"live", expires_at=now + 600, max_views=2, now=now)

    deleted = cleanup_expired_notes(db_path, now=now)
    assert deleted == 2

    conn = sqlite3.connect(db_path)
    try:
        remaining_ids = [row[0] for row in conn.execute("SELECT id FROM notes").fetchall()]
    finally:
        conn.close()

    assert remaining_ids == [active_id]
    assert not note_exists(db_path, expired_id, now=now)
    assert not note_exists(db_path, exhausted_id, now=now)
    assert note_exists(db_path, active_id, now=now)


def test_sliding_window_limiter_resets_and_isolates_keys() -> None:
    limiter = SlidingWindowLimiter(max_requests=2, window_seconds=10)

    assert limiter.allow("ip-a", now=100.0) == (True, 0)
    assert limiter.allow("ip-a", now=101.0) == (True, 0)
    allowed, retry_after = limiter.allow("ip-a", now=102.0)
    assert allowed is False
    assert retry_after == 8

    # Separate key is unaffected.
    assert limiter.allow("ip-b", now=102.0) == (True, 0)

    # Once first hit ages past window (100.0 + 10 = 110.0), key can proceed again.
    assert limiter.allow("ip-a", now=110.0) == (True, 0)


def test_create_and_read_rate_limits_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASHNOTE_DB_PATH", str(tmp_path / "rl.db"))
    monkeypatch.setenv("ASHNOTE_CREATE_LIMIT", "2")
    monkeypatch.setenv("ASHNOTE_CREATE_WINDOW_SECONDS", "60")
    monkeypatch.setenv("ASHNOTE_READ_LIMIT", "2")
    monkeypatch.setenv("ASHNOTE_READ_WINDOW_SECONDS", "60")
    monkeypatch.setenv("ASHNOTE_TRUST_PROXY", "1")

    with TestClient(app) as client:
        # 2 creates succeed for client-1; 3rd is rate-limited.
        r1 = client.post(
            "/api/notes?ttl_seconds=259200&max_views=1",
            content=b"one",
            headers={"X-Forwarded-For": "203.0.113.10"},
        )
        r2 = client.post(
            "/api/notes?ttl_seconds=600&max_views=1",
            content=b"two",
            headers={"X-Forwarded-For": "203.0.113.10"},
        )
        r3 = client.post(
            "/api/notes?ttl_seconds=600&max_views=1",
            content=b"three",
            headers={"X-Forwarded-For": "203.0.113.10"},
        )
        assert r1.status_code == 201
        assert r2.status_code == 201
        assert r3.status_code == 429
        assert int(r3.headers["Retry-After"]) >= 1

        # Different IP can still create.
        other = client.post(
            "/api/notes?ttl_seconds=600&max_views=1",
            content=b"other-ip",
            headers={"X-Forwarded-For": "203.0.113.11"},
        )
        assert other.status_code == 201
        note_id = other.json()["id"]

        # Read limit applies across GET /{id} and POST /api/notes/{id}/consume.
        assert (
            client.get(
                f"/{note_id}", headers={"X-Forwarded-For": "198.51.100.5"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/notes/{note_id}/consume",
                headers={"X-Forwarded-For": "198.51.100.5"},
            ).status_code
            == 200
        )
        blocked_read = client.post(
            f"/api/notes/{note_id}/consume",
            headers={"X-Forwarded-For": "198.51.100.5"},
        )
        assert blocked_read.status_code == 429
        assert int(blocked_read.headers["Retry-After"]) >= 1
