# Ashnote

Self-destructing, zero-knowledge note and file sharing (up to 10 MB). Content and filenames are encrypted in the browser (`AES-256-GCM`); the key lives only in the URL `#fragment` and is never sent to the server.

## Run Locally

```bash
uv sync
uv run fastapi dev app/main.py
```

Run tests:

```bash
uv run pytest -v
```

## Run with Docker

```bash
docker build -t ashnote .
docker run -d \
  --name ashnote \
  -p 8000:8000 \
  -v ashnote_data:/data \
  --restart unless-stopped \
  ashnote
```

Verify health:

```bash
curl http://127.0.0.1:8000/health
```

## Deploy Online

Ashnote needs **HTTPS** (browsers require a secure context for `Web Crypto API`) and a **persistent volume** mounted at `/data` (so `ashnote.db` survives restarts). Run **1 worker** (`--workers 1`) because rate limiting is in-memory and SQLite uses local storage.

### Railway / Render
1. Push this repo to GitHub and create a new service from the `Dockerfile`.
2. Attach a persistent volume mounted at `/data`.
3. Confirm env vars: `ASHNOTE_DB_PATH=/data/ashnote.db` and `ASHNOTE_TRUST_PROXY=1`.

### Fly.io
1. Launch from the `Dockerfile`:
   ```bash
   fly launch --no-deploy
   fly volumes create ashnote_data --size 1
   ```
2. Mount `/data` in `fly.toml` under `[mounts]`:
   ```toml
   [mounts]
     source = "ashnote_data"
     destination = "/data"
   ```
3. Deploy: `fly deploy`

### VPS (Docker + Caddy)
Run the container on `127.0.0.1:8000` with `-v ashnote_data:/data` and point Caddy (`reverse_proxy 127.0.0.1:8000`) at your domain for automatic HTTPS.

## Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `ASHNOTE_DB_PATH` | `ashnote.db` (`/data/ashnote.db` in Docker) | SQLite database path |
| `ASHNOTE_TRUST_PROXY` | unset (`1` in Docker) | Trust `X-Forwarded-For` from reverse proxy |
| `ASHNOTE_CLEANUP_INTERVAL_SECONDS` | `300` | Expired-note cleanup interval |
| `ASHNOTE_CREATE_LIMIT` | `20` | Max creates per IP per create window |
| `ASHNOTE_CREATE_WINDOW_SECONDS` | `600` | Create rate-limit window (seconds) |
| `ASHNOTE_READ_LIMIT` | `60` | Max reads/views per IP per read window |
| `ASHNOTE_READ_WINDOW_SECONDS` | `60` | Read rate-limit window (seconds) |
| `PORT` | `8000` | Container HTTP port |
