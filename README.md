# PesaPilot

**A private, multi-user M-Pesa assistant on WhatsApp, fed automatically by an Android app.**

A user installs the PesaSync app once, links it with a code from WhatsApp, and from then on only chats on WhatsApp. The app reads M-Pesa messages on the phone and keeps the server up to date. WhatsApp does the talking: plain-language questions, charts, summaries, budgets, forecasts and alerts. Everything runs on a server you own, with one PostgreSQL database and no third-party database.

> "What did I spend on food last month?" → answer + chart, straight in WhatsApp.

---

## Features

- **Nothing to upload**: the PesaSync app imports the M-Pesa inbox once and then sends every new transaction on its own. No backup files, no web upload page.
- **Ask naturally, no AI needed**: "my last 5 spending", "how much did I send to Kelvin", "what is my balance", "compare this month with last month". Typos are forgiven.
- **Charts as images**: more than 40 types, including pie, line, treemap, heatmap, forecast, overview, balance trend, weekday profile, day-of-month profile, category change and M-Pesa fees.
- **Reports**: today, week, month, 90 days, all time, with a nightly 10 PM summary and optional weekly and monthly delivery.
- **Budgets and alerts**: category budgets (weekly or monthly) with WhatsApp warnings.
- **Insights**: financial health score, recurring payments, cash runway, anomalies, forecasts.
- **Private by design**: row-level security per user, encrypted WhatsApp addresses, hashed PINs, hashed device keys that can only add M-Pesa messages.
- **Works fully without AI**: questions, charts, summaries, budgets, forecasts, health score, recurring payments, cash runway and anomaly detection all run on your own server. `GROQ_API_KEY` is optional and only adds free-form wording for questions the built-in engine cannot parse.

## How it works

```mermaid
flowchart LR
    U[User on WhatsApp] -->|messages| B[bot<br/>Baileys, TypeScript]
    B -->|internal token| C[core<br/>FastAPI]
    C --> D[(PostgreSQL<br/>row level security)]
    W[worker<br/>sync, summaries, alerts] --> D
    W -->|outbox| C
    C -->|outbox claim| B
    P[PesaSync app<br/>on the phone] -->|HTTPS, device key| X[nginx]
    X --> A[api<br/>FastAPI]
    A --> D
```

| Service | Role | Local port (bare metal) |
| --- | --- | --- |
| `bot` | Holds the WhatsApp session (Baileys). Forwards direct messages to `core`, sends replies, charts and scheduled messages. Never touches the database. | `9100` (health) |
| `core` | Private API for the bot: registration, PIN checks, commands, questions, charts. Not reachable from the internet. | `8001` |
| `api` | The only public service (behind nginx). Serves the phone sync API, the dashboard and the session API. | `8000` |
| `worker` | Saves the messages the phones sync, queues the 22:00 daily, weekly and monthly summaries and budget alerts, purges expired data. | none |
| `migrate` | Creates roles and schema, seeds secrets. Also runs the `admin` tool. | none |
| `nginx` | Runs on the host, not in Compose. Terminates TLS, limits request size and rate, adds security headers and proxies to `api`. | 80 / 443 |

PostgreSQL runs on the **host**, not in Compose. The Python services connect with different, least-privilege roles.

## Getting your M-Pesa data in

There is one normal way and one fallback. Both sit behind the user's PIN.

