# PesaPilot-

Multi-user M-Pesa assistant. People share one WhatsApp number, import their own
SMS history through a private web page, and ask questions in plain language.
Every account is isolated by PostgreSQL row-level security.

## Runtime

```
Browser ── HTTPS/Caddy ──> api (public, pp_api) ──────┐
WhatsApp ── Baileys bot ──> core (pp_worker) ─────────┼──> PostgreSQL on the host
                            worker (pp_worker) ───────┘
```

| Service | Role | Holds | Reachable from |
|---|---|---|---|
| `api` | `pp_api` | DB password, signed context key | internet through Caddy |
| `core` | `pp_worker` | DB password, context/encryption/HMAC keys, internal token, Groq key | bot only, private network |
| `worker` | `pp_worker` | DB password, context key, Groq key | nothing, no listener |
| `bot` | none | internal token | WhatsApp and `core` |
| `caddy` | none | TLS certificates | internet |
| PostgreSQL | none | data | host only, containers via Docker gateway |

Python services start through `entrypoint_baileys.sh`, which validates the
role-specific environment, waits for PostgreSQL, then `exec`s the service.
The `migrate` service runs before `api`, `core` and `worker`. It creates roles,
applies `schema/0001_init.sql`, writes the checksum ledger and verifies the
signed context key.

## Repository layout

```
app/api/public.py     dashboard session exchange, browser imports, upload form
app/api/internal.py   bot-facing core commands, PIN gate, signed RLS context
app/api/deps.py        auth, host guard, body limits, rate limits, analyzer cache
app/ingest.py          XML and web-batch parsing
app/worker.py          staged batch imports, outbox fan-out, scheduled work
src/                   database layer, parser, analyzer, charts, forecasting,
                       anomaly/budget logic, Groq client, security helpers
web/                   browser dashboard and SMS-scanner front end
dashboard/             local Streamlit testing UI; imports src directly
whatsapp/bot/          Baileys bot; talks only to the core API
entrypoint_baileys.sh  validates env, waits for DB, starts Python services
schema/0001_init.sql   the single consolidated schema
scripts/migrate.py     schema apply/upgrade/status
scripts/gen-secrets.sh generate .env secrets
```

Old single-user code is not part of this repo. Its useful behavior now lives in
`app/api/internal.py`.

## Quick start

Requirements: Docker with the Compose plugin, PostgreSQL 15 or newer running on
the host, a domain pointing at the server, and ports 80/443 open.

```bash
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
scripts/gen-secrets.sh
nano .env                 # set PP_DOMAIN, PP_PUBLIC_BASE_URL, PP_ALLOWED_HOSTS,
                          # PP_SUPPORT_CONTACT and optionally GROQ_API_KEY
docker compose up -d --build
docker compose logs -f bot
```

Pair the WhatsApp number when the QR code appears, or set
`BOT_PAIRING_NUMBER` for a pairing code. Use a dedicated number.

### Host PostgreSQL

Compose does not run a database container. It reaches the host database through
`host.docker.internal`, mapped by `extra_hosts` in `docker-compose.yml`.

Prepare the host database once, using the matching value from `.env`:

```bash
sudo -u postgres psql -c "ALTER USER postgres PASSWORD '<PP_DB_SUPERUSER_PASSWORD>';"
sudo -u postgres createdb pesapilot-_db   # or your PP_DB_NAME
```

Allow the Docker bridge to connect. In `postgresql.conf`:

```conf
listen_addresses = 'localhost,172.17.0.1'
```

In `pg_hba.conf` (replace `pesapilot-_db` with your `PP_DB_NAME`):

```conf
host  pesapilot-_db  postgres,pp_api,pp_worker  172.16.0.0/12  scram-sha-256
```

Then restart PostgreSQL and, if UFW is active, allow the Docker subnet:

```bash
sudo systemctl restart postgresql
sudo ufw allow from 172.16.0.0/12 to any port 5432 proto tcp
```

The `migrate` service creates `pp_api` and `pp_worker` and applies the schema.
It waits for the host database before starting the other services.

Check or re-run migrations with:

```bash
docker compose run --rm migrate migrate --status
docker compose run --rm migrate migrate
```

There is no down migration. Take a snapshot before schema changes and restore
from that snapshot only on a stopped/empty target database.

## Run locally without Docker

Use this before involving Caddy, WhatsApp or the bot. It uses the same APIs and
`src` code as production. Install dependencies and build the browser assets once:

```bash
.venv/bin/pip install -r requirements.txt
(cd web && npm ci --ignore-scripts && npm run build)
```

Create a throwaway database, then apply the schema. Never point these commands at
a live database:

```bash
sudo -u postgres createdb pp_local_test
PP_DB_NAME=pp_local_test PP_DB_HOST=127.0.0.1 .venv/bin/python scripts/migrate.py
```

Run each service in its own terminal. Every command overrides `.env` so it uses
localhost instead of the Docker gateway:

