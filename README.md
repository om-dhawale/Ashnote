# Ashnote

**Share secrets without leaving a trail.**

Send passwords, API keys, private notes, or files up to **10 MB** using a link that self-destructs after a time limit or number of views. Everything—including filenames—is encrypted in your browser before upload, so neither chat history nor the server ever holds a readable copy.

---

## How It Works

```mermaid
flowchart LR
    A["Your Browser<br/>Encrypts with random AES-256-GCM key"] -->|Sends ciphertext only| B["Ashnote Server<br/>Stores encrypted blob in SQLite"]
    A -. "Shares /n/{id}#key" .-> C["Recipient Browser<br/>Clicks Reveal"]
    C -->|Atomic burn &amp; fetch| B
    B -->|Returns ciphertext| C
    C -->|Decrypts locally with #key| D["Note / File Download"]
```

- **Zero-knowledge encryption** — Encryption runs locally via the browser `Web Crypto API`. The decryption key lives only in the URL `#fragment`, which browsers never send to servers.
- **Bot-safe reveal** — Link-preview crawlers (WhatsApp, Slack, Discord) only see the prompt page and never burn a 1-view note.
- **Atomic self-destruction** — Reads use a serialized SQLite transaction (`BEGIN IMMEDIATE`) so simultaneous opens cannot read a 1-view link twice; expired and used-up links return the same `404`.

---

## How to Use It

1. **Create** — Paste a note or drop a file (up to 10 MB), pick an expiry (`10m`–`7d`) and max views (`1`–`100`), and click **Encrypt & Create Link**.
2. **Share** — Copy the generated `/n/{id}#key` link and send it.
3. **Reveal & burn** — When the recipient clicks **Reveal & Decrypt Note**, the note decrypts in their browser and vanishes once views or time run out.

---

## Run Locally

Requires **Python 3.13+** and **[uv](https://docs.astral.sh/uv/)**.

```bash
uv sync
uv run fastapi dev app/main.py
```

Open `http://127.0.0.1:8000` (tests: `uv run pytest -v`).

### Run with Docker

```bash
docker build -t ashnote .
docker run -d --name ashnote -p 8000:8000 -v ashnote_data:/data ashnote
```

> Deploying online requires **HTTPS** (for browser `Web Crypto API`) and a persistent volume mounted at `/data` (`ASHNOTE_DB_PATH=/data/ashnote.db`, `ASHNOTE_TRUST_PROXY=1`).
