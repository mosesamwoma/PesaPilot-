# PesaPilot

Multi-user M-Pesa assistant. People share one WhatsApp number, import their own
SMS history through a private web page, and ask questions in plain language.
Every account is isolated by PostgreSQL row-level security (RLS).

## What runs where

```
Browser ── HTTPS/Caddy ──> api   (public, pp_api)  ─┐
WhatsApp ── Baileys bot ──> core (private, pp_worker) ┼──> PostgreSQL on the host
                            worker (pp_worker)      ─┘
```

| Service | Start command | Listener | DB role | Notes |
|---|---|---|---|---|
| `migrate` | `docker compose run --rm migrate migrate` | none | superuser | Applies `schema/0001_init.sql`, creates `pp_api`/`pp_worker`, seeds keys and invite code |
| `api` | `docker compose up -d api` | `8000` behind Caddy | `pp_api` | Web app, private upload/dashboard links, export and delete |
| `core` | `docker compose up -d core` | `8000` on the private network | `pp_worker` | WhatsApp command handling; protected by `PP_INTERNAL_TOKEN` |
| `worker` | `docker compose up -d worker` | none | `pp_worker` | Staged imports, outbox fan-out, weekly/budget summaries, expiry cleanup |
| `bot` | `docker compose up -d bot` | `9100` loopback health check | none | Baileys; talks only to `core` with the internal token |
| `caddy` | `docker compose up -d caddy` | `80`, `443` | none | TLS termination; blocks `/internal/*` from the internet |
| `dashboard` | `.venv/bin/streamlit run dashboard/app.py` | Streamlit `8501` | local fallback | **Local testing only.** Never run it in Docker or on a server |

Python services use `entrypoint_baileys.sh` in Docker. It validates the
role-specific environment, waits for PostgreSQL, then starts the service.
`migrate` always runs before `api`, `core` and `worker`.

Security boundaries:

- `api` uses `pp_api`, which cannot bypass RLS.
- `core`/`worker` use `pp_worker` and sign a per-user context with
  `PP_CONTEXT_KEY` before touching user tables.
- `ask ...` reaches a read-only `pp_query` function and a SQL allowlist.
- The bot never holds database credentials. Do not publish `core` on port 8001.

## Repository layout

```
app/api/public.py     browser dashboard session, XML/upload page, export/delete
app/api/internal.py   WhatsApp commands, PIN gate, signed RLS context, outbox API
app/api/deps.py       auth, host guard, body limits, rate limits, analyzer cache
app/ingest.py         XML and browser-batch parsing
app/worker.py         import batches, scheduled summaries, outbox fan-out
src/                  DB layer, parser, analyzer, charts, forecasts, budgets,
                      anomaly detection, Groq client, SQL guard, security helpers
web/                  browser dashboard and local SMS scanner; builds to web/dist
dashboard/            local Streamlit UI (imports src directly)
whatsapp/bot/         Baileys bot; only calls the core API
schema/0001_init.sql  the single consolidated schema
scripts/migrate.py    schema apply/upgrade/status
scripts/gen-secrets.sh creates .env with random secrets
entrypoint_baileys.sh container entrypoint for migrate/api/core/worker
src/plotly_charts.py  retained chart helper module; dashboard uses dashboard/plotly_charts.py
```

## Prerequisites

- Docker Engine with the Compose plugin for the production stack.
- PostgreSQL 15+ **on the host**. Compose does not start a database container.
- A DNS A/AAAA record pointing at this server and ports `80`/`443` open.
- Python 3.12 and a virtual environment for local testing.
- Node.js 22+ (Node 24 is used by the Dockerfiles) for `web/` and `whatsapp/bot/`.
- `openssl` and `curl`.

## First-time setup

```bash
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
./scripts/gen-secrets.sh          # creates .env with mode 600; refuses to overwrite
nano .env
```

`gen-secrets.sh` generates the database passwords, `PP_CONTEXT_KEY`,
`PP_ENCRYPTION_KEY`, `PP_HMAC_KEY`, `PP_INTERNAL_TOKEN` and `PP_JOIN_CODE`.
Set these yourself before starting:

```dotenv
PP_DOMAIN=bot.example.com
PP_PUBLIC_BASE_URL=https://bot.example.com
PP_ALLOWED_HOSTS=bot.example.com
PP_SUPPORT_CONTACT=you@example.com
```

Optional but useful:

```dotenv
GROQ_API_KEY=...                  # enables ask/AI features; only question text is sent
BOT_PAIRING_NUMBER=2547...        # digits only, country code, no "+"; blank means QR code
```

