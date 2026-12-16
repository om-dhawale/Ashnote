# SPEC

Self-destructing note and file sharing. Anyone can share text or a file through a
link that dies after a time limit or a number of views. Content is encrypted in the
browser, so the server never sees readable data.

## Stack
Python (`uv`), FastAPI (`fastapi[standard]`), SQLite / Postgres (`psycopg[binary]`), plain HTML/JS.

## Decisions
- Use browser `Web Crypto API` (AES-128-GCM, 22-char `#key`) with binary packing; filenames and MIME types are encrypted inside the payload.
- Two-step reveal: `GET /{id}` (8-char alphanumeric ID) shows a reveal page without burning a view; `POST /api/notes/{id}/consume` atomically consumes and returns ciphertext.
- Use Postgres (`DATABASE_URL`, e.g. Neon) when configured, falling back to SQLite (`WAL` mode) locally; run single-worker FastAPI with an in-memory IP rate limiter.
- Limits: 10 MB max size, max 7-day expiry, 1–100 views.

## Rules
- Key lives only in the URL fragment (`#key`). The server never sees or logs it.
- Missing, expired, and used-up links all return the same 404.
- Read and view-count decrement must be atomic.
- No accounts, payments, editing, or dashboards.

## Milestones
1. Skeleton and health check
2. Read-once text note, with a simple page to try it
3. Expiry (time and views)
4. Browser encryption
5. File upload (10 MB max)
6. Cleanup job for expired items
7. Rate limiting
8. Dockerfile and deploy
