# PesaPilot-

A private, multi-user M-Pesa assistant that lives in WhatsApp.

Users link their SMS history once, then ask questions in plain language, get summaries, budgets, forecasts, anomaly alerts and charts, and add new transactions by pasting an M-Pesa message with their PIN. Everything runs on a server you own: one PostgreSQL database, Docker Compose, and no third-party database.

- [How it works](#how-it-works)
- [The data rule](#the-data-rule)
- [What users can do](#what-users-can-do)
- [Deploy](#deploy)
- [Operate](#operate)
- [Security model](#security-model)
- [Configuration](#configuration)
- [Local dashboard](#local-dashboard)
- [Project layout](#project-layout)
- [Verification](#verification)
- [Limits worth knowing](#limits-worth-knowing)

## How it works

```mermaid
flowchart LR
    U[User on WhatsApp] -->|messages| B[bot<br/>Baileys, TypeScript]
    B -->|internal token| C[core<br/>FastAPI, pp_worker role]
    C --> D[(PostgreSQL<br/>row level security)]
    W[worker<br/>imports, summaries, alerts] --> D
    W -->|outbox| C
    C -->|outbox claim| B
    U -->|one time upload link| X[caddy, HTTPS]
    X --> A[api<br/>FastAPI, pp_api role]
    A --> D
```

| Service | Role |
| --- | --- |
| `bot` | Holds the WhatsApp session (Baileys). Forwards direct messages to `core`, sends replies, chart images and scheduled messages. Never touches the database. |
| `core` | Private API for the bot. Registration, PIN checks, commands, questions, charts. Not reachable from the internet. |
| `api` | The only public service, behind Caddy. Serves the one-time upload page, the dashboard and its session API. |
| `worker` | Processes uploaded batches, queues weekly and monthly summaries and budget alerts, purges expired data. |
| `migrate` | Creates roles and the schema, seeds secrets. Also runs the `admin` tool. |
| `caddy` | TLS, request size limits, security headers. |

PostgreSQL runs on the host, not in Compose. The three Python services connect with different, least-privilege roles.

## The data rule

Your history gets into the server in exactly one way, once.

1. The user sends `upload` on WhatsApp, enters their PIN, and receives a private single-use link that lasts 15 minutes.
2. They upload their SMS Backup & Restore XML file on that page.
3. When the server has stored every transaction, the account is sealed. From then on there is no upload page, no browser import, and no dashboard import. The database itself refuses to issue another upload token.
4. After that, the only way to add data is on WhatsApp: send your PIN, a dash, then the M-Pesa message.

```
1234-UFMD8OKA9Z Confirmed. Ksh250.00 paid to JAVA HOUSE. on 18/11/26 at 6:15 PM. New M-PESA balance is Ksh1,200.50. Transaction cost, Ksh0.00.
```

Details that matter:

- A wrong PIN saves nothing. Five wrong PINs lock the account for 15 minutes, and each further failure doubles the lock up to 24 hours. A correct PIN is also refused during a lock, so the lock cannot be used to test guesses.
- A `PIN-message` does not unlock other commands. Only the PIN prompt does, for 15 minutes.
- The reply reminds the user to delete the message, because it contains the PIN.
- A failed or empty upload does not seal the account, so the user can request a new link.
- Duplicates are ignored by M-Pesa transaction ID, so a message can never be counted twice.

## What users can do

Everything below is typed in WhatsApp. Anything that is not a command is treated as a question.

| Send | Result |
| --- | --- |
| an invite code | Starts registration. No account exists until a valid code is used. |
| `upload` | One-time upload link (asks for PIN). Replies that uploads are closed once sealed. |
| `1234-<M-Pesa message>` | Adds one transaction. |
| `today` | Today's money in and out. |
| `week`, `month` | Last full week or month compared with the one before. |
| `weekly on` / `weekly off`, `monthly on` / `monthly off` | Automatic summaries on Monday and on the first of the month. |
| `set budget food 5000`, `set budget transport 3000 weekly`, `budgets` | Budget goals and status. Warnings arrive on WhatsApp at the alert threshold and when a budget is passed. |
| `anomalies` | Unusual transactions with the reason for each. |
| `dashboard` | Private link to a web page with a data summary, export and account deletion (asks for PIN). |
| `pin` | Change PIN (asks for PIN). |
| `delete` | Erase the account and all data (asks for PIN, then a typed `DELETE`). |
| `help` | The full list. |
| anything else | A question such as "what did I spend on food last month?", "pie chart of my spending", "forecast the next 14 days", "financial health score". Charts arrive as images. Asks for PIN, then stays unlocked for 15 minutes. |

Free-form questions call the Groq API when `GROQ_API_KEY` is set. Only the question text and computed aggregates are sent, never raw messages. Each user has a daily allowance (`PP_LLM_DAILY_LIMIT`).

## Deploy

### Requirements

- A Linux server with Docker and the Compose plugin.
- PostgreSQL 13 or newer on the host, with the `pgcrypto` extension available (it ships with `postgresql-contrib` or the main package, depending on your distribution).
- A domain name pointing at the server (Caddy gets the certificate automatically).
- A phone number for the bot's WhatsApp account.

### 1. Prepare PostgreSQL

Create the database and let the containers reach it. The containers use `host.docker.internal`, which Compose maps to the host.

```bash
sudo -u postgres createdb "pesapilot-_db"
```

In `postgresql.conf`, make PostgreSQL listen on the Docker bridge address (for example `listen_addresses = 'localhost,172.17.0.1'`), and in `pg_hba.conf` allow the bridge network to connect with passwords:

```
host  pesapilot-_db  all  172.16.0.0/12  scram-sha-256
```

Reload PostgreSQL afterwards. Keep port 5432 closed to the internet.

### 2. Configure

```bash
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
scripts/gen-secrets.sh
```

The script writes `.env` (mode 600) with fresh random secrets and refuses to overwrite an existing file. It prints one command to set the database superuser password to the generated value; run it. Then edit `.env` and set:

- `PP_DOMAIN`, `PP_PUBLIC_BASE_URL` (the same domain with `https://`), `PP_ALLOWED_HOSTS` (the domain)
- `PP_SUPPORT_CONTACT` (shown in the consent message)
- `GROQ_API_KEY` (optional)
- `BOT_PAIRING_NUMBER` (optional: link by pairing code instead of QR)

Back up `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` and `PP_INTERNAL_TOKEN` somewhere safe. Without them users cannot be recognised, sessions cannot be resolved and the bot cannot reach core. The three keys must all be different; the migration and the services refuse to start otherwise.

### 3. Start

```bash
docker compose up -d --build
docker compose logs -f bot
```

`migrate` runs first. It creates the roles, the `app` schema and the invite code, applies `schema/0001_init.sql`, and verifies that the context key in `.env` matches the one stored in the database. The bot prints a QR code (or a pairing code) in its log: in WhatsApp open Linked devices and link it. The session is stored in the `baileys` volume.

### 4. Invite people

```bash
docker compose run --rm migrate admin join-code --uses 1 --days 7 --label "Wanjiku"
```

Share the printed code. It is shown once and stored only as a hash. The bootstrap code from `.env` admits `PP_JOIN_CODE_MAX_USES` people (default 1). The person messages the bot, sends the code, accepts the consent text, chooses a PIN, and sends `upload`.

### Updating

```bash
git pull
docker compose up -d --build
```

There is one schema file, `schema/0001_init.sql`, applied once and recorded with a checksum. Editing it afterwards is refused, not silently ignored. Treat it as frozen once you have users; a later change needs a new, hand-written migration.

## Operate

```bash
docker compose run --rm migrate admin users          # ids, status, counts, no personal data
docker compose run --rm migrate admin codes          # invite codes and their use
docker compose run --rm migrate admin join-code      # mint a code
docker compose run --rm migrate admin revoke-codes   # remove every invite code
docker compose run --rm migrate migrate --status     # applied migration
docker compose logs -f core worker bot
```

Back up PostgreSQL with `pg_dump` and keep the four secrets from `.env` next to the backup, stored separately from the dump. A dump without the keys cannot map WhatsApp numbers back to users.

Data kept and removed automatically (daily purge in the worker):

| Data | Kept |
| --- | --- |
| Raw SMS text | Discarded as soon as each batch is processed. Only parsed fields are stored. |
| Upload links, sessions | Minutes to hours; sessions end after 6 hours at most. |
| Pending registrations | 7 days |
| Audit log | 90 days |
| Finished import records | 30 days |
| Accounts with no activity | 365 days, then deleted |

Users can export or delete everything themselves at any time.

## Security model

The assumption is that any single layer can fail, so each one limits what the next has to trust.

**Identity and access**
- WhatsApp numbers are never stored in the clear. Lookup uses an HMAC (`PP_HMAC_KEY`); the reply address is encrypted with AES-256-GCM and bound to its purpose (`PP_ENCRYPTION_KEY`). Plain-text addresses are rejected.
- Registration needs an invite code, checked and consumed inside the database. Unknown senders get one prompt and create nothing, so junk accounts cannot fill the user table. Wrong codes are throttled per sender.
- PINs are stored as PBKDF2-SHA256 with 600,000 iterations over an HMAC-peppered value, so a leaked database alone cannot be brute forced offline. Trivial PINs (`1234`, `0000` and similar) are refused.
- The pairing between the bot and core is a long random bearer token compared in constant time.

**Data isolation**
- PostgreSQL row level security isolates every user. The database roles `pp_api`, `pp_worker` and `pp_query` are not owners and cannot bypass it; all objects belong to a separate `pp_owner` role that cannot log in.
- A row is visible only when the session carries a user id signed with `PP_CONTEXT_KEY`. A forged or unsigned id sees nothing.
- Security-sensitive operations (registration, PIN attempts, imports, tokens, sessions, deletion) are `SECURITY DEFINER` functions with a pinned `search_path`. The public API cannot read PIN hashes or WhatsApp addresses, cannot write transactions, and cannot touch import state directly.
- Free-form questions are turned into SQL by the model, then checked by a pattern-based allow list (statement type, forbidden keywords, functions and tables), run read-only with a timeout, as a role that can only read two tables, under row level security. Writes, functions, system catalogs and multiple statements are all rejected.

**Network and web**
- Only Caddy publishes ports. `core` and `worker` are not on the edge network and publish nothing; `/internal/*` is blocked at the edge.
- Request bodies are capped (1 MB, 25 MB for the upload route), hosts are allow-listed, rate limits apply per user and per IP, and responses carry CSP, HSTS, frame, referrer and MIME protections.
- Upload links are single-use, expire in 15 minutes, and are stored only as hashes. The uploaded XML is parsed without entity resolution or network access.

**Containers and secrets**
- Services run as a non-root user with all capabilities dropped, a read-only filesystem, `no-new-privileges`, process and memory limits.
- Secrets appear only in `.env`. Logs are scrubbed of tokens, passwords and connection strings.

Residual risks you should know about: WhatsApp access via Baileys is unofficial and the number can be banned; anyone who controls both a user's WhatsApp account and their PIN is that user; and the PIN travels inside a WhatsApp message, which is why the bot asks users to delete it.

## Configuration

All values live in `.env` (see `.env.example`). The ones you will touch:

| Variable | Purpose | Default |
| --- | --- | --- |
| `PP_DOMAIN`, `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` | Public address | required |
| `PP_JOIN_CODE`, `PP_JOIN_CODE_MAX_USES`, `PP_JOIN_CODE_TTL_DAYS` | Bootstrap invite code | generated, 1, 30 |
| `PP_SIGNUPS_OPEN`, `PP_MAX_USERS` | Registration switch and cap | `true`, 500 |
| `PP_MAX_TRANSACTIONS_PER_USER` | Per-account cap | 100000 |
| `PP_UPLOAD_MAX_BYTES` | Upload size (also raise Caddy's 25MB if you change it) | 26214400 |
| `PP_LLM_DAILY_LIMIT` | Questions per user per day | 20 |
| `PP_INBOUND_PER_MIN` | Messages per user per minute at core | 20 |
| `PP_FANOUT_SECONDS` | How often the worker checks summaries and alerts | 300 |
| `GROQ_API_KEY`, `PP_LLM_MODEL` | Optional language model | unset |
| `BOT_PAIRING_NUMBER` | Pair by code instead of QR | unset |

## Local dashboard

A Streamlit dashboard with charts, forecasts, budgets and anomaly pages is included for the operator. It has no data entry, and it is meant for your own machine, not for the server or Docker.

```bash
pip install -r requirements.txt
DASHBOARD_PASSWORD=choose-one DASHBOARD_XML=data/raw/sms.xml streamlit run dashboard/app.py
```

`DASHBOARD_XML` explores an SMS export offline with no database. Alternatively set `DASHBOARD_USER_ID` (from `admin users`) with the `PP_*` values in `.env` and an SSH tunnel to PostgreSQL to look at one account. Without a password it answers only on localhost.

## Project layout

```
app/                 FastAPI services and worker
  api/public.py      upload page, dashboard session API
  api/internal.py    WhatsApp-facing API, registration, PIN, commands
  api/deps.py        auth, limits, middleware
  ingest.py          streaming XML parser and batching
  worker.py          imports, summaries, budget alerts
src/                 parser, analytics, forecasting, anomalies, charts, database layer, crypto
schema/0001_init.sql the single schema file
scripts/             migrate.py, admin.py, gen-secrets.sh
web/                 dashboard page (TypeScript, built into the api image)
whatsapp/bot/        WhatsApp bot (TypeScript, Baileys)
dashboard/           local Streamlit dashboard
```

## Verification

The code was exercised against `sms-20261119141547.xml` (5,573 messages) on PostgreSQL 16.15:

- The import sees 3,527 M-Pesa messages and stores 3,292 transactions; 229 are skipped as non-transactions (balance enquiries, Fuliza notices and similar) and 6 are in-file duplicates. These counts are exact, and `imports` records them correctly.
- Registration, consent, PIN setup, lockout and escalation, one-time upload, sealing, `PIN-message` entry, duplicate handling, weekly and monthly summaries through the outbox, budgets, chart images, account deletion and data export all pass end to end.
- Cross-user isolation, forged-context rejection, role privileges, SQL guard, 40 concurrent queries on a 10-connection pool and 8 concurrent upload attempts (exactly one wins) all pass.
- All eight dashboard pages render against the data without errors.
- TypeScript for the bot and web page compiles; the Python passes `ruff`.

Not covered: a live WhatsApp session (no phone or account was available), a real Docker build and Caddy certificate issuance, PostgreSQL versions other than 16, and calls to the Groq API.

## Limits worth knowing

- A very large account (100,000 transactions) makes charts and forecasts slow; heavy requests are limited to three at a time.
- The bot answers direct chats only; groups are ignored.
- The weekly summary covers the last full Monday to Sunday week and the monthly one the last full calendar month. Each is queued once, as soon as the worker sees the period has closed.
- Prophet forecasting needs enough history; with little data the forecast says so instead of guessing.