Back up `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` and
`PP_INTERNAL_TOKEN`. They cannot be rotated in place; the migration refuses to
start if `PP_CONTEXT_KEY` no longer matches the key stored in the database.

Docker builds both the web assets and the bot during `docker compose up -d --build`.
For local Python runs, build them once yourself:

```bash
(cd web && npm ci --ignore-scripts && npm run build)
(cd whatsapp/bot && npm ci --ignore-scripts && npm run build)
```

## Host PostgreSQL

Create the database once. The name must match `PP_DB_NAME` in `.env`.

```bash
sudo -u postgres psql -c "ALTER USER postgres WITH PASSWORD '<PP_DB_SUPERUSER_PASSWORD>';"
sudo -u postgres createdb pesapilot-_db      # or your PP_DB_NAME
```

If your superuser is not `postgres`, set `PP_DB_SUPERUSER` in `.env` to the
correct role name. `PP_DB_SUPERUSER_PASSWORD` must be that role's password.

Allow the Docker bridge to reach the host database. In `postgresql.conf`:

```conf
listen_addresses = 'localhost,172.17.0.1'
```

In `pg_hba.conf` (replace the database name with your `PP_DB_NAME` if different):

```conf
host  pesapilot-_db  postgres,pp_api,pp_worker  172.16.0.0/12  scram-sha-256
```

Then:

```bash
sudo systemctl restart postgresql
sudo ufw allow from 172.16.0.0/12 to any port 5432 proto tcp   # if UFW is active
```

In Docker, `PP_DB_HOST` defaults to `host.docker.internal`, mapped by
`extra_hosts` in `docker-compose.yml`. Do **not** set it to `127.0.0.1` for the
Compose stack. For bare-metal Python, `POSTGRES_HOST=auto` resolves to
`127.0.0.1`; you can also set `PP_DB_HOST=127.0.0.1` explicitly.

Apply or inspect the schema:

```bash
docker compose run --rm migrate migrate
docker compose run --rm migrate migrate --status
```

There is no down migration. `schema/` must contain only `0001_init.sql`; keep a
database snapshot before changing schema code.

## Start the production stack

```bash
docker compose up -d --build
docker compose logs -f bot
```

A QR code is printed in the bot logs. Scan it with
**WhatsApp > Linked devices > Link a device**. If `BOT_PAIRING_NUMBER` is set,
a pairing code is printed instead; use **Link with phone number**. Use a
dedicated WhatsApp number.

Useful commands:

```bash
docker compose ps
docker compose logs -f api core worker bot
docker compose restart bot
curl -fsS https://bot.example.com/healthz        # your PP_DOMAIN
```

`docker compose down` keeps the database and the Baileys/TLS volumes. Do not use
`docker compose down -v` unless you intentionally want to erase bot pairing and
Caddy certificate state.

## Onboarding and everyday use

From the linked WhatsApp number:

1. Send the value of `PP_JOIN_CODE`.
2. Reply `I AGREE` to the consent message.
3. Choose a 4–12 digit PIN.
4. Send `upload`, then your PIN, to get a private XML upload link (15 minutes).

There are two import paths:

- **WhatsApp upload link** (`/u/<token>`): choose an *SMS Backup & Restore* XML
  file; the server parses it and queues the work for `worker`.
- **Dashboard link** (`/#t=<token>`): the browser reads the XML locally, keeps
  only M-Pesa messages, and uploads them in batches. Send `dashboard` plus your
  PIN to get this link, or use the link shown after an upload.

Supported WhatsApp text:

| Send | Result |
|---|---|
| `help` | Command list |
| `upload` / `dashboard` | PIN, then a private link |
| `sms <M-Pesa SMS>` | PIN, then add one transaction |
| `summary` / `today` | Today's overview |
| `week` / `weekly` | Last full week vs the week before |
| `month` / `monthly` | Last full calendar month vs the month before |
| `anomalies` / `unusual spending` | Flagged transactions with reasons |
| `set budget food 5000` | Set a monthly food budget |
| `my budgets` / `budgets` | Spending against each budget |
| `alerts` | New budget alerts |
| `ask <question>` | PIN, then a read-only, user-scoped AI answer |
| `pinchange` | PIN, then choose a new PIN |
| `delete` → `DELETE` | PIN, then permanently erase your data |

Anything that is not one of these commands is treated as `ask <text>` and needs
the PIN. The help text lists many natural-language examples; on WhatsApp those
are answered as **text** through the `ask` path. Chart images are generated by
the dashboard's Chart Studio, not sent as images by the bot. AI answers require
`GROQ_API_KEY` and count against `PP_LLM_DAILY_LIMIT` per user per day.