1. **The PesaSync app (normal).** The user registers on WhatsApp (invite code, consent, PIN), installs the app, sends `link`, and types the code into the app. The app imports the M-Pesa messages already in the phone, then sends each new one as it arrives. See [PesaSync](#pesasync-automatic-sync-from-the-phone).
2. **Paste a message (fallback, and the only way on an iPhone).** The user pastes the full M-Pesa message in the chat. The bot asks for the PIN once (the unlock lasts for the session), then saves it. The PIN is never typed together with the message.

Until the first messages arrive, the bot answers only greetings, `help`, `link`, `devices`, `dashboard`, `pin`, `delete` and the summary toggles. Every question about money waits, and the bot replies with the three setup steps. Messages that are still being sent are reported as "your phone is still sending".

- A wrong PIN saves nothing. Five wrong PINs lock the account for 15 minutes; each further failure doubles the lock, up to 24 hours. A correct PIN is also refused during a lock, so locks can't be used to test guesses.
- Only the PIN prompt unlocks the session, for 15 minutes. The old `PIN-message` form does not unlock other commands, and its reply reminds the user to delete the message because it contains the PIN.
- Every transaction has its M-Pesa code, and a code that is already stored is skipped, so nothing is counted twice, however often a phone resends.
- The old SMS Backup & Restore XML upload and its web page were removed. Existing data stays.

---

## PesaSync: automatic sync from the phone

PesaSync is a small Android app (its source is a separate project, `PesaSync`) that replaces the manual steps. It watches for messages from `MPESA`, keeps an encrypted local copy, and sends each new transaction to this server. The user registers once and then only chats on WhatsApp.

**Link a phone (once)**

1. On WhatsApp send `link` and enter the PIN. The bot replies with a code such as `K7QD-4MXP-9T`. It works once and expires after 10 minutes.
2. Install PesaSync, allow SMS access, type the code.
3. The app imports the M-Pesa messages already in the inbox and then syncs new ones as they arrive. Messages already stored on the server are skipped, so linking a second phone or relinking never duplicates anything.

**WhatsApp commands**

| Send | Result |
| --- | --- |
| `link` | A one-time code for the app (asks for PIN). Each account may have up to 5 linked phones. |
| `devices` | Linked phones with the time of the last sync and how many new transactions each delivered. |
| `unlink`, `unlink 2`, `unlink all` | Revokes a phone (asks for PIN). The key stops working immediately and anything it still had queued is discarded. |

**How the phone talks to the server**

| Endpoint | Purpose | Authentication |
| --- | --- | --- |
| `POST /v1/device/link` | Exchange the code and a device name for a device key (shown once) | The one-time code |
| `POST /v1/device/messages` | Send up to 100 messages. Replies with how many were accepted and which positions were not M-Pesa transactions | Device key |
| `GET /v1/device/status` | Last sync time and counters | Device key |
| `DELETE /v1/device` | Unlink from the phone | Device key |

Messages are parsed on the server, so the app stays small and a parser fix reaches everyone at once. The API only queues them; the worker saves them, so the API role still cannot write transactions. A message counts only when its sender is `MPESA`.

**Limits**

| Setting | Default | Notes |
| --- | --- | --- |
| `PP_DEVICE_DAILY_MESSAGES` | `20000` | Messages one phone may send per 24 hours. The first sync of a big inbox needs a few thousand. |
| Batch size | 100 messages, 1000 characters each | Enforced by the API. |
| Phones per account | 5 | Checked when a code is issued and when it is redeemed. |
| Link attempts | 8 per 5 minutes per address | Wrong codes are also limited at nginx. |
| Queue depth | 60 open batches per phone | The app retries later. |

**Security of the link**

- The device key is 256 bits of randomness. Only its SHA-256 is stored, so a leaked database cannot be used to impersonate a phone.
- The key can only add M-Pesa messages and read its own sync status. It cannot read transactions, change settings, open the dashboard or reach any other endpoint.
- Link codes are stored as HMACs, are single-use and expire after 10 minutes. Issuing a new code invalidates the previous one.
- The database roles used by the API and worker have no direct access to the device tables; everything goes through functions that check the key or the signed user context.
- A text from `MPESA` can be forged by anyone who can send SMS, so the server cannot prove a message is genuine. The effect is limited to that user's own numbers.

---

## Deploy with Docker

### Requirements

- A Linux server with **Docker** and the **Compose plugin**.
- **PostgreSQL 13+ on the host**, with the `pgcrypto` extension available (bundled with the main package or `postgresql-contrib`).
- A **domain name** pointing at the server, and **nginx** with certbot (or any TLS setup you already use).
- A phone number for the bot's WhatsApp account.

### 1. Prepare PostgreSQL

The containers reach the host database through `host.docker.internal`, which Compose maps for you.

```bash
sudo -u postgres createdb "pesapilot-_db"
```

In `postgresql.conf`, listen on the Docker bridge address:

```conf
listen_addresses = 'localhost,172.17.0.1'
```

In `pg_hba.conf`, allow the bridge network with password auth:

```conf
host  pesapilot-_db  all  172.16.0.0/12  scram-sha-256
```

Then reload PostgreSQL and **keep port 5432 closed to the internet**:

```bash
sudo systemctl reload postgresql
```

### 2. Configure

```bash
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
scripts/gen-secrets.sh
```

The script writes `.env` (mode 600) with fresh random secrets and **refuses to overwrite** an existing file, so never delete `.env` just to re-run it. It prints one command that sets the database superuser password to the generated value; run it.

Then edit `.env`:

| Set | Value |
| --- | --- |
| `PP_PUBLIC_BASE_URL` | your domain with `https://`, e.g. `https://pesa.example.com` |
| `PP_ALLOWED_HOSTS` | the bare domain, e.g. `pesa.example.com` |
| `PP_SUPPORT_CONTACT` | shown in the consent message |
| `GROQ_API_KEY` | optional, enables AI wording |
| `BOT_PAIRING_NUMBER` | optional, link by pairing code instead of QR (digits only, no `+`) |

If a value contains spaces (for example `PP_SUPPORT_CONTACT`), wrap it in double quotes, e.g. `PP_SUPPORT_CONTACT="Moses Amwoma, +254 700 000000"`. Docker and `. ./.env` then both read it correctly; unquoted spaces break the shell form.

> ⚠️ **Back up** `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` and `PP_INTERNAL_TOKEN`. Without them users can't be recognised, sessions can't be resolved and the bot can't reach core. The three keys must all be different; migration and services refuse to start otherwise.

### 3. Start

```bash
docker compose up -d --build
docker compose logs -f bot
```

This starts `migrate`, `api`, `core`, `worker` and `bot`. Then put nginx in front of `api` as described below.

On first start the bot prints a **QR code** (or pairing code) in its log. In WhatsApp open **Linked devices** and link it. The session lives in the `baileys` volume, so it survives restarts.

#### nginx in front of the api

The `api` container publishes on `127.0.0.1:8000` only, so nginx on the host is the single public entry point and the app is never exposed directly.

1. Leave `FORWARDED_ALLOW_IPS` empty in `.env`. The built-in default trusts only the Docker gateway that nginx arrives through. If host port `8000` is taken, set `PP_API_PORT` (for example `8010`) and change `proxy_pass` to match.
2. The repository ships the config as `nginx.conf` in the project root. Open it and set `server_name` to your domain. It limits request size and rate, hides the nginx version, returns 404 for `/internal/`, and overwrites `X-Forwarded-For` with `$remote_addr` (never appended) so clients cannot spoof their address.
3. Enable it and add HTTPS. Certbot rewrites the server block to listen on 443 and redirects port 80:

```bash
sudo cp nginx.conf /etc/nginx/sites-available/pesapilot
sudo ln -s /etc/nginx/sites-available/pesapilot /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d pesapilot.example.com
```

4. Do not add an HSTS header in nginx. The application already sends HSTS together with its CSP, frame, referrer and content-type headers, and a second copy would conflict.
5. Check the whole path:

```bash
curl -fsS -H 'Host: pesapilot.example.com' http://127.0.0.1:8000/healthz
curl -fsS https://pesapilot.example.com/healthz
```

> Never change the api publish to `8000:8000` or set `FORWARDED_ALLOW_IPS=*` while the port is public: anyone could then fake `X-Forwarded-For` and dodge rate limits.

#### Small servers (1–2 GB RAM)

Four services plus PostgreSQL are tight on a small VPS. Keep at least 2 GB of swap, and cap the containers so a spike kills one worker instead of the host OOM killer taking PostgreSQL or nginx with it:

```bash
docker compose -f docker-compose.yml -f docker-compose.lowmem.yml up -d --build
```

The first build installs pandas, Prophet, scikit-learn and the rest, so on one vCPU it can take a while; run it inside `tmux` or `screen` so a dropped SSH session does not interrupt it.

### 4. Invite people

```bash
docker compose run --rm migrate admin join-code --uses 1 --days 7 --label "Wanjiku"
```

Share the printed code (shown once, stored only as a hash). The person messages the bot, sends the code, accepts consent, chooses a PIN, then installs PesaSync and sends `link`.

The bootstrap `PP_JOIN_CODE` from `.env` admits `PP_JOIN_CODE_MAX_USES` people (default 1).

### Private repository

When the repository is private, give the server a read-only deploy key instead of your password:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/pesapilot_deploy -N "" -C "pesapilot-prod"
cat ~/.ssh/pesapilot_deploy.pub
```

Add the printed public key under the repository's **Settings, Deploy keys** with write access left **off**. Then point git at it:

```bash
cat >> ~/.ssh/config <<'EOF2'

Host github-pesapilot
    HostName github.com
    User git
    IdentityFile ~/.ssh/pesapilot_deploy
    IdentitiesOnly yes
EOF2
chmod 600 ~/.ssh/config ~/.ssh/pesapilot_deploy
git remote set-url origin git@github-pesapilot:mosesamwoma/PesaPilot-.git
```

### 5. Update

The schema upgrade is automatic. The version that retired uploads also removes the old import functions from the database and closes any import that was still open. Existing transactions are untouched.

```bash
git pull
docker compose up -d --build
```

`schema/0001_init.sql` is the only schema file. Every statement in it is safe to run again, so when its checksum changes `migrate` re-applies it and records the new checksum (`0001_init.sql: upgraded`). Existing rows are never dropped. Keep new statements idempotent (`IF NOT EXISTS`, `CREATE OR REPLACE`, `ADD COLUMN IF NOT EXISTS`), and back up before changing columns.

---

## Docker command cheat sheet

Save yourself typing by adding an alias for the admin tool:

```bash
alias pp-admin='docker compose run --rm migrate admin'
```

### Lifecycle

| Task | Command |
| --- | --- |
| Start / rebuild everything | `docker compose up -d --build` |
| See what's running | `docker compose ps` |
| Stop (keeps data and WhatsApp session) | `docker compose down` |
| Restart one service | `docker compose restart bot` |
| Rebuild one service | `docker compose up -d --build core` |
| Clean rebuild | `docker compose build --no-cache && docker compose up -d` |

### Logs

| Task | Command |
| --- | --- |
| Follow the key services | `docker compose logs -f core worker bot` |
| Last 100 lines of one service | `docker compose logs --tail=100 api` |
| Bot QR / pairing code | `docker compose logs -f bot` |

### Admin tool

| Task | Command |
| --- | --- |
| List users (ids, status, counts, no personal data) | `pp-admin users` |
| List invite codes and usage | `pp-admin codes` |
| Mint an invite code | `pp-admin join-code --uses 1 --days 7 --label "Name"` |
| Revoke **all** invite codes | `pp-admin revoke-codes` |
| Reset a forgotten PIN (nothing else changes) | `pp-admin reset-pin --user <first 8 characters of the id>` |
| Applied migration status | `docker compose run --rm migrate migrate --status` |

(Without the alias, use `docker compose run --rm migrate admin <command>`.)

### Backup and restore

`scripts/backup.sh` writes a verified, owner-only dump to `~/pesapilot-backups` and keeps the newest 14. It reads the database settings from `.env`, so it needs no extra configuration:

```bash
./scripts/backup.sh
```

To run it every night at 02:30, add this line with `crontab -e` (adjust the path):

```cron
30 2 * * * /home/moses/PesaPilot-/scripts/backup.sh >> /home/moses/pesapilot-backup.log 2>&1
```

Set `PP_BACKUP_DIR`, `PP_BACKUP_KEEP` or `PP_BACKUP_REMOTE` (an `rsync` target such as `user@other-host:/backups/`) in the cron environment to change where copies go. Keep one copy off this server. Store the encryption keys from `.env` **separately** from the dumps, and test a restore once.

By hand, the same thing is:

```bash
sudo -u postgres pg_dump -Fc "pesapilot-_db" > pesapilot-$(date +%F).dump
```

Restore a `.dump` file with `pg_restore` (a plain `.sql.gz` made by an older version of this README works with the `gunzip | psql` commands below):

```bash
sudo -u postgres pg_restore -c --if-exists -d "pesapilot-_db" pesapilot-YYYY-MM-DD.dump
```

Restore on the same PostgreSQL server (the roles already exist):

```bash
sudo -u postgres createdb "pesapilot-_db"
gunzip -c pesapilot-YYYY-MM-DD.sql.gz | sudo -u postgres psql -v ON_ERROR_STOP=1 "dbname=pesapilot-_db"
```

Restore on a **new** server: roles are not part of a database dump, so create them first, with the passwords from your `.env`, then restore and repeat the database-level grants:

```bash
set -a; . ./.env; set +a
sudo -u postgres psql -v ON_ERROR_STOP=1 \
  -c "CREATE ROLE pp_owner NOLOGIN" \
  -c "CREATE ROLE pp_query NOLOGIN" \
  -c "CREATE ROLE pp_api LOGIN PASSWORD '$PP_API_DB_PASSWORD'" \
  -c "CREATE ROLE pp_worker LOGIN PASSWORD '$PP_WORKER_DB_PASSWORD'" \
  -c "GRANT pp_query TO pp_api, pp_worker" \
  -c 'CREATE DATABASE "pesapilot-_db"'
gunzip -c pesapilot-YYYY-MM-DD.sql.gz | sudo -u postgres psql -v ON_ERROR_STOP=1 "dbname=pesapilot-_db"
sudo -u postgres psql -d "pesapilot-_db" \
  -c 'GRANT CONNECT ON DATABASE "pesapilot-_db" TO pp_api, pp_worker' \
  -c 'REVOKE CREATE ON SCHEMA public FROM PUBLIC' \
  -c 'REVOKE TEMPORARY ON DATABASE "pesapilot-_db" FROM PUBLIC'
```

The restored database still needs the **same** `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY` and `PP_HMAC_KEY`. A dump without the keys cannot map WhatsApp numbers back to users. After either restore, `docker compose up -d` reports the migration as already applied.

### Reset the WhatsApp link

If the bot is logged out or you want to link a different number, remove the session volume and restart:

```bash
docker compose down
docker volume ls | grep baileys          # find the exact volume name
docker volume rm <volume-name>
docker compose up -d && docker compose logs -f bot
```

### Retention (daily purge in the worker)

| Data | Kept |
| --- | --- |
| Raw SMS text | Discarded as soon as each batch is processed; only parsed fields are stored |
| Link codes, sessions | Minutes to hours; sessions last 6 hours at most |
| Pending registrations | 7 days |
| Audit log | 90 days |
| Finished sync batches | 7 days |
| Accounts with no activity | 365 days, then deleted |

Users can export or delete everything themselves at any time.

---

## Run without Docker (local development)

Use a **throwaway database** while learning. Requirements: Python 3, PostgreSQL 13+, Node.js 22+, `openssl`.

### 1. Install

```bash
python3 -m venv venv              # skip if venv/ already exists
venv/bin/python -m pip install -r requirements.txt
npm --prefix web install
npm --prefix whatsapp/bot install
bash scripts/gen-secrets.sh       # skip if .env exists; never rerun to "fix" it
```

Set the superuser password to the generated value (secret not printed):

```bash
set -a; . ./.env; set +a
sudo -u postgres psql -v role="${PP_DB_SUPERUSER:-postgres}" -v pw="$PP_DB_SUPERUSER_PASSWORD" <<'SQL'
ALTER USER :"role" PASSWORD :'pw';
SQL
```

### 2. Database and build

```bash
sudo -u postgres dropdb --if-exists pp_local_test
sudo -u postgres createdb pp_local_test

set -a; . ./.env; set +a
export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
venv/bin/python scripts/migrate.py
venv/bin/python scripts/migrate.py --status

npm --prefix web run typecheck && npm --prefix web run build
npm --prefix whatsapp/bot run typecheck && npm --prefix whatsapp/bot run build
```

### 3. Run the four processes

Paste this helper into **every new terminal**:

```bash
pp_local_env() {
  set -a; . ./.env; set +a
  export PP_DB_HOST=127.0.0.1 PP_DB_NAME=pp_local_test
  # Use this machine's LAN IP when you want to tap bot links on your phone.
  # Find it with: ip -4 -o addr show scope global
  export PP_PUBLIC_BASE_URL=http://192.168.8.41:8000
  export PP_ALLOWED_HOSTS=localhost,127.0.0.1,192.168.8.41
}
```

| Terminal | Command |
| --- | --- |
| 1: Public API | `pp_local_env; venv/bin/python -m uvicorn app.api.public:app_factory --factory --host 0.0.0.0 --port 8000 --no-server-header --no-access-log` |
| 2: Core API | `pp_local_env; venv/bin/python -m uvicorn app.api.internal:app_factory --factory --host 127.0.0.1 --port 8001 --no-server-header --no-access-log` |
| 3: Worker | `pp_local_env; venv/bin/python -m app.worker` |
| 4: Bot | `pp_local_env; export BOT_API_URL=http://127.0.0.1:8001 BAILEYS_AUTH_PATH="$PWD/auth"; mkdir -p "$BAILEYS_AUTH_PATH"; npm --prefix whatsapp/bot start` |

Scan the bot's QR in **Linked devices**, or set `BOT_PAIRING_NUMBER` first to pair by code.

Links are sent as their own WhatsApp message, so they are tappable. Your phone must be on the same
network as the LAN IP in `PP_PUBLIC_BASE_URL`; for `127.0.0.1`, links only work on this machine.

### 4. Health checks and invite

```bash
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8001/healthz
curl -fsS http://127.0.0.1:9100/healthz     # OK only after WhatsApp is linked
venv/bin/python -c 'import os,time; p="/tmp/pp-worker-alive"; print("worker-ok" if os.path.exists(p) and time.time()-os.path.getmtime(p)<300 else "worker-down")'

# in a shell with pp_local_env loaded:
venv/bin/python scripts/admin.py users
venv/bin/python scripts/admin.py join-code --uses 1 --days 7 --label local
```

Send the invite code to the bot from WhatsApp, finish registration, then send `link` and type the code into the PesaSync app.

`--no-access-log` matters: dashboard links carry their token in the URL, and access logs would record it.

> Locally, core uses `8001` so it doesn't clash with the public API. In Compose, core listens on `8000` inside its own private network.

---

## Using PesaPilot in WhatsApp

Everything is typed in WhatsApp. Anything that isn't a command is treated as a question.

| Send | Result |
| --- | --- |
| an invite code | Starts registration. No account exists until a valid code is used. |
| `link`, `devices`, `unlink` | Connect, list or remove PesaSync phones. See the PesaSync section. |
| *(paste an M-Pesa message)* | Saves it after the PIN unlock. Several messages pasted together are saved together. `1234-<message>` still works. |
| `today` | Today's money in and out. |
| `week`, `month` | Last full week or month compared with the one before. |
| `daily on/off`, `weekly on/off`, `monthly on/off` | Automatic summaries: every night at 22:00 Nairobi time (on days with no new transactions it sends your latest balance and a nudge to refresh), on Monday, and on the 1st of the month. Daily is on for new accounts; weekly and monthly are off until you turn them on. |
| `set budget food 5000`, `set budget transport 3000 weekly`, `budgets` | Budget goals and status. Warnings at the alert threshold and when passed. |
| `anomalies` | Unusual transactions, with the reason for each. |
| `dashboard` | Private link to a page with a data summary, export and account deletion (asks for PIN). |
| `pin` | Change PIN (asks for PIN). |
| `delete` | Erase account and all data (asks for PIN, then a typed `DELETE`). |
| `help` | The full list. |
| anything else | A question: "what did I spend on food last month?", "pie chart of my spending", "forecast the next 14 days", "financial health score". Charts arrive as images. Asks for PIN, then stays unlocked for 15 minutes. |

### Ask anything

A built-in engine answers plain-English questions from your own data, with no external service and no PIN prompt for these answers (they never leave the server):

| You say | You get |
| --- | --- |
| `who are you`, `hello`, `what can you do` | Introduction and examples |
| `my last transaction`, `last 5 spending`, `latest 3 received` | The most recent matching transactions with date and balance |
| `first transaction` | Your earliest transaction |
| `biggest payments last month`, `smallest 3 payments` | Ranked list |
| `how much did I spend on food this week` | Total, count, average, top categories |
| `how much did I send to Mary` | Total across everyone matching the name, all time |
| `when did I last pay Rocky` | Date and amount of the most recent match |
| `how many transactions this week` | Count and total |
| `average spending per day` | Per-day and per-transaction average |
| `what is my balance` | Latest balance and when it was recorded |
| `fees I paid` | Total M-Pesa charges |
| `compare this month with last month` | Both totals and the percentage change |
| `top 5 places I spend on`, `top categories` | Ranked recipients or categories |
| `which day do I spend the most` | Weekday and busiest day |
| `budget plan`, `where should I invest` | A plan built from your latest 30 days, even without AI |

Periods understood include `today`, `yesterday`, `this week`, `last month`, `last 10 days`, `in October` and `all time`. If a name matches nobody, the bot says so instead of guessing. Anything it cannot parse gets example questions built from your own top category and recipient.

When `GROQ_API_KEY` is set, the same engine answers first and only the leftover free-form questions go to the AI. Only the question text and computed aggregates are sent, **never raw messages**. Each user has a daily allowance (`PP_LLM_DAILY_LIMIT`). `**bold**` in replies is converted to WhatsApp's `*bold*`.

PIN prompts remain for linking a phone, dashboard, charts, forecasts, AI questions, PIN change and deletion.

## Local dashboard

This is a development tool for looking at an SMS export on your own machine. Production users never use it: their data arrives through the PesaSync app.

A Streamlit dashboard (charts, forecasts, budgets, anomalies) for the **operator's own machine only**. It has no data entry. Never run it on the server or in Docker.

```bash
pip install -r requirements.txt

# Offline, from an SMS export, no database
DASHBOARD_PASSWORD=choose-one DASHBOARD_XML=data/raw/sms.xml \
  streamlit run dashboard/app.py --server.address 127.0.0.1

# Or one account from the database (id from `admin users`), via an SSH tunnel to PostgreSQL
DASHBOARD_USER_ID=<id> streamlit run dashboard/app.py --server.address 127.0.0.1
```

One of `DASHBOARD_XML` or `DASHBOARD_USER_ID` is required. Without a password it answers only on localhost; set `DASHBOARD_PASSWORD` before letting anyone else reach it.

---

## Configuration

All values live in `.env` (see `.env.example`).

### Database and secrets

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_DB_HOST`, `PP_DB_PORT`, `PP_DB_NAME` | `127.0.0.1`, `5432`, `pesapilot-_db` | The name contains a hyphen; quote it: `psql "dbname=pesapilot-_db"`. Compose points at `host.docker.internal`. |
| `PP_DB_SUPERUSER`, `PP_DB_SUPERUSER_PASSWORD` | `postgres`, empty | Used only by `migrate` and admin commands. |
| `PP_API_DB_PASSWORD`, `PP_WORKER_DB_PASSWORD` | generated | At least 20 characters each, and different. |
| `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` | generated | 32 random bytes each (base64 or hex), all different. **Never rotate casually.** |
| `PP_INTERNAL_TOKEN` | generated | At least 32 random characters; bot-to-core auth. |

### Access and limits

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_JOIN_CODE`, `PP_JOIN_CODE_MAX_USES`, `PP_JOIN_CODE_TTL_DAYS` | generated, `1`, `30` | Bootstrap invite code (at least 8 characters). |
| `PP_SIGNUPS_OPEN`, `PP_MAX_USERS` | `true`, `500` | Registration switch and cap. |
| `PP_MAX_TRANSACTIONS_PER_USER` | `100000` | Per-account cap. |
| `PP_DEVICE_DAILY_MESSAGES` | `20000` | Messages one PesaSync phone may send per 24 hours. |
| `PP_APP_DOWNLOAD_URL` | empty | Where new users download PesaSync. Shown in the welcome message. |
| `PP_LLM_DAILY_LIMIT` | `20` | Questions per user per day. `0` = no application cap. |
| `PP_AI_PER_MIN` | `20` | AI questions per user per minute. `0` = unlimited. |
| `PP_INBOUND_PER_MIN` | `20` | Messages per user per minute at core. `0` = unlimited. |
| `PP_INBOUND_GLOBAL_PER_MIN` | `1200` | Safety net across all users. `0` = unlimited (not recommended on small servers). |
| `BOT_OUTBOX_PER_MINUTE`, `BOT_INBOUND_PER_MINUTE` | `20`, `10` | Bot-side rate limits. |
| `PP_FANOUT_SECONDS` | `300` | How often the worker checks weekly and monthly summaries and alerts. |
| `PP_DAILY_SUMMARY_HOUR` | `22` | Hour (0-23, Nairobi time) at which the daily summary is queued. The worker checks every 2 seconds, so it goes out at the start of that hour. |

### Public address and bot

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` | required in production | Host guard rejects unknown `Host` headers. `PP_PUBLIC_BASE_URL` must be `https://` with no path; plain `http://` is accepted only for localhost and private addresses. Locally use `localhost,127.0.0.1`. |
| `PP_SUPPORT_CONTACT` | operator text | Shown in the consent message. |
| `BOT_API_URL` | internal core URL | Must be `https`, or `http` on a private host. Locally `http://127.0.0.1:8001`. |
| `BOT_PROXY_URL` | unset | Outbound proxy for the WhatsApp connection: `http://`, `https://` or `socks5://` (for example `socks5://host:1080`). Use when WhatsApp refuses a VPS/datacenter IP with close status 405 and no QR. Only the proxy scheme is logged, never credentials. |
| `BOT_PAIRING_NUMBER` | unset | Pair by code instead of QR; digits only, no `+`. |

The proxy applies only to the bot's WhatsApp traffic; the api, core, worker and nginx are unaffected. The bot also fetches its WhatsApp Web version from `web.whatsapp.com` at startup and logs the version used, falling back to a built-in constant with a clear log line if the fetch fails.

### AI (optional)

| Variable | Default | Notes |
| --- | --- | --- |
| `GROQ_API_KEY` | unset | Without it, everything still works through the built-in engine; only questions it cannot parse get example suggestions instead of an AI answer. With it, **Ask AI** turns plain English into SQL (with automatic self-repair if the first query fails) and answers from your real numbers. Question text and computed summaries, which may include recipient names, are sent to Groq. |
| `LLM_MODEL_FAST`, `LLM_MODEL_SMART` | `openai/gpt-oss-20b`, `openai/gpt-oss-120b` | Fast model for routine answers, larger model for harder ones. Passed through by Compose. |

Set `PP_LLM_DAILY_LIMIT=0`, `PP_AI_PER_MIN=0` and `PP_INBOUND_PER_MIN=0` to remove the application-side question and message caps. Groq's own API quota/rate limits still apply, and heavy requests remain bounded by `PP_HEAVY_CONCURRENCY` (default `3`) so one vCPU is not overwhelmed.

Questions the built-in engine understands (see [Ask anything](#ask-anything)) never reach Groq and do not use the daily allowance.

---

## Security model

Any single layer can fail, so each one limits what the next has to trust.

**Identity and access**
- WhatsApp numbers are never stored in the clear. Lookup uses an HMAC (`PP_HMAC_KEY`); the reply address is encrypted with AES-256-GCM, bound to its purpose (`PP_ENCRYPTION_KEY`).
- Registration needs an invite code, checked and consumed inside the database. Unknown senders get one prompt and create nothing; wrong codes are throttled per sender.
- PINs are PBKDF2-SHA256 (600,000 iterations) over an HMAC-peppered value, so a leaked database alone can't be brute-forced offline. Trivial PINs (`1234`, `0000`…) are refused.
- Bot-to-core auth is a long random bearer token compared in constant time.

**Data isolation**
- PostgreSQL row-level security isolates every user. `pp_api`, `pp_worker` and `pp_query` are not owners and cannot bypass it; objects belong to a separate non-login `pp_owner` role.
- A row is visible only when the session carries a user id signed with `PP_CONTEXT_KEY`. A forged or unsigned id sees nothing.
- Sensitive operations (registration, PIN attempts, device links, tokens, sessions, deletion) are `SECURITY DEFINER` functions with a pinned `search_path`. The public API can't read PIN hashes or WhatsApp addresses, write transactions, or touch import state directly.
- Free-form questions become SQL via the model, then pass a pattern-based allow list, run read-only with a timeout as a role that can read only two tables, under RLS. Writes, functions, system catalogs and multiple statements are rejected.

**Phones**
- PesaSync device keys are random, stored only as hashes, scoped to adding M-Pesa messages and revocable from WhatsApp. Link codes are HMAC-hashed, single-use and short-lived. Device tables are reachable only through database functions.

**Network and web**
- Only nginx publishes public ports; `api` listens on `127.0.0.1`. `core` and `worker` are off the edge network and publish nothing; `/internal/*` is blocked at the edge.
- Request bodies are capped (1 MB), hosts allow-listed, rate limits apply per user and per IP, and responses carry CSP, HSTS, frame, referrer and MIME protections.
- Dashboard links are single-use, short-lived and stored only as hashes. There is no file upload anywhere, so there is no file parser to attack.
- Keep `5432`, `8001` and `9100` private.

**Containers and secrets**
- Services run as non-root with all capabilities dropped, a read-only filesystem, `no-new-privileges`, and process and memory limits.
- Secrets live only in `.env`. Logs are scrubbed of tokens, passwords and connection strings.

**Residual risks:** WhatsApp access via Baileys is unofficial and the number can be banned; anyone who controls both a user's WhatsApp account and PIN *is* that user; and the PIN travels inside a WhatsApp message, which is why the bot asks users to delete it.

## Verification

Tested end to end on PostgreSQL 16 with a real SMS export (5,573 messages, 3,565 of them from `MPESA`), on both a fresh install and an upgrade of an older database. The phone path sent the whole export plus the newest messages in today's format:

| Result | Value |
| --- | --- |
| Messages sent by the phone | 3,570 |
| Transactions stored | 3,297 (3,292 from the export, 5 new) |
| Skipped (balance checks, failures, notices, repeated copies) | 273 |
| Total value of the 3,292 historical transactions | KES 497,619.95 |
| Difference from an independent parse of the same export | none: counts, totals and fees match for every transaction type |
| Sending everything again | 0 new rows |

Messages in the current format, with double spaces in names, a missing space after a full stop, and the "Amount you can transact" and short-link tail, parse correctly for payments, sent money, received money, withdrawals, airtime, paybill, M-Shwari and Pochi. Fuliza notices, statements, failures and balance checks are skipped on purpose.

Also passing end to end: registration, consent, PIN setup, lockout and escalation, phone sync that skips stored transactions, pasted-message entry, duplicates, weekly/monthly summaries via the outbox, budgets, charts, export and deletion; cross-user isolation, forged-context rejection, role privileges, SQL guard, 40 concurrent queries on a 10-connection pool, and 8 concurrent uploads (exactly one wins); all eight dashboard pages; TypeScript compiles; Python passes `ruff`.

**Not covered:** a live WhatsApp session, a real Docker build and certbot certificate issuance, PostgreSQL versions other than 16, and live Groq calls.

## Troubleshooting

| Symptom | Likely cause / fix |
| --- | --- |
| Containers can't reach PostgreSQL | Check `listen_addresses` includes `172.17.0.1`, `pg_hba.conf` allows `172.16.0.0/12`, and PostgreSQL was reloaded. |
| `migrate` exits with a key error | The three keys in `.env` must be different, and the context key must match the one stored in the database. |
| Migration complains about drift | `0001_init.sql` was edited after being applied. Restore it, or use a fresh database. |
| `gen-secrets.sh` refuses to run | `.env` already exists. This is intentional; edit it by hand. |
| No QR code in the bot log | Run `docker compose logs -f bot`; if the session is stale, [reset the WhatsApp link](#reset-the-whatsapp-link). |
| Bot `/healthz` fails (bare metal) | WhatsApp isn't linked yet. |
| Requests rejected with a host error | `PP_ALLOWED_HOSTS` doesn't include the host you're using. |
| HTTPS certificate not issued | The domain must resolve to the server, with ports 80 and 443 open, before running certbot. |
| `psql` fails on `pesapilot-_db` | Quote the name: `psql "dbname=pesapilot-_db"`. |
| Users unrecognised after editing `.env` | A key or token was rotated. Restore the originals. |
| No AI wording in replies | `GROQ_API_KEY` unset, or the user hit `PP_LLM_DAILY_LIMIT`. |

## Limits worth knowing

- Categories come from the recipient and message wording. Payments to a till or Buy Goods number with no recognisable wording go to **merchants**, payments to phone numbers go to **personal**, and only what fits nothing else is **other**.
- Forgotten PIN: an administrator runs `pp-admin reset-pin`. The user is then asked for a new PIN on WhatsApp. There is no self-service reset on purpose, because a PIN that anyone with the phone could reset would protect nothing.
- Monitoring: point an uptime checker (for example UptimeRobot) at `https://your-domain/healthz`. It only proves the API is up. The bot's WhatsApp connection is visible in `docker compose logs bot`.
- A very large account (100,000 transactions) makes charts and forecasts slow; heavy requests are limited to three at a time.
- The bot answers direct chats only; groups are ignored.
- The weekly summary covers the last full Monday–Sunday week, the monthly one the last full calendar month. Each is queued once, as soon as the worker sees the period has closed.
- Prophet forecasting needs enough history; with little data the forecast says so instead of guessing.
