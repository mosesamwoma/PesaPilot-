# PesaPilot-

A private, multi-user M-Pesa assistant for WhatsApp. Users import an SMS backup once, then ask plain-language questions, get charts, summaries, budgets, forecasts, anomaly alerts and automatic weekly/monthly reports. After the one-time import, new transactions are added by sending `PIN`, a dash, and the full M-Pesa message.

This guide uses **bare metal**: PostgreSQL on the host, Python in `venv/`, no Docker. A `docker-compose.yml` is included, but it is not required.

## At a glance

| Process | Local port | Purpose |
| --- | --- | --- |
| Public API | `8000` | Upload page, private dashboard links, health check |
| Core API | `8001` | WhatsApp commands, AI answers, charts, outbox replies |
| Worker | none | Imports SMS batches and sends scheduled summaries |
| Bot | health `9100` | Baileys WhatsApp connection; relays messages to core |
| Dashboard | Streamlit | Optional local-only explorer for one user or one XML file |

All four processes use the same `.env`. PostgreSQL must be private; only the public API is safe to expose through HTTPS.

## 1. Install once

Requirements: Python 3, PostgreSQL 13+, Node.js 22+ and `openssl`.

```bash
python3 -m venv venv
venv/bin/python -m pip install -r requirements.txt
npm --prefix web install
npm --prefix whatsapp/bot install
```

Skip `python3 -m venv venv` if `venv/` already exists.

## 2. Create secrets and prepare PostgreSQL

If `.env` does not exist, generate it:

```bash
bash scripts/gen-secrets.sh
```

If `.env` already exists, keep it. Do **not** rerun `gen-secrets.sh`; it refuses to overwrite and would otherwise rotate secrets.

Fill in `PP_DOMAIN`, `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` and `PP_SUPPORT_CONTACT` for production. They may stay blank for the local run below because the shell helper overrides the local values.

Set the PostgreSQL superuser password to the generated value. This does not print the secret:

```bash
set -a
. ./.env
set +a
sudo -u postgres psql -v role="${PP_DB_SUPERUSER:-postgres}" -v pw="$PP_DB_SUPERUSER_PASSWORD" <<'SQL'
ALTER USER :"role" PASSWORD :'pw';
SQL
```

If `sudo` asks for a password, run the `ALTER USER` command printed by `scripts/gen-secrets.sh` instead.

Create a throwaway database. Do not use a live database while learning:

```bash
sudo -u postgres dropdb --if-exists pp_local_test
sudo -u postgres createdb pp_local_test
```

Apply the schema:

```bash
set -a
. ./.env
set +a
export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
venv/bin/python scripts/migrate.py
venv/bin/python scripts/migrate.py --status
```

`schema/0001_init.sql` is recorded with a checksum. If it changes after it has been applied, create a fresh database; the migration deliberately refuses drift.

Back up `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` and `PP_INTERNAL_TOKEN`. Changing them breaks existing encrypted JIDs, PIN hashes, RLS context and bot-to-core auth.

## 3. Build the browser assets

```bash
npm --prefix web run typecheck
npm --prefix web run build
npm --prefix whatsapp/bot run typecheck
npm --prefix whatsapp/bot run build
```

The public API serves `web/dist` automatically.

## 4. Run locally

Paste this into **each new terminal** from the repository root. It loads `.env` and then forces the local bare-metal database values:

```bash
pp_local_env() {
  set -a
  . ./.env
  set +a
  export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
  export PP_PUBLIC_BASE_URL=http://127.0.0.1:8000
  export PP_ALLOWED_HOSTS=localhost,127.0.0.1
}
pp_local_env
```

### Terminal 1 — public API

```bash
pp_local_env
venv/bin/python -m uvicorn app.api.public:app_factory --factory \
  --host 127.0.0.1 --port 8000 --no-server-header
```

### Terminal 2 — core API for the bot

```bash
pp_local_env
venv/bin/python -m uvicorn app.api.internal:app_factory --factory \
  --host 127.0.0.1 --port 8001 --no-server-header
```

### Terminal 3 — worker

```bash
pp_local_env
venv/bin/python -m app.worker
```

### Terminal 4 — WhatsApp bot

