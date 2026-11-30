# PesaPilot

**A private, multi-user M-Pesa assistant on WhatsApp.**

Import your SMS backup once, then just chat: ask questions in plain language, get charts, summaries, budgets, forecasts, anomaly alerts and automatic weekly/monthly reports.

> "What did I spend on food this month?" → answer + chart, straight in WhatsApp.

---

## Features

- **Ask naturally**: "Top 5 expenses?", "How much to Safaricom?"
- **Charts as images**: pie, line, treemap, heatmap, forecast, overview and more.
- **Reports**: daily, weekly, monthly, 90-day and all-time summaries, plus optional automatic delivery.
- **Budgets and alerts**: set category budgets (weekly or monthly) and get warned.
- **Insights**: financial health score, recurring payments, cash runway, anomalies, forecasts.
- **Multi-user and private**: each user's data is isolated with PostgreSQL row-level security; JIDs are encrypted and PINs are hashed.
- **Works without AI**: deterministic analysis runs with no API key. Add a Groq key for natural wording and chart interpretation.
- **Bare metal friendly**: no Docker required (a `docker-compose.yml` is included as an option).

## How it works

```
 WhatsApp ──► Bot (Baileys, :9100 health)
                 │  PP_INTERNAL_TOKEN
                 ▼
            Core API (:8001) ──► PostgreSQL (RLS, private)
                                      ▲
 Browser ──► Public API (:8000)       │
 (upload, dashboard links)            │
                                 Worker (imports, scheduled summaries)
```

| Process | Local port | Purpose |
| --- | --- | --- |
| Public API | `8000` | Upload page, private dashboard links, health check |
| Core API | `8001` | WhatsApp commands, AI answers, charts, outbox replies |
| Worker | none | Imports SMS batches, sends scheduled summaries |
| Bot | `9100` (health) | Baileys WhatsApp connection; relays messages to core |
| Dashboard | Streamlit | Optional local-only explorer |

All processes read the same `.env`. Only the public API is ever safe to expose, and only through HTTPS.

---

## Quick start (local)

**Requirements:** Python 3, PostgreSQL 13+, Node.js 22+, `openssl`.

Run everything from the repository root. Use a **throwaway database** while learning.

### 1. Install dependencies

```bash
python3 -m venv venv              # skip if venv/ already exists
venv/bin/python -m pip install -r requirements.txt
npm --prefix web install
npm --prefix whatsapp/bot install
```

### 2. Create secrets

```bash
bash scripts/gen-secrets.sh
```

> ⚠️ If `.env` already exists, **keep it and do not rerun the script**. It refuses to overwrite so secrets are not rotated by accident.

For a local run you can leave `PP_DOMAIN`, `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` and `PP_SUPPORT_CONTACT` blank; the helper below overrides them.

**Back up** `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` and `PP_INTERNAL_TOKEN`. Changing them breaks encrypted JIDs, PIN hashes, RLS context and bot-to-core auth.

### 3. Prepare PostgreSQL

Set the superuser password to the generated value (the secret is not printed):

```bash
set -a; . ./.env; set +a
sudo -u postgres psql -v role="${PP_DB_SUPERUSER:-postgres}" -v pw="$PP_DB_SUPERUSER_PASSWORD" <<'SQL'
ALTER USER :"role" PASSWORD :'pw';
SQL
```

If `sudo` prompts for a password, run the `ALTER USER` command printed by `gen-secrets.sh` instead.

Create a test database and apply the schema:

```bash
sudo -u postgres dropdb --if-exists pp_local_test
sudo -u postgres createdb pp_local_test

set -a; . ./.env; set +a
export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
venv/bin/python scripts/migrate.py
venv/bin/python scripts/migrate.py --status
```

`schema/0001_init.sql` is stored with a checksum. If it changes after being applied, create a fresh database; migration refuses drift on purpose.

### 4. Build the front ends

```bash
npm --prefix web run typecheck && npm --prefix web run build
npm --prefix whatsapp/bot run typecheck && npm --prefix whatsapp/bot run build
```

The public API serves `web/dist` automatically.

### 5. Run the four processes

Paste this helper into **every new terminal**. It loads `.env`, then forces local values:

```bash
pp_local_env() {
  set -a; . ./.env; set +a
  export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
  export PP_PUBLIC_BASE_URL=http://127.0.0.1:8000
  export PP_ALLOWED_HOSTS=localhost,127.0.0.1
}
```

**Terminal 1: Public API**

```bash
pp_local_env
venv/bin/python -m uvicorn app.api.public:app_factory --factory \
  --host 127.0.0.1 --port 8000 --no-server-header
```

**Terminal 2: Core API**