## Web dashboard

Open `https://<PP_DOMAIN>/` with the `#t=<token>` link from the bot. The page
lets you import an XML backup, check stored transaction counts, download your
data as JSON, and delete your account. On this path the browser filters the XML
and uploads only M-Pesa messages. The WhatsApp `/u/<token>` page uploads the
whole XML file to the server; raw SMS text is discarded after parsing either way.

The public API serves `web_dist/` (built in Docker) or a locally built
`web/dist/`. If you edit anything under `web/`, rebuild before restarting `api`.

## Local Python stack (no Docker)

Use a throwaway database for this. Never point local commands at a live DB.

```bash
sudo -u postgres createdb pp_local_test
PP_DB_NAME=pp_local_test PP_DB_HOST=127.0.0.1 \
  .venv/bin/python scripts/migrate.py
```

If your local superuser is not `postgres`, add `PP_DB_SUPERUSER=<role>` to that
command. Run each service in its own terminal; `.env` still supplies passwords,
keys and tokens. The overrides make them use localhost and the throwaway DB.

```bash
# public API: http://127.0.0.1:8000
PP_DB_NAME=pp_local_test PP_DB_HOST=127.0.0.1 PP_DB_ROLE=pp_api \
PP_PUBLIC_BASE_URL=http://127.0.0.1:8000 PP_ALLOWED_HOSTS=localhost,127.0.0.1 \
.venv/bin/python -m uvicorn app.api.public:app_factory --factory \
  --host 127.0.0.1 --port 8000 --no-server-header

# core API: http://127.0.0.1:8001 (the bot calls this one locally)
PP_DB_NAME=pp_local_test PP_DB_HOST=127.0.0.1 PP_DB_ROLE=pp_worker \
PP_PUBLIC_BASE_URL=http://127.0.0.1:8000 \
.venv/bin/python -m uvicorn app.api.internal:app_factory --factory \
  --host 127.0.0.1 --port 8001 --no-server-header

# import worker and scheduled work
PP_DB_NAME=pp_local_test PP_DB_HOST=127.0.0.1 PP_DB_ROLE=pp_worker \
PP_PUBLIC_BASE_URL=http://127.0.0.1:8000 \
.venv/bin/python -m app.worker
```

Health checks:

```bash
curl -fsS -H 'Host: localhost' http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8001/healthz
```

To exercise the core API without WhatsApp, use the internal token from `.env`:

```bash
curl -sS -X POST http://127.0.0.1:8001/internal/inbound \
  -H 'Content-Type: application/json' -H "X-API-Key: $PP_INTERNAL_TOKEN" \
  -d '{"ids":[{"kind":"pn","value":"254700000000"}],"reply_jid":"254700000000@s.whatsapp.net","message_id":"local-test-1","text":"help"}'
```

Use a throwaway number; the first reply will ask for the invite code.

### Link WhatsApp locally

Build the bot once if you have not already:

```bash
(cd whatsapp/bot && npm ci --ignore-scripts && npm run build)
```

Then load `.env` and point the bot at the local core API:

```bash
set -a; . ./.env; set +a
export BOT_API_URL=http://127.0.0.1:8001
export BAILEYS_AUTH_PATH="$PWD/whatsapp/bot/baileys_auth"
export BOT_HEALTH_PORT=9100
(cd whatsapp/bot && npm start)
```

The QR code or pairing code is printed in the terminal. Pairing credentials are
stored in the ignored `whatsapp/bot/baileys_auth/` directory. The health endpoint
`http://127.0.0.1:9100/healthz` returns `503` until the link is complete.

### Sample import check

After importing `data/raw/sms-20261119141547.xml` into one throwaway user:

```bash
sudo -u postgres psql -d pp_local_test \
  -c "SELECT count(*) AS distinct_rows FROM (SELECT DISTINCT user_id, transaction_id FROM app.transactions) t;"
```

The expected value is `3292`.

## Local Streamlit dashboard (testing only)

`dashboard/app.py` exercises the same `src` analysis code without WhatsApp. It
creates/uses a local user and is **not** the multi-user web app. Never expose it
to the internet or run it in Docker. It refuses to run over SSH unless
`PESAPILOT_ALLOW_DASHBOARD_OVER_SSH=1`, which you should not need.

For a remote database, open an SSH tunnel first:

```bash
ssh -L 5432:127.0.0.1:5432 user@your-server
POSTGRES_HOST=127.0.0.1 .venv/bin/streamlit run dashboard/app.py
```

Set `DASHBOARD_PASSWORD` in `.env` if Streamlit is reachable from anywhere
other than localhost. Pages: Dashboard, Smart Insights, Chart Studio, Forecast,
Budgets, Ask AI, Transactions and Anomalies.

