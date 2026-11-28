# PesaPilot-

PesaPilot- is the multi-user edition of [PesaPilot](https://github.com/mosesamwoma/PesaPilot), an AI financial assistant for M-Pesa users in Kenya. People chat with one shared WhatsApp number, import their M-Pesa SMS history through a private web page, and ask questions in plain language. Every user's data is isolated by PostgreSQL row-level security, not just by application code.

## Features

Everything the single-user PesaPilot does, per user:

- **Ask anything** in plain English: AI-written, read-only SQL answers questions such as "how much did I spend on food last month?"
- **Charts** on request: pie, bar, line, area, heatmap, histogram, box, violin and more, sent as images in WhatsApp.
- **Spending forecasts** (7 or 30 days) with trend and risk level, powered by Prophet.
- **Anomaly detection** that learns each user's own normal spending per category.
- **Budgets** per category, weekly or monthly, with alerts at the threshold and when exceeded.
- **Summaries**: today, weekly, monthly and any custom period.
- **Web dashboard** (Streamlit) with metrics, trends, heatmap, transactions, forecast, budgets, anomalies and Ask AI.
- **Add data** by uploading an SMS backup (read in the browser) or by pasting a single M-Pesa SMS into the chat.

New in the multi-user edition:

- Consent-first onboarding, per-user accounts, and `delete my data` at any time.
- Private, single-use links for the upload page and the dashboard (no passwords).
- Opt-in scheduled summaries (`daily on`, `weekly on`, `monthly on`), sent with random delays so the bot never sends bursts.
- Per-user daily limit on AI-powered answers, and global limits on sign-ups and imports.

## How it works

```
 Browser upload page ──┐                          ┌── WhatsApp users
 Streamlit dashboard ──┤ HTTPS (Caddy)            │
                       ▼                          ▼
              upload API / dashboard         Baileys bot (one shared number)
              (role pp_api)                          │ private network, bearer token
                       │                             ▼
                       │                    core API (role pp_worker, keys, Groq)
                       │                             │
                       └──────────────┬──────────────┘
                                      ▼
                         PostgreSQL (row-level security)  ◄── worker (imports, summaries, alerts)
```

| Service | Role | Holds | Reachable from |
|---|---|---|---|
| `upload` | `pp_api` | its DB password and context key only | internet via Caddy |
| `dashboard` | `pp_api` | same, plus the Groq key | internet via Caddy (`/dashboard`) |
| `core` | `pp_worker` | DB password, encryption and HMAC keys, API token, Groq key | the bot only |
| `worker` | `pp_worker` | DB password, Groq key | nothing (no listener) |
| `bot` | none | API token | WhatsApp, `core` |
| `caddy` | none | TLS certificates | internet |

All services run from one image (`Dockerfile`) and start through `entrypoint_baileys.sh <role>`.

### Import flow

1. The user sends `upload`. The bot replies with a link: `https://your-domain/u#t=<token>`. The token lives in the URL fragment, so it never reaches server logs or link-preview fetchers.
2. The page exchanges it once for a session held in memory. It stays valid while the upload is active (30 minutes idle, 6 hours at most).
3. The browser streams the SMS backup XML and keeps only inbound M-Pesa messages (about 25% of a typical file). Nothing else leaves the device.
4. Messages are uploaded in batches of up to 500. The worker claims batches with `FOR UPDATE SKIP LOCKED`, re-parses every message on the server (the browser is never trusted), and merges rows with `ON CONFLICT`. Raw SMS text is discarded as soon as a batch is processed.
5. The bot confirms in WhatsApp: "Import finished: N new transactions added."

On a real 5,562-message export this stores 3,290 transactions in about a second.

## Repository layout

```
src/         Python core: database layer, parser, analyzer, charts, forecasting, anomalies,
             budgets, Groq client, message pipeline, imports, scheduler, worker
whatsapp/    whatsapp_api.py (bot-facing API) and the Baileys bot (whatsapp_bot.ts and modules)
dashboard/   app.py (Streamlit), upload_api.py (upload API) and upload/ (the upload page in TypeScript)
schema/      init_db.sql: tables, views, analytics functions, row-level security, grants
scripts/     generate_secrets.sh, setup_db.sh, prepare_dirs.sh
assets/      screenshots
data/        data/raw and data/processed (git-ignored contents)
sessions/    the bot's WhatsApp login (git-ignored contents)
```

## Quick start (single server)

Requirements: a Linux server with Docker and the Compose plugin, PostgreSQL 15 or newer on the same machine, a domain pointing at the server, and ports 80 and 443 open.

```bash
sudo apt install -y docker.io docker-compose-v2 postgresql git
sudo usermod -aG docker "$USER" && newgrp docker

git clone https://github.com/mosesamwoma/PesaPilot-.git && cd PesaPilot-
scripts/generate_secrets.sh
nano .env                      # set GROQ_API_KEY, PP_DOMAIN, PP_PUBLIC_BASE_URL, PP_ALLOWED_HOSTS, PP_SUPPORT_CONTACT
scripts/setup_db.sh            # roles, database, schema, context key
scripts/prepare_dirs.sh        # ./sessions owned by the container user
```

Let the containers reach PostgreSQL through the Docker bridge (`setup_db.sh` prints these lines too):

```bash
# postgresql.conf
listen_addresses = 'localhost,172.17.0.1'
# pg_hba.conf  (use your POSTGRES_DB)
host  pesapilot_multi  pp_api,pp_worker  172.16.0.0/12  scram-sha-256
```

```bash
sudo systemctl restart postgresql
sudo ufw allow from 172.16.0.0/12 to any port 5432 proto tcp   # only if ufw is active
sudo ufw allow 80,443/tcp && sudo ufw allow 443/udp

docker compose up -d --build
docker compose logs -f bot
```

Link the bot's WhatsApp number when the QR code appears (WhatsApp, Linked devices), or set `WHATSAPP_USE_PAIRING_CODE=true` and `BOT_PAIRING_NUMBER` for a pairing code. Use a dedicated number, not your personal one.

Use a database name different from the single-user PesaPilot (the default is `pesapilot_multi`) if both live on the same PostgreSQL server.

## Using it

Message the bot and reply `AGREE`. Then:

| Say | Result |
|---|---|
| `upload` | Private link to import an SMS backup (15 minutes, single use) |
| *(paste an M-Pesa SMS)* | Adds that one transaction |
| `dashboard` | Private link to the web dashboard |
| `summary`, `today`, `weekly summary`, `monthly summary`, `summary 90 days` | Period summaries |
| `pie chart of spending by category`, `bar chart top 5 recipients`, `heatmap` | Charts |
| `forecast`, `forecast 30 days` | Spending prediction |
| `anomalies` | Unusual transactions |
| `set budget food 5000`, `set budget transport 3000 weekly`, `my budgets` | Budgets |
| `daily on`, `weekly on`, `monthly on` (or `off`) | Scheduled summaries |
| `help` | Full command list |
| `delete my data` then `CONFIRM DELETE` | Erase everything |

Export the SMS backup on Android with the *SMS Backup & Restore* app (XML format). iPhone users can paste individual messages.

## Configuration

`.env.example` documents every variable. The services refuse to start with missing, weak or placeholder secrets.

| Variable | Purpose |
|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | Database owner and name. Used by `setup_db.sh` only |
| `PP_API_DB_PASSWORD`, `PP_WORKER_DB_PASSWORD` | Passwords of the two runtime roles |
| `PP_CONTEXT_KEY` | Signs the per-user database context (row-level security) |
| `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` | Encrypt and hash WhatsApp identities |
| `API_TOKEN` | Shared secret between the bot and the core API |
| `GROQ_API_KEY`, `LLM_*` | AI provider and models |
| `AI_DAILY_LIMIT` | AI-powered answers per user per day (default 60) |
| `PP_DOMAIN`, `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` | Your public address |
| `PP_MAX_USERS`, `PP_SIGNUPS_OPEN` | Membership caps |
| `DAILY/WEEKLY/MONTHLY_SUMMARY_*`, `SUMMARY_JITTER_MINUTES` | Summary schedule (Africa/Nairobi) |
| `BOT_OUTBOX_PER_MINUTE`, `BOT_INBOUND_PER_MINUTE` | Sending pace and flood limit |

## Security

What the code does, and what it does not.

**Tenant isolation**
- Every tenant table has `user_id` and row-level security. Runtime roles are not superusers, own no tables, cannot bypass RLS and cannot create or drop objects.
- The per-user context is **signed**: services set `app.user_id` together with an HMAC of it, and the database only honours the id if the signature verifies against a key stored in a table the runtime roles cannot read. A forged id, even from injected SQL, returns zero rows.
- AI-written SQL is checked by a strict guard (single read-only `SELECT`/`WITH`, function allowlist, no catalogs), then runs in a read-only transaction under a dedicated `pp_query` role that can read only the user's analytics tables and view.
- Pre-login lookups (identity, link exchange, session lookup) are `SECURITY DEFINER` functions with a fixed `search_path`.

**Authentication**
- Links and sessions are 256-bit random tokens; only SHA-256 hashes are stored. Links are single-use, expire in 15 minutes, and are bound to a purpose (`upload` or `dashboard`).
- The bot talks to the core API with a bearer token compared in constant time, with failed-attempt limiting.

**Data minimisation**
- Raw SMS text is not retained: it sits in a queue row only until the batch is processed. Counterparty phone numbers are stored masked (`0712***678`).
- Users' WhatsApp addresses are encrypted with AES-256-GCM; identities are looked up by HMAC.
- Transactions are not encrypted at the application layer (aggregates must run in SQL). Use full-disk encryption on the server and encrypt backups.

**Web and infrastructure**
- Strict CSP, HSTS, `nosniff`, `no-referrer`, no CORS, no API docs endpoints, host allowlist, request-size limits and rate limits.
- Containers run as non-root with a read-only filesystem, all capabilities dropped and `no-new-privileges`. Python dependencies are hash-pinned and installed with `--require-hashes`; Node installs use a lockfile and `--ignore-scripts`.

**Residual risks**
- WhatsApp may ban a number that uses an unofficial library. Keep sending paced and opt-in, and keep a spare number.
- Rate limiters are in memory per process; run one replica of each web service.
- If `PP_ENCRYPTION_KEY` or `PP_HMAC_KEY` leak, identities become recoverable. Rotation is manual and disruptive.
- Root on the host defeats everything. Keep the host patched, SSH key-only, firewall on.

## Data protection

This is an engineering summary, not legal advice. Before opening to the public, have a Kenyan data-protection lawyer review it against the Data Protection Act, 2019, and check whether you must register with the Office of the Data Protection Commissioner.

| Data | Why | Retention |
|---|---|---|
| WhatsApp identity (hash) and address (encrypted) | Recognise the user, send replies | Until deletion |
| Consent version and time | Proof of consent | Until deletion |
| Parsed transactions and budgets | Answer questions | Until deletion |
| Queued messages | Deliver notifications | Sent rows purged after 7 days |
| Raw SMS text | Parsing | Discarded when the batch finishes |
| Audit events (no content) | Security | 90 days |

Automatic clean-up: unconsented sign-ups after 7 days, accounts unused for 365 days, abandoned imports after 2 hours.

Users can export their data from the upload page and erase everything with `delete my data`. The consent message tells users that their questions, and short summaries of their own figures needed to answer them, are sent to Groq. Set `PP_SUPPORT_CONTACT` to a monitored address, and change `PP_CONSENT_VERSION` whenever your privacy notice changes materially.

## Operations

**Update**
```bash
git pull && scripts/setup_db.sh && docker compose up -d --build
```
`schema/init_db.sql` is idempotent; `setup_db.sh` applies it every time.

**Back up**
```bash
sudo -u postgres pg_dump -Fc pesapilot_multi > data/backup-$(date +%F).dump   # encrypt before it leaves the server
```
Also back up `.env` (especially the three keys) and `./sessions` (the WhatsApp login).

**Rotate secrets**: change `API_TOKEN` in `.env` and `docker compose up -d core bot`. For database passwords, change them in `.env`, run `scripts/setup_db.sh`, then `docker compose up -d`. The three keys cannot be rotated in place.

**Scale imports**: `docker compose up -d --scale worker=3`. **Close sign-ups**: `PP_SIGNUPS_OPEN=false`, then `docker compose up -d core`.

**If WhatsApp bans the number**: `docker compose stop bot`, register a new dedicated number, clear `./sessions`, start the bot and link the new number. User data is unaffected.

**Remote deploy from your laptop**: `DEPLOY_HOST=user@server ./redeploy.sh` syncs the code (not `.env`, sessions or data) and rebuilds.

## Local development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
npm ci --ignore-scripts
npm run typecheck && npm run build
npm --prefix web ci --ignore-scripts
npm --prefix web run typecheck && npm --prefix web run build
```
The root and `web/` directories are separate npm packages: the root builds the WhatsApp bot, while `web/` builds the browser upload page. The root `requirements.txt` pins direct Python dependencies but is not a hash-locked requirements file; the server's hash-locked dependencies are in `server/requirements.txt`.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| A container exits with "Database connection failed" | `setup_db.sh` not run, PostgreSQL not listening on the Docker bridge, `pg_hba.conf` missing the `172.16.0.0/12` line, or the firewall blocks port 5432 |
| Queries return nothing for everyone | `PP_CONTEXT_KEY` in `.env` differs from the one stored by `setup_db.sh`; re-run `scripts/setup_db.sh` |
| Bot shows `status 401` or `428` loops | Session expired or logged out: clear `./sessions` and link again |
| Links open but say "invalid or expired" | Link already used, older than 15 minutes, or opened on the wrong page (dashboard links only work on the dashboard) |
| Dashboard blank behind Caddy | Check `docker compose logs dashboard`; the app is served under `/dashboard` |