```bash
pp_local_env
export BOT_API_URL=http://127.0.0.1:8001
export BAILEYS_AUTH_PATH="$PWD/whatsapp/bot/auth"
mkdir -p "$BAILEYS_AUTH_PATH"
npm --prefix whatsapp/bot start
```

The bot prints a QR code. In WhatsApp, open **Linked devices** and scan it. For pairing by code instead, set `BOT_PAIRING_NUMBER` to the phone number with country code and no `+` before starting the bot.

Core uses port `8001` locally so it does not clash with the public API. Docker Compose maps core to `8000` inside its own network.

## 5. Check that it works

```bash
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8001/healthz
curl -fsS http://127.0.0.1:9100/healthz
venv/bin/python -c 'import os,time; p="/tmp/pp-worker-alive"; print("worker-ok" if os.path.exists(p) and time.time()-os.path.getmtime(p)<300 else "worker-down")'
```

The bot health check only returns OK after WhatsApp is linked.

Open `http://127.0.0.1:8000/` to see the upload page.

## 6. Invite users

```bash
set -a
. ./.env
set +a
export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
venv/bin/python scripts/admin.py users
venv/bin/python scripts/admin.py join-code --uses 1 --days 7 --label local
```

Give the printed code to the WhatsApp account you want to test. It is shown once and stored only as a hash.

Other admin actions:

```bash
venv/bin/python scripts/admin.py codes
venv/bin/python scripts/admin.py revoke-codes
```

`codes` shows label, usage and expiry. `revoke-codes` clears all invite-code records. The bootstrap `PP_JOIN_CODE` admits one person by default; set `PP_JOIN_CODE_MAX_USES` higher only if you deliberately want more bootstrap users.

Once registered, send `help` to the bot.

## 7. What users can do in WhatsApp

- **Upload**: get a one-time private link for an SMS Backup & Restore XML export. Upload closes permanently once stored.
- **Add a transaction**: send `1234-UFMD8OKA9Z Confirmed...` with your PIN, a dash and the full M-Pesa message. Delete that chat message afterwards because it contains the PIN.
- **Ask naturally**: “What did I spend on food?”, “Top 5 expenses?”, “How much to Safaricom?”
- **Charts**: ask for pie, line, treemap, heatmap, forecast, overview and many more. Charts arrive as PNG images.
- **Reports**: `Summary`, `Daily summary`, `Weekly summary`, `Monthly summary`, `90 days`, `All time`.
- **Summaries**: `weekly on/off` and `monthly on/off` control automatic reports. Monthly summaries are new.
- **Budgets and alerts**: `Set budget food 5000`, `Set budget transport 3000 weekly`, `My budgets`.
- **Insights**: financial health score, recurring payments, cash runway, anomalies and forecasts.
- **Account**: `Pin` changes PIN, `Dashboard` returns a private dashboard link, `Delete` erases the account and data.

`**bold**` in replies is converted to WhatsApp's `*bold*`.

## 8. Optional local dashboard

The Streamlit dashboard is for your own computer only. Never expose it on a server.

With a database user:

```bash
set -a
. ./.env
set +a
export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
export DASHBOARD_USER_ID=<id from scripts/admin.py users>
venv/bin/python -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

Offline with an SMS XML file:

```bash
DASHBOARD_XML=/path/to/sms-backup.xml \
venv/bin/python -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

The dashboard needs either `DASHBOARD_USER_ID` or `DASHBOARD_XML`. Set `DASHBOARD_PASSWORD` before allowing anyone else to reach it.

