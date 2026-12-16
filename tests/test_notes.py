import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import consume_note, create_note, init_db
from app.main import MAX_FILE_BYTES, MAX_PAYLOAD_BYTES, app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test.db"
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASHNOTE_DB_PATH", str(db_path))
    with TestClient(app) as test_client:
        yield test_client, db_path


def test_pages_and_static_served(client) -> None:
    test_client, _ = client
    res = test_client.get("/")
    assert res.status_code == 200
    assert "Ashnote" in res.text

    css = test_client.get("/static/styles.css")
    assert css.status_code == 200
    assert "--matcha-600" in css.text


def test_read_once_note_lifecycle(client) -> None:
    test_client, _ = client
    payload = b"\x01\x02\x03encrypted-blob-bytes\xff"

    created = test_client.post(
        "/api/notes?ttl_seconds=3600&max_views=1",
        content=payload,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert created.status_code == 201
    note_id = created.json()["id"]
    assert len(note_id) == 8
    assert note_id.isalnum()

    # Visiting the reveal page (e.g. preview bots) must not burn the view.
    assert test_client.get(f"/{note_id}").status_code == 200
    assert test_client.get(f"/n/{note_id}").status_code == 200

    consumed = test_client.post(f"/api/notes/{note_id}/consume")
    assert consumed.status_code == 200
    assert consumed.content == payload
    assert consumed.headers["X-Views-Remaining"] == "0"
    assert consumed.headers["Cache-Control"] == "no-store"

    # Second consume and subsequent page visit must both return 404.
    assert test_client.post(f"/api/notes/{note_id}/consume").status_code == 404
    assert test_client.get(f"/{note_id}").status_code == 404


def test_reserved_routes_not_shadowed_by_note_route(client) -> None:
    test_client, _ = client
    health = test_client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    fav = test_client.get("/favicon.ico")
    assert fav.status_code == 404


def test_multi_view_countdown(client) -> None:
    test_client, _ = client
    payload = b"multi-view-ciphertext"

    created = test_client.post("/api/notes?ttl_seconds=600&max_views=3", content=payload)
    assert created.status_code == 201
    note_id = created.json()["id"]

    for expected_remaining in ("2", "1", "0"):
        res = test_client.post(f"/api/notes/{note_id}/consume")
        assert res.status_code == 200
        assert res.content == payload
        assert res.headers["X-Views-Remaining"] == expected_remaining

    assert test_client.post(f"/api/notes/{note_id}/consume").status_code == 404


def test_uniform_404_for_missing_expired_and_used_up(client) -> None:
    test_client, db_path = client

    missing_page = test_client.get("/doesnotexist")
    missing_api = test_client.post("/api/notes/doesnotexist/consume")
    assert missing_page.status_code == 404
    assert missing_api.status_code == 404

    expired_id = create_note(
        db_path,
        b"expired-bytes",
        expires_at=int(time.time()) - 5,
        max_views=1,
    )
    expired_page = test_client.get(f"/{expired_id}")
    expired_api = test_client.post(f"/api/notes/{expired_id}/consume")
    assert expired_page.status_code == 404
    assert expired_page.text == missing_page.text
    assert expired_api.status_code == 404
    assert expired_api.json() == missing_api.json()

    created = test_client.post("/api/notes?ttl_seconds=600&max_views=1", content=b"once")
    used_id = created.json()["id"]
    assert test_client.post(f"/api/notes/{used_id}/consume").status_code == 200

    used_page = test_client.get(f"/{used_id}")
    used_api = test_client.post(f"/api/notes/{used_id}/consume")
    assert used_page.status_code == 404
    assert used_page.text == missing_page.text
    assert used_api.status_code == 404
    assert used_api.json() == missing_api.json()


def test_validation_limits(client) -> None:
    test_client, _ = client

    assert test_client.post("/api/notes", content=b"").status_code == 400
    assert (
        test_client.post("/api/notes", content=b"x" * (MAX_PAYLOAD_BYTES + 1)).status_code
        == 413
    )
    assert test_client.post("/api/notes?ttl_seconds=59", content=b"ok").status_code == 422
    assert test_client.post("/api/notes?ttl_seconds=604801", content=b"ok").status_code == 422
    assert test_client.post("/api/notes?max_views=0", content=b"ok").status_code == 422
    assert test_client.post("/api/notes?max_views=101", content=b"ok").status_code == 422


def test_exact_10mb_file_with_crypto_overhead_allowed(client) -> None:
    test_client, _ = client
    payload = b"a" * (MAX_FILE_BYTES + 256)

    created = test_client.post("/api/notes?ttl_seconds=600&max_views=1", content=payload)
    assert created.status_code == 201
    note_id = created.json()["id"]

    consumed = test_client.post(f"/api/notes/{note_id}/consume")
    assert consumed.status_code == 200
    assert len(consumed.content) == len(payload)
    assert consumed.content == payload


def test_concurrent_consume_is_atomic(tmp_path: Path) -> None:
    db_path = tmp_path / "race.db"
    init_db(db_path)
    note_id = create_note(
        db_path,
        b"race-secret",
        expires_at=int(time.time()) + 600,
        max_views=1,
    )

    workers = 12
    barrier = threading.Barrier(workers)

    def attempt() -> tuple[bytes, int] | None:
        barrier.wait()
        return consume_note(db_path, note_id)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda _: attempt(), range(workers)))

    successes = [r for r in results if r is not None]
    assert successes == [(b"race-secret", 0)]