```bash
pp_local_env
venv/bin/python -m uvicorn app.api.internal:app_factory --factory \
  --host 127.0.0.1 --port 8001 --no-server-header
```

**Terminal 3: Worker**

```bash
pp_local_env
venv/bin/python -m app.worker
```

**Terminal 4: WhatsApp bot**

```bash
pp_local_env
export BOT_API_URL=http://127.0.0.1:8001
export BAILEYS_AUTH_PATH="$PWD/whatsapp/bot/auth"
mkdir -p "$BAILEYS_AUTH_PATH"
npm --prefix whatsapp/bot start
```

The bot prints a QR code. In WhatsApp go to **Linked devices** and scan it. To pair by code instead, set `BOT_PAIRING_NUMBER` (country code, digits only, no `+`) before starting.

> Core uses `8001` locally so it doesn't clash with the public API. Docker Compose maps core to `8000` inside its own network.

### 6. Check health

```bash
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8001/healthz
curl -fsS http://127.0.0.1:9100/healthz     # OK only after WhatsApp is linked
venv/bin/python -c 'import os,time; p="/tmp/pp-worker-alive"; print("worker-ok" if os.path.exists(p) and time.time()-os.path.getmtime(p)<300 else "worker-down")'
```

Open <http://127.0.0.1:8000/> to see the upload page.

### 7. Invite yourself and say hello

```bash
set -a; . ./.env; set +a
export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
venv/bin/python scripts/admin.py join-code --uses 1 --days 7 --label local
```

Send the printed code (shown once, stored only as a hash) from the WhatsApp account you want to test, then send `help`.

---

## Using PesaPilot in WhatsApp

| Want to… | Do this |
| --- | --- |
| **Import history** | Ask for upload; you get a one-time private link for an *SMS Backup & Restore* XML export. Upload closes permanently after the first successful import. |
| **Add a new transaction** | Send `PIN-<full M-Pesa message>`, e.g. `1234-UFMD8OKA9Z Confirmed...`. **Delete that chat message afterwards**, it contains your PIN. |
| **Ask a question** | "What did I spend on food?", "Top 5 expenses?", "How much to Safaricom?" |
| **Get a chart** | Ask for a pie, line, treemap, heatmap, forecast, overview, etc. |
| **Get a report** | `Summary`, `Daily summary`, `Weekly summary`, `Monthly summary`, `90 days`, `All time` |
| **Auto reports** | `weekly on/off`, `monthly on/off` |
| **Budgets** | `Set budget food 5000`, `Set budget transport 3000 weekly`, `My budgets` |
| **Insights** | Financial health score, recurring payments, cash runway, anomalies, forecasts |
| **Account** | `Pin` (change PIN), `Dashboard` (private link), `Delete` (erase account and data) |

`**bold**` in replies is converted to WhatsApp's `*bold*`.

## Admin: inviting users

```bash
set -a; . ./.env; set +a
export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test

venv/bin/python scripts/admin.py users                                   # list users
venv/bin/python scripts/admin.py join-code --uses 1 --days 7 --label x   # new invite
venv/bin/python scripts/admin.py codes                                   # label, usage, expiry
venv/bin/python scripts/admin.py revoke-codes                            # clears ALL invite records
```

The bootstrap `PP_JOIN_CODE` admits one person by default. Raise `PP_JOIN_CODE_MAX_USES` only if you deliberately want more bootstrap users.

## Optional: local dashboard

A Streamlit explorer for **your own computer only**. Never expose it on a server.

```bash
# From the database
set -a; . ./.env; set +a
export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
export DASHBOARD_USER_ID=<id from scripts/admin.py users>
venv/bin/python -m streamlit run dashboard/app.py --server.address 127.0.0.1

# Or offline from an SMS XML file
DASHBOARD_XML=/path/to/sms-backup.xml \
venv/bin/python -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

One of `DASHBOARD_USER_ID` or `DASHBOARD_XML` is required. Set `DASHBOARD_PASSWORD` before letting anyone else reach it.

---

## Configuration reference

### Database

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_DB_HOST`, `PP_DB_PORT`, `PP_DB_NAME` | `127.0.0.1`, `5432`, `pesapilot-_db` | The default name contains a hyphen; quote it: `psql "dbname=pesapilot-_db"`. |
| `PP_DB_SUPERUSER`, `PP_DB_SUPERUSER_PASSWORD` | `postgres`, empty | Used only by `migrate.py` and admin commands. |
| `PP_API_DB_PASSWORD`, `PP_WORKER_DB_PASSWORD` | empty | At least 20 characters each, and different. |

### Secrets

| Variable | Notes |
| --- | --- |
| `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` | 32 random bytes each (base64 or hex), all different. Never rotate casually. |
| `PP_INTERNAL_TOKEN` | At least 32 random characters. Bot-to-core auth. |
| `PP_JOIN_CODE` | Bootstrap invite code, at least 8 characters. |