## Configuration

`.env` is deliberately limited to variables the code actually reads.
`scripts/gen-secrets.sh` creates it from `.env.example` with mode `600` and
refuses to overwrite an existing file.

| Variable | Purpose |
|---|---|
| `PP_DOMAIN` | Hostname used by Caddy for TLS |
| `PP_PUBLIC_BASE_URL` | Exact public URL used in dashboard/upload links |
| `PP_ALLOWED_HOSTS` | Comma-separated Host headers accepted by `api` |
| `PP_SUPPORT_CONTACT` | Shown in the consent message |
| `PP_DB_NAME`, `PP_DB_HOST`, `PP_DB_PORT`, `PP_DB_SSLMODE` | Host PostgreSQL connection |
| `PP_DB_SUPERUSER`, `PP_DB_SUPERUSER_PASSWORD` | Migration/bootstrap role |
| `PP_API_DB_PASSWORD`, `PP_WORKER_DB_PASSWORD` | Runtime role passwords |
| `PP_CONTEXT_KEY` | 32-byte base64/hex key that signs RLS user context |
| `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` | JID encryption and identity hashing |
| `PP_INTERNAL_TOKEN` | Shared secret between `core`, `worker` clients and `bot` |
| `PP_JOIN_CODE`, `PP_JOIN_CODE_TTL_DAYS` | One-time invite code and lifetime |
| `PP_SIGNUPS_OPEN`, `PP_MAX_USERS`, `PP_CONSENT_VERSION` | Registration policy |
| `PP_MAX_TRANSACTIONS_PER_USER`, `PP_UPLOAD_MAX_BYTES` | Import limits |
| `GROQ_API_KEY` | Enables AI answers; optional |
| `PP_LLM_MODEL`, `PP_LLM_DAILY_LIMIT` | Docker AI model and per-user daily quota |
| `LLM_MODEL_FAST`, `LLM_MODEL_SMART`, `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `LLM_REASONING_EFFORT`, `API_TIMEOUT` | Local Python AI tuning; Docker sets `LLM_MODEL` from `PP_LLM_MODEL` |
| `BAILEYS_AUTH_PATH` | Where the bot stores pairing credentials |
| `BOT_PAIRING_NUMBER` | Optional phone number for pairing-code linking |
| `BOT_API_URL` | Bot → core URL; `http://core:8000` in Docker, `http://127.0.0.1:8001` locally |
| `BOT_OUTBOX_PER_MINUTE`, `BOT_INBOUND_PER_MINUTE` | Bot rate limits |
| `DASHBOARD_PASSWORD`, `DASHBOARD_SESSION_MINUTES` | Local Streamlit protection |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT` | Fallbacks used by `scripts/migrate.py` and bare-metal Python |

Optional runtime settings with working defaults include `PP_DB_SUPERUSER`,
`PP_FANOUT_SECONDS`, `BOT_LOG_LEVEL`, `PP_SESSION_TTL_SECONDS`,
`PP_LINK_TTL_SECONDS`, `PP_UPLOAD_LINK_TTL_SECONDS`, `PP_REQUESTS_PER_MIN`,
`PP_AI_PER_MIN`, `PP_AUTH_FAIL_LIMIT`, `PP_IMPORT_BATCH_LIMIT` and
`PP_WORKER_HEARTBEAT`. Add only what you need to change.

## Troubleshooting

| Symptom | Check |
|---|---|
| `Invalid host` from the web app | Add the hostname to `PP_ALLOWED_HOSTS` |
| `database not reachable` in containers | `PP_DB_HOST=host.docker.internal`; check `listen_addresses` and `pg_hba.conf` |
| Bot never shows a QR/pairing code | `docker compose logs -f bot`; verify `PP_INTERNAL_TOKEN` matches core |
| Bot health is `503` | Normal until WhatsApp linking finishes |
| Upload stays in `running` | `docker compose logs -f worker` |
| AI says questions are unavailable | `GROQ_API_KEY` missing, or daily quota used |
| Migration says the context key mismatch | Restore the original `PP_CONTEXT_KEY`; do not replace it |
| `ask` gives a safety error | The question was rejected by the read-only SQL guard; rephrase without write actions |

## Development checks

```bash
.venv/bin/python -m compileall -q app dashboard src scripts
bash -n scripts/gen-secrets.sh entrypoint_baileys.sh
(cd web && npm run typecheck && npm run build)
(cd whatsapp/bot && npm run typecheck && npm run build)
docker compose config --quiet
docker compose run --rm migrate migrate --status
```
