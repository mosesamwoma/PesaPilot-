# PesaPilot

AI-powered M-Pesa financial assistant for Kenya. PesaPilot can parse M-Pesa SMS transaction history,
store transactions in PostgreSQL, summarize spending, answer natural-language financial questions,
and run through WhatsApp.

This repository contains two deployments:

- **Multi-user Docker deployment** — the supported shared-WhatsApp installation, with consent,
  private browser imports, PostgreSQL row-level security, a FastAPI server, worker, and Baileys bot.
- **Original local PesaPilot stack** — the Streamlit dashboard, Groq analysis modules, raw SMS parser,
  FastAPI/WhatsApp API, and both Baileys and whatsapp-web.js bot modes.

---

## Features

- Dashboard with spending overview, category breakdown, merchant totals, heatmap, histogram, and AI insights
- 7/30-day Prophet spending forecasts
- Natural-language questions converted into guarded SQL
- Budget plans, investment guidance, anomalies, and transaction fee tracking
- WhatsApp summaries, charts, budgets, advice, and manual SMS entry
- Multi-user consent, private SMS import links, sessions, and account deletion
- Per-user PostgreSQL transactions and row-level security
- Daily, weekly, and monthly summaries
- Docker and Podman deployment options

---

## Prerequisites

- Python 3.12+
- Node.js 22+
- PostgreSQL 13+
- Docker + Docker Compose for the container deployment
- Podman + podman-compose for the optional Podman deployment
- A [Groq](https://console.groq.com) API key
- A spare WhatsApp-capable phone number
- For SMS import: the **SMS Backup & Restore** Android app

Puppeteer browser downloads are disabled in the repository configuration. The Baileys bot does not
need Chromium. The optional whatsapp-web.js bot requires Chromium, Chrome, Brave, or another supported
browser.

---

# Part 1: Local Original PesaPilot

This section runs the original dashboard and WhatsApp stack directly on the host.

## 1. Install dependencies

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
npm install
```

Puppeteer browser downloads are disabled during `npm install`. Install an available Chromium-based
browser only if you use the whatsapp-web.js mode.

## 2. Configure the environment

Generate a local environment template with placeholders:

```bash
scripts/gen-secrets.sh
```

Open `.env` and set at least:

```text
POSTGRES_USER=pesapilot
POSTGRES_PASSWORD=...
POSTGRES_DB=pesapilot
POSTGRES_HOST=auto
POSTGRES_PORT=5432

GROQ_API_KEY=...
WHATSAPP_MAIN_NUMBER=254712345678
WHATSAPP_PIN=...
API_TOKEN=...
```

Never commit `.env`.

Important variables:

| Variable | Purpose |
|---|---|
| `POSTGRES_HOST` | `auto`, or an explicit PostgreSQL host/IP |
| `POSTGRES_PORT` | PostgreSQL port, default `5432` |
| `POSTGRES_USER` / `PASSWORD` / `DB` | PostgreSQL role and database |
| `GROQ_API_KEY` | Groq API access |
| `WHATSAPP_MAIN_NUMBER` | The number used to text the bot, with country code and no `+` |
| `WHATSAPP_PIN` | Secret used for manual SMS entries |
| `API_TOKEN` | Shared bearer token for API requests |
| `DASHBOARD_PASSWORD` | Optional Streamlit login password |
| `WEEKLY_SUMMARY_CRON` | Africa/Nairobi weekly cron expression or `off` |
| `MONTHLY_SUMMARY_CRON` | Africa/Nairobi monthly cron expression or `off` |
| `LLM_MODEL_FAST` | Fast Groq model |
| `LLM_MODEL_SMART` | SQL and analysis Groq model |
| `WHATSAPP_USE_PAIRING_CODE` | Use pairing code instead of QR login |

## 3. Create PostgreSQL

Run the standalone PostgreSQL setup:

```bash
scripts/setup_db.sh
```

The script creates the role/database and applies the repository migration.

To apply a schema manually:

```bash
psql -U postgres -d pesapilot -f schema/0001_init.sql
```

PostgreSQL is not started inside the original dashboard container setup. Set `POSTGRES_HOST=auto`
to let the application detect Docker, Podman, or a bare-metal host.

## 4. Get and parse raw SMS data

Install **SMS Backup & Restore** on Android:

1. Open the app and choose **Back Up**.
2. Back up **SMS only**.
3. Transfer the XML backup to this computer.
4. Place it in `data/raw/`.

Parse and load the XML into PostgreSQL:

```bash
python -c "from src.analyzer import MpesaAnalyzer; count = MpesaAnalyzer().load_transactions('data/raw/your-sms-backup.xml', 'data/processed/mpesa_transactions.csv'); print(f'Loaded {count} transactions')"
```

This saves a processed CSV under `data/processed/` and upserts transactions into PostgreSQL.
The import is safe to repeat. Transactions are deduplicated by transaction ID.

Parser behavior includes:

- M-Pesa inbox messages starting with valid transaction codes
- Credits, debits, withdrawals, airtime, payments, reversals, deposits, and transfers
- Separate M-Pesa transaction fees
- Merchant/category extraction
- Masked phone numbers for personal transactions
- Filtering of balance checks, promotions, failed transactions, and Fuliza duplicate loan entries

Check a database connection directly:

```bash
python -c "from src.database import PostgresDB; PostgresDB().close(); print('Database ready')"
```

## 5. Run the Streamlit dashboard

```bash
streamlit run dashboard/app.py
```

Open `http://localhost:8501`.

The dashboard provides:

- Spending overview and period selection
- Daily trend, category breakdown, merchant totals, heatmap, and histogram
- 7/30-day Prophet forecasts
- Ask-AI natural-language questions
- Budget plans and status
- Anomaly detection
- Searchable and filterable transactions
- AI investment guidance

The dashboard reads PostgreSQL directly and does not require the FastAPI or WhatsApp bot processes.

## 6. Run the FastAPI server

Start the original PesaPilot API:

```bash
npm run api
```

The API listens on `127.0.0.1:8000`.

Health endpoint:

```bash
curl http://127.0.0.1:8000/health
```

The API requires `API_TOKEN`. The dashboard and bot send `Authorization: Bearer <API_TOKEN>`.

## 7. Run the WhatsApp bot

### Option A: Baileys — recommended

Baileys is lighter and works locally or in Docker.

Start the API in terminal 1:

```bash
npm run api
```

Start the Baileys bot in terminal 2:

```bash
npm run dev
```

Scan the QR code in WhatsApp → **Linked Devices**.

Session data persists under `.baileys_auth/`.

To use a pairing code:

```bash
WHATSAPP_USE_PAIRING_CODE=true npm run dev
```

Build and run the compiled bot:

```bash
npm run build
npm start
```

### Option B: whatsapp-web.js

Use this mode for local browser testing only.

Start the API:

```bash
npm run api
```

Start the whatsapp-web.js bot:

```bash
npm run dev:wwebjs
```

Scan the QR code from a linked WhatsApp device.

Session data persists under `.wwebjs_auth/`.

Build scripts for the original Node entry:

```bash
npm run typecheck
npm run build
npm run start:wwebjs
```

Puppeteer can detect Chromium, Chrome, Brave, Helium, Edge, Vivaldi, Thorium, and Opera.
Set a preferred browser:

```bash
BROWSER_PREFERENCE=brave,chromium npm run dev:wwebjs
```

Or set an explicit executable:

```bash
PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium npm run dev:wwebjs
```

---

# Part 2: Multi-user Docker deployment

The Docker deployment is the production-style shared WhatsApp installation.
It includes separate public API, internal core API, worker, PostgreSQL roles, and per-user row-level security.

Generate secrets:

```bash
scripts/gen-secrets.sh
```

Set these values in `.env`:

```text
PP_DOMAIN=pesapilot.example.com
PP_PUBLIC_BASE_URL=https://pesapilot.example.com
PP_ALLOWED_HOSTS=pesapilot.example.com
PP_SUPPORT_CONTACT=your-support-address
GROQ_API_KEY=...
BOT_PAIRING_NUMBER=254712345678
```

Start all services:

```bash
docker compose up -d --build
docker compose logs -f
```

Services:

| Service | Purpose |
|---|---|
| `db` | PostgreSQL 17 |
| `migrate` | Applies `schema/0001_init.sql` |
| `api` | Public session and SMS import API |
| `core` | Internal API used by the bot |
| `worker` | Processes imports, budgets, and summaries |
| `bot` | Shared Baileys WhatsApp bot |
| `caddy` | Automatic HTTPS reverse proxy |

Health checks:

```bash
docker compose ps
docker compose logs --tail=100 api core worker bot
curl http://127.0.0.1/healthz
```

Stop and remove containers:

```bash
docker compose down
docker compose down -v
```

## Test the multi-user bot

1. Start the stack and inspect the bot logs:

   ```bash
   docker compose logs -f bot
   ```

2. Link the bot WhatsApp account through the QR or pairing code shown in the logs.
3. Send the bot a message from a separate WhatsApp account.
4. Reply `AGREE` to consent.
5. Send `help` or `upload`.
6. Open the private upload link on a phone or computer.
7. Export SMS from SMS Backup & Restore and upload the XML backup.
8. Wait for import completion.
9. Test `summary`, `categories`, `top`, `recent`, `balance`, and `budgets`.

The bot is designed for a shared WhatsApp number, but each WhatsApp sender is mapped to its own
PostgreSQL user. SMS and transaction data remain isolated through row-level security.

---

# Podman

The original Podman setup uses the whatsapp-web.js browser bot and requires PostgreSQL to be
available on the host.

Prepare directories:

```bash
scripts/prepare_dirs.sh
```

Start it:

```bash
podman compose -f podman/compose.yml up -d --build
podman compose -f podman/compose.yml logs -f pesapilot
```

or:

```bash
podman-compose -f podman/compose.yml up -d --build
```

The Podman container stores browser session data under `sessions-local/` and data under `data/`.

Stop it:

```bash
podman compose -f podman/compose.yml down
```

---

# Testing

Test the dashboard with browser access and real SMS data first.

Check that:

- SMS with no M-Pesa transaction code are rejected
- Reversed transactions are categorized correctly
- Fuliza entries are not double-counted
- Duplicate transaction IDs do not create duplicate rows
- M-Pesa fees are stored separately
- Personal phone-number recipients are masked and categorized as personal
- AI-generated SQL is read-only and limited to the configured query timeout
- The correct API token is required outside loopback
- The WhatsApp bot can reconnect after a restart
- The original dashboard and multi-user deployment remain separate in testing

Type-check the original and multi-user TypeScript code:

```bash
npm run typecheck
cd web && npm ci --ignore-scripts && npm run typecheck && npm run build
cd whatsapp/bot && npm ci --ignore-scripts && npm run typecheck
```

Compile the server Python files:

```bash
python -m compileall -q server src whatsapp dashboard
```

---

# Security

- Keep `.env`, API secrets, encryption keys, database passwords, and WhatsApp sessions private
- Back up `PP_ENCRYPTION_KEY` and `PP_HMAC_KEY`
- Use HTTPS for public deployments
- Do not expose PostgreSQL or internal APIs directly to the internet
- Never commit raw SMS XML or the `data/processed/` transaction CSV
- Review `Caddyfile`, `.env.example`, `docker-compose.yml`, and `podman/compose.yml`