## 9. Configuration reference

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_DB_HOST`, `PP_DB_PORT`, `PP_DB_NAME` | `127.0.0.1`, `5432`, `pesapilot-_db` | Local commands above override these. The default name contains a hyphen, so quote it in psql: `psql "dbname=pesapilot-_db"`. |
| `PP_DB_SUPERUSER`, `PP_DB_SUPERUSER_PASSWORD` | `postgres`, empty | Used only by `scripts/migrate.py` and admin commands. |
| `PP_API_DB_PASSWORD`, `PP_WORKER_DB_PASSWORD` | empty | Must be at least 20 characters and different. |
| `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` | empty | 32 random bytes each, base64 or hex, all different. Never rotate casually. |
| `PP_INTERNAL_TOKEN` | empty | At least 32 random characters; bot-to-core auth. |
| `PP_JOIN_CODE` | empty | Bootstrap invite code; at least 8 characters. |
| `PP_JOIN_CODE_MAX_USES`, `PP_JOIN_CODE_TTL_DAYS` | `1`, `30` | Bootstrap invite limits. |
| `PP_DOMAIN`, `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` | empty | Required for real HTTPS deployment. Host guard rejects unknown `Host` headers. |
| `PP_SUPPORT_CONTACT` | operator text | Shown in the consent message. |
| `GROQ_API_KEY` | empty | Optional. Without it, deterministic analysis still works; AI wording and chart interpretation are disabled. |
| `LLM_MODEL_FAST`, `LLM_MODEL_SMART` | `openai/gpt-oss-20b`, `openai/gpt-oss-120b` | Bare-metal Groq models. Compose maps `PP_LLM_MODEL` to legacy `LLM_MODEL`. |
| `PP_SIGNUPS_OPEN`, `PP_MAX_USERS` | `true`, `500` | Registration controls. |
| `PP_MAX_TRANSACTIONS_PER_USER` | `100000` | Import cap. |
| `PP_UPLOAD_MAX_BYTES` | `26214400` | XML upload cap. |
| `PP_LLM_DAILY_LIMIT` | `20` | AI calls per user per day. |
| `PP_FANOUT_SECONDS` | `300` | Worker summary interval. |
| `BOT_API_URL` | internal core URL | Must be `https`, or `http` on a private host. Local value is `http://127.0.0.1:8001`. |
| `BOT_PAIRING_NUMBER` | empty | Optional phone pairing instead of QR; digits only, no `+`. |
| `BOT_OUTBOX_PER_MINUTE`, `BOT_INBOUND_PER_MINUTE` | `20`, `10` | Bot rate limits. |
| `PP_ALLOWED_HOSTS` in local helper | `localhost,127.0.0.1` | Needed for both public and core APIs when a production host list is present. |

## 10. Privacy and security

- Each user's rows are isolated with PostgreSQL row-level security, signed with `PP_CONTEXT_KEY`.
- Roles are least-privilege: `pp_api`, `pp_worker`, `pp_query` and `pp_owner`. Direct SQL is read-only.
- JIDs are encrypted with AES-GCM; PINs use PBKDF2 with an HMAC pepper. Do not lose the keys.
- Raw SMS rows stay in PostgreSQL. If Groq is enabled, sanitized question text and small aggregate facts are sent for wording and interpretation.
- Uploads close permanently after the first successful import. New transactions only come from the PIN-dash WhatsApp message.
- Keep `5432`, `8001`, `9100` and the bot private. Only Caddy or another reverse proxy should expose the public API.

## 11. Expected verification results

`data/raw/sms-20261119141547.xml` should produce:

- 5,573 messages in the XML.
- 3,527 recognized as M-Pesa messages.
- 3,292 transactions stored.
- 229 non-transactions skipped.
- 6 duplicates merged.

After an import, `venv/bin/python scripts/admin.py users` should show `uploaded yes` for that user and the stored transaction count.

## 12. Project layout

| Path | Role |
| --- | --- |
| `app/api/public.py` | Public FastAPI app: upload, dashboard links, health check |
| `app/api/internal.py` | Core FastAPI app: WhatsApp commands, AI, charts, outbox |
| `app/worker.py` | Import batches and scheduled summaries |
| `app/ingest.py` | SMS XML parsing |
| `src/` | Analysis, charts, crypto, database and prompts |
| `dashboard/` | Optional local Streamlit explorer |
| `whatsapp/bot/` | Baileys WhatsApp bot |
| `web/` | Upload page source; builds to `web/dist` |
| `schema/0001_init.sql` | Single checked schema file |
| `scripts/migrate.py` | Schema bootstrap and status |
| `scripts/admin.py` | Invite codes and user listing |
| `scripts/gen-secrets.sh` | Creates `.env` from `.env.example` |

## 13. Production notes

Use the same four processes with production values, managed by `systemd` or your supervisor of choice. Fill the public variables, terminate TLS at Caddy or another reverse proxy, and keep the database, core API, worker and bot off the public internet. `docker-compose.yml` is an optional alternative that uses the same `.env`.