### Access and limits

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_JOIN_CODE_MAX_USES`, `PP_JOIN_CODE_TTL_DAYS` | `1`, `30` | Bootstrap invite limits. |
| `PP_SIGNUPS_OPEN`, `PP_MAX_USERS` | `true`, `500` | Registration controls. |
| `PP_MAX_TRANSACTIONS_PER_USER` | `100000` | Import cap. |
| `PP_UPLOAD_MAX_BYTES` | `26214400` (25 MB) | XML upload cap. |
| `PP_LLM_DAILY_LIMIT` | `20` | AI calls per user per day. |
| `PP_FANOUT_SECONDS` | `300` | Worker summary interval. |

### Deployment

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_DOMAIN`, `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` | empty | Required for real HTTPS deployment. The host guard rejects unknown `Host` headers. Locally, use `localhost,127.0.0.1` for both public and core APIs. |
| `PP_SUPPORT_CONTACT` | operator text | Shown in the consent message. |

### AI (optional)

| Variable | Default | Notes |
| --- | --- | --- |
| `GROQ_API_KEY` | empty | Without it, analysis still works; AI wording and chart interpretation are disabled. |
| `LLM_MODEL_FAST`, `LLM_MODEL_SMART` | `openai/gpt-oss-20b`, `openai/gpt-oss-120b` | Bare-metal Groq models. Compose maps `PP_LLM_MODEL` to legacy `LLM_MODEL`. |

### Bot

| Variable | Default | Notes |
| --- | --- | --- |
| `BOT_API_URL` | internal core URL | Must be `https`, or `http` on a private host. Locally: `http://127.0.0.1:8001`. |
| `BOT_PAIRING_NUMBER` | empty | Pair by code instead of QR; digits only, no `+`. |
| `BOT_OUTBOX_PER_MINUTE`, `BOT_INBOUND_PER_MINUTE` | `20`, `10` | Bot rate limits. |

---

## Privacy and security

- **Isolation:** each user's rows are protected by PostgreSQL row-level security, signed with `PP_CONTEXT_KEY`.
- **Least privilege:** roles `pp_api`, `pp_worker`, `pp_query` and `pp_owner`. Direct SQL access is read-only.
- **Crypto:** JIDs use AES-GCM; PINs use PBKDF2 with an HMAC pepper. Lose the keys and you lose the data.
- **AI exposure:** raw SMS rows stay in PostgreSQL. If Groq is enabled, only sanitized question text and small aggregate facts are sent.
- **One-shot uploads:** uploads close after the first successful import. New transactions arrive only via the PIN-dash WhatsApp message.
- **Network:** keep `5432`, `8001`, `9100` and the bot private. Only a reverse proxy (e.g. Caddy) should expose the public API.

## Verifying your setup

Importing `data/raw/sms-20261119141547.xml` should produce:

| Result | Expected |
| --- | --- |
| Messages in the XML | 5,573 |
| Recognized as M-Pesa | 3,527 |
| Transactions stored | 3,292 |
| Non-transactions skipped | 229 |
| Duplicates merged | 6 |

Afterwards, `venv/bin/python scripts/admin.py users` should show `uploaded yes` and the stored transaction count for that user.

## Troubleshooting

| Symptom | Likely cause / fix |
| --- | --- |
| Bot `/healthz` fails | WhatsApp isn't linked yet. Scan the QR (or use `BOT_PAIRING_NUMBER`). |
| Migration complains about drift | `0001_init.sql` changed after being applied. Create a fresh database. |
| `gen-secrets.sh` refuses to run | `.env` already exists. This is intentional; edit it by hand. |
| Requests rejected with a host error | `PP_ALLOWED_HOSTS` doesn't include the host you're using. |
| `psql` fails on `pesapilot-_db` | Quote the name: `psql "dbname=pesapilot-_db"`. |
| Worker reports `worker-down` | The worker hasn't touched `/tmp/pp-worker-alive` in 5 minutes. Check Terminal 3. |
| Existing users can't log in after changing `.env` | A key or token was rotated. Restore the originals. |
| No AI wording in replies | `GROQ_API_KEY` is unset or the user hit `PP_LLM_DAILY_LIMIT`. |

## Production deployment

Run the same four processes with production values under `systemd` or your supervisor of choice:

1. Fill `PP_DOMAIN`, `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` and `PP_SUPPORT_CONTACT`.
2. Terminate TLS at Caddy (or another reverse proxy) in front of the public API only.
3. Keep the database, core API, worker and bot off the public internet.
4. Back up your four secret keys somewhere safe.

`docker-compose.yml` is an optional alternative that uses the same `.env`.