```bash
# public API: http://localhost:8000
PP_DB_NAME=pp_local_test PP_DB_HOST=127.0.0.1 PP_DB_ROLE=pp_api \
PP_PUBLIC_BASE_URL=http://localhost:8000 PP_ALLOWED_HOSTS=localhost,127.0.0.1 \
.venv/bin/python -m uvicorn app.api.public:app_factory --factory \
  --host 127.0.0.1 --port 8000 --no-server-header

# core API: http://localhost:8001 (the bot normally calls this)
PP_DB_NAME=pp_local_test PP_DB_HOST=127.0.0.1 PP_DB_ROLE=pp_worker \
PP_PUBLIC_BASE_URL=http://localhost:8000 \
.venv/bin/python -m uvicorn app.api.internal:app_factory --factory \
  --host 127.0.0.1 --port 8001 --no-server-header

# batch importer and scheduled work
PP_DB_NAME=pp_local_test PP_DB_HOST=127.0.0.1 PP_DB_ROLE=pp_worker \
PP_PUBLIC_BASE_URL=http://localhost:8000 \
.venv/bin/python -m app.worker
```

`POST /internal/inbound` returns bot replies directly in its JSON response. The
outbox is for messages started by the server, such as weekly summaries. To test
onboarding, send the invite code from `.env`, then `I AGREE`, then a 4-12 digit
PIN to the core API. Send `upload` and the PIN again to get a private upload URL.

Check that the APIs are up with:

```bash
curl -H 'Host: localhost' http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8001/healthz
```

Stop the three background terminals with Ctrl+C. The public API automatically
serves either `web_dist/` or the locally built `web/dist/`.

### Link WhatsApp locally

With the core API still running, start the bot in a fourth terminal. It reads the
internal token from `.env` and talks only to the local core API:

```bash
set -a
. ./.env
set +a
export BOT_API_URL=http://127.0.0.1:8001
export BAILEYS_AUTH_PATH="$PWD/whatsapp/bot/baileys_auth"
cd whatsapp/bot && node dist/index.js
```

If your prompt is already inside `whatsapp/bot`, source `../.env` instead and
skip the final `cd whatsapp/bot`. If you are inside `whatsapp/`, use `../.env`
and run `node bot/dist/index.js` with `BAILEYS_AUTH_PATH="$PWD/bot/baileys_auth"`.

Scan the QR code it prints with **WhatsApp > Linked devices > Link a device**.
Alternatively set `BOT_PAIRING_NUMBER` to your number with country code and no
`+` before starting; the bot will print a pairing code instead. Credentials are
stored in the ignored `whatsapp/bot/baileys_auth/` directory.

Confirm the link with:

```bash
curl http://127.0.0.1:9100/healthz
```

Once linked, send the invite code, `I AGREE`, then a PIN from that WhatsApp
number. Send `upload` and your PIN again to receive the private upload link.

## Local testing dashboard

`dashboard/app.py` is a Streamlit UI for testing the same `src` logic without
the WhatsApp bot. Run it on your own computer, never inside Docker or on a
public server. Point `.env` at the same PostgreSQL database (use an SSH tunnel
for a remote database), set `DASHBOARD_PASSWORD`, then run:

```bash
.venv/bin/streamlit run dashboard/app.py
```

It has Dashboard, Smart Insights, Chart Studio, Forecast, Budgets, Ask AI,
Transactions and Anomalies pages.

## Using it

New users join with `PP_JOIN_CODE` and set a 4-12 digit PIN. Sensitive commands
require the PIN again.

| Say | Result |
|---|---|
| `upload` | Private XML upload link, valid 15 minutes |
| *(paste an M-Pesa SMS)* | Adds that one transaction |
| `dashboard` | Private dashboard link, valid 1 hour |
| `summary`, `today`, `weekly summary`, `monthly summary`, `summary 90 days` | Period summaries |
| `pie chart of spending by category`, `bar chart top 5 recipients`, `heatmap` | Charts |
| `forecast`, `forecast 30 days` | Spending prediction |
| `anomalies` | Unusual transactions |
| `set budget food 5000`, `my budgets` | Budgets |
| `daily on`, `weekly on`, `monthly on` (or `off`) | Scheduled summaries |
| `ask how much I spent on food last month` | Read-only, user-scoped SQL answer |
| `pinchange`, `delete my data` | PIN change and account deletion |
| `help` | Full command list |

Export XML from Android with *SMS Backup & Restore*. The upload page filters
messages in the browser; the server re-parses every uploaded message before
storing anything.

## Configuration

`.env.example` documents every variable. `scripts/gen-secrets.sh` creates `.env`
with mode 600 and refuses to overwrite an existing file. Back up
`PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` and `PP_INTERNAL_TOKEN`;
they cannot be rotated in place.

## Development checks

```bash
.venv/bin/python -m compileall -q app dashboard src scripts
bash -n scripts/gen-secrets.sh
cd web && npm ci --ignore-scripts && npm run typecheck && npm run build
cd ../whatsapp/bot && npm ci --ignore-scripts && npm run typecheck && npm run build
docker compose config --quiet
```
