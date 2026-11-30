# PesaPilot-

A private, multi-user M-Pesa assistant that lives in WhatsApp. Users import their SMS history once, then ask plain-language questions, get summaries, budgets, forecasts, anomaly alerts and charts, and add new transactions by sending a PIN, a dash and the M-Pesa message.

This page is the bare-metal path: PostgreSQL on the host, no Docker. A `docker-compose.yml` is still included if you later want containers.

## Run locally without Docker

Use a throwaway database such as `pp_local_test` while you are learning. Do not point these commands at a live database.

### 1. Install dependencies

```bash
python3 -m venv venv
venv/bin/python -m pip install -r requirements.txt
npm --prefix web install
npm --prefix whatsapp/bot install
```

Skip `python3 -m venv venv` if the virtual environment already exists. Node 22 or newer is required for the web page and bot.

### 2. Prepare the database and secrets

PostgreSQL 13 or newer must be running locally on port 5432. The migration creates the `app` schema, roles and `pgcrypto` extension.

```bash
sudo -u postgres dropdb --if-exists pp_local_test
sudo -u postgres createdb pp_local_test
```

If `sudo` asks for a password, use your PostgreSQL superuser login instead. Set the PostgreSQL superuser password to the generated value from `.env`; `scripts/gen-secrets.sh` prints the exact command when it creates `.env`.

Required values in `.env`:

- `PP_DB_SUPERUSER_PASSWORD`, `PP_API_DB_PASSWORD`, `PP_WORKER_DB_PASSWORD`
- `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` — each 32 random bytes in base64 or hex, and all different
- `PP_INTERNAL_TOKEN` — at least 32 random characters
- `PP_JOIN_CODE` — the first invite code
- `PP_JOIN_CODE_MAX_USES` — leave at `1` unless you deliberately want more bootstrap users
- `PP_PUBLIC_BASE_URL` and `PP_ALLOWED_HOSTS` — set these to your real domain in production
- `GROQ_API_KEY` and `BOT_PAIRING_NUMBER` — optional

Never commit `.env` or print its values. `.env.example` is the template.

### 3. Apply the schema

Run this from the repository root:

```bash
set -a
. ./.env
set +a
export PP_DB_HOST=127.0.0.1
export PP_DB_NAME=pp_local_test
venv/bin/python scripts/migrate.py
venv/bin/python scripts/migrate.py --status
```

There is one schema file, `schema/0001_init.sql`. It is recorded with a checksum. If you change it after applying it, create a fresh database rather than editing the applied one.

### 4. Build the web page and bot

```bash
npm --prefix web run typecheck
npm --prefix web run build
npm --prefix whatsapp/bot run typecheck
npm --prefix whatsapp/bot run build
```

The built web files go to `web/dist`, which the public API serves automatically.

### 5. Start the four processes

Open four terminals in the repository root. Reload `.env` in each one; the environment is not shared between terminals.

**Terminal 1 — public API on port 8000**

```bash
set -a
. ./.env
set +a
export PP_DB_HOST=127.0.0.1
export PP_DB_NAME=pp_local_test
export PP_DB_ROLE=pp_api
export PP_PUBLIC_BASE_URL=http://127.0.0.1:8000
export PP_ALLOWED_HOSTS=localhost,127.0.0.1
venv/bin/uvicorn app.api.public:app_factory --factory \
  --host 127.0.0.1 --port 8000 --no-server-header
```

**Terminal 2 — core API for the bot on port 8001**

```bash
set -a
. ./.env
set +a
export PP_DB_HOST=127.0.0.1
export PP_DB_NAME=pp_local_test
export PP_DB_ROLE=pp_worker
export PP_PUBLIC_BASE_URL=http://127.0.0.1:8000
venv/bin/uvicorn app.api.internal:app_factory --factory \
  --host 127.0.0.1 --port 8001 --no-server-header
```

**Terminal 3 — worker**

```bash
set -a
. ./.env
set +a
export PP_DB_HOST=127.0.0.1
export PP_DB_NAME=pp_local_test
export PP_DB_ROLE=pp_worker
export PP_PUBLIC_BASE_URL=http://127.0.0.1:8000
venv/bin/python -m app.worker
```

**Terminal 4 — WhatsApp bot**

```bash
set -a
. ./.env
set +a
export BOT_API_URL=http://127.0.0.1:8001
export BAILEYS_AUTH_PATH="$PWD/whatsapp/bot/auth"
mkdir -p "$BAILEYS_AUTH_PATH"
cd whatsapp/bot
npm start
```

The bot prints a QR code. In WhatsApp, open **Linked devices** and scan it. To pair by code instead, set `BOT_PAIRING_NUMBER` to the phone number with country code and no `+` before starting the bot.

### 6. Health checks

```bash
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8001/healthz
curl -fsS http://127.0.0.1:9100/healthz
```

The bot health check only returns OK after WhatsApp is linked.

### 7. Invite a test user

```bash
set -a
. ./.env
set +a
export PP_DB_HOST=127.0.0.1
export PP_DB_NAME=pp_local_test
venv/bin/python scripts/admin.py users
venv/bin/python scripts/admin.py join-code --uses 1 --days 7 --label local
```

Share the printed code with the WhatsApp account you want to test. The bootstrap `PP_JOIN_CODE` from `.env` also works. Once registered, send `help` to the bot for the command list.

### Useful commands

```bash
venv/bin/python scripts/admin.py codes
venv/bin/python scripts/admin.py revoke-codes
venv/bin/python scripts/migrate.py --status
curl -fsS http://127.0.0.1:8000/
```

Keep port 5432 private. Only Caddy or a reverse proxy should ever expose the public API in production; core, worker and bot stay on the internal network.

### Before a real deployment

- Import check: `sms-20261119141547.xml` has 5,573 messages; 3,527 are M-Pesa. The import stores 3,292 transactions, skips 229 non-transactions and merges 6 duplicates.
- WhatsApp: charts arrive as images, `**bold**` is converted to WhatsApp's `*bold*`, and `weekly on/off` plus `monthly on/off` control summaries. Monthly summaries are new.
- Invites: use `venv/bin/python scripts/admin.py join-code` for real users. The bootstrap `PP_JOIN_CODE` admits one person by default.
- Legacy folders: `src/`, `dashboard/` and `whatsapp/` are connected to the multi-user server. The local Streamlit dashboard needs `DASHBOARD_USER_ID` or `DASHBOARD_XML`.
- Database name: the default is `pesapilot-_db`. It works, but quote it in psql, for example `psql "dbname=pesapilot-_db"` or `\c "pesapilot-_db"`.
- Superuser password: `scripts/gen-secrets.sh` generates one. You must set that generated password on the PostgreSQL superuser; the script prints the exact command.
