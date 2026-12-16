# PesaPilot

**Your M-Pesa, understood.** PesaPilot turns the M-Pesa messages on your phone into answers, charts, budgets, forecasts and alerts. Ask "how much did I spend on food last month?" or "which payments were free?" and get a straight answer from your own numbers.

It comes in two parts that share one parser:

- **A private dashboard on your computer.** The PesaSync Android app exports your M-Pesa messages to a CSV file. You copy that file into `data/raw` and the Streamlit dashboard reads it. Nothing is uploaded, no server, no account.
- **An optional WhatsApp assistant on a server you own.** The same app can also send new transactions to your server as they happen, and you chat with PesaPilot on WhatsApp.

Both understand money received, money paid, the "Congratulations!" receipts, withdrawals, airtime, paybill and till payments, and the transaction cost on every one of them.

---

## What you get

- **Answers in plain English.** "My last 5 payments", "who sent me the most money", "what did I pay on 4th December", "money in vs money out this month", "my highest balance", "transactions above 1000", "how much did I send to Mary". Typos are forgiven and a name that matches nobody is reported instead of guessed.
- **Fees, free or charged.** Every transaction states its cost. See total fees, how many payments were free, what withdrawals cost, your biggest charges, and who costs you most in fees.
- **Fix any category yourself.** Till payments often land in one big Merchants group. Say `categorize Adan as food` and every payment to Adan moves, in every chart, budget and answer, including future payments. Invent your own categories too (`categorize Kamau as church`). Undo with `uncategorize Adan`, review with `category rules`.
- **Fuliza, tracked properly.** Fuliza top-ups and repayments are recognised, kept out of your spending and income, and their access fees count as a cost. Ask `did I use Fuliza` or `how much do I owe on Fuliza`. Amounts are estimated from the messages on your phone; dial `*234#` for the exact balance.
- **Reversals are not income.** A reversed payment that comes back to you is listed as a refund, so your income and spending totals stay honest.
- **More than 40 chart types**, including category pies, trends, heatmaps, calendar, balance over time, weekday and hour patterns, cash flow, forecast and a financial health scorecard.
- **Budgets and alerts** per category, weekly or monthly.
- **Forecasts** with Prophet plus a statistical model, and an honest confidence level when history is short.
- **Anomalies, recurring payments, cash runway and a health score.**
- **Works without AI.** The built-in engine answers the everyday questions on your own machine. A `GROQ_API_KEY` is optional and only handles open-ended questions such as "is my spending healthy?".

---

## Quick start: the dashboard on your computer

You need Python 3.11 or newer and the PesaSync app on your Android phone.

1. **On the phone**, open PesaSync, allow SMS access, and tap **Export all M-Pesa messages (CSV)**. Save the file, for example to Downloads.
2. **Copy the file** to your computer and put it in `data/raw`. You can add more files later; the same transaction found in two files is counted once.
3. **Run the dashboard:**

```bash
pip install -r requirements.txt
DASHBOARD_PASSWORD=choose-a-password streamlit run dashboard/app.py --server.address 127.0.0.1
```

4. **To catch up later**, tap **Export only new messages since last export** in the app, copy the new file into `data/raw`, and press **Refresh data** in the dashboard sidebar.
5. **To skip the copying**, use **Choose auto-save folder** in PesaSync (version 1.3 and newer). The app then keeps `pesasync-mpesa-latest.csv` up to date in that folder after every new M-Pesa message. Point Syncthing, Google Drive or OneDrive at that folder, or sync it straight into `data/raw`, and the dashboard needs only a press of **Refresh data**.

Your category fixes and budgets are saved in `data/processed`, so exporting again never loses them.

The dashboard refuses to run inside Docker or on a server, and without a password it only answers on `localhost`. CSV files are ignored by git so your messages are never committed by accident.

### The CSV the app writes

One row per M-Pesa message, oldest first, UTF-8, every field quoted:

| Column | Meaning |
| --- | --- |
| `code` | M-Pesa transaction code, blank for messages that are not transactions |
| `received_at_ms` | When the phone received it, milliseconds since 1970 |
| `received_at` | The same moment in Nairobi time, for reading |
| `sender` | Always `MPESA` |
| `body` | The full message text |

The dashboard parses the text itself, so improvements to the parser apply to old exports too.

---

## Using the dashboard

| Page | What it does |
| --- | --- |
| Dashboard | Totals, trend, categories, top recipients for the period you pick |
| Smart Insights | Health score, recurring payments, cash runway, habits |
| Fees | Free vs charged, fees by kind and month, most expensive charges |
| Chart Studio | Describe a chart in words, download it as PNG |
| Forecast | Expected spending for the coming days |
| Budgets | Set category limits and watch them |
| Categories | Fix categories with a couple of clicks |
| Ask AI | Ask anything; everyday questions are answered locally |
| Transactions | Search and filter every transaction |
| Anomalies | Unusual payments, with the reason |

If your newest export is more than a week old, the dashboard starts on a longer period automatically and tells you how old the data is.

### Questions people ask

```
how much did I receive this month        how much have I paid in fees
who sent me the most money               which transactions were free
how many free transactions this week     what did withdrawals cost me
biggest fee I paid                       money in vs money out in November
my last 5 payments                       what was my lowest balance
how much did I spend on airtime          transactions above 1000
when did I last pay Adan                 who are my frequent contacts
compare this month with last month       spending on weekends
how much do I spend per week             what day do I spend the most
did I use Fuliza                         any reversals this year
which month did I spend the most         paid vs received
categorize Adan as food                  category rules
```

Periods understood include `today`, `yesterday`, `last friday`, `last weekend`, `this month`, `last 10 days`, `in October`, `4th December`, `4/12/26`, `1 to 15 November` and `all time`. When a question has no period and the last 30 days are empty, PesaPilot answers for all time and says so.

---

## The WhatsApp assistant (optional, runs on your server)

A user registers on WhatsApp with an invite code, accepts the consent text and chooses a PIN. They install PesaSync, send `link`, and type the code into the app. From then on the app imports the M-Pesa inbox once and sends each new message as it arrives. There is nothing to paste or upload, and pasted messages are refused with a reminder to delete any PIN that was included.

```mermaid
flowchart LR
    U[User on WhatsApp] -->|messages| B[bot<br/>Baileys, TypeScript]
    B -->|internal token| C[core<br/>FastAPI]
    C --> D[(PostgreSQL<br/>row level security)]
    W[worker<br/>summaries, alerts] --> D
    P[PesaSync app] -->|HTTPS, device key| X[nginx]
    X --> A[api<br/>FastAPI]
    A --> D
```

| Service | Role |
| --- | --- |
| `bot` | Holds the WhatsApp session, forwards direct messages, sends replies and charts. Never touches the database. |
| `core` | Private API for the bot: registration, PIN checks, commands, questions, charts. Not reachable from the internet. |
| `api` | The only public service, behind nginx. Phone sync, the account page and sessions. |
| `worker` | Saves synced messages, queues the 22:00 daily, weekly and monthly summaries and budget alerts, purges expired data. |
| `migrate` | Creates roles and schema, seeds secrets, runs the admin tool. |
| `nginx` | Runs on the host. TLS, request and rate limits, proxying. |

PostgreSQL runs on the host, not in Compose.

### What users send

| Send | Result |
| --- | --- |
| an invite code | Starts registration |
| `link`, `devices`, `unlink` | Connect, list or remove PesaSync phones |
| `today`, `week`, `month` | Summaries |
| `daily on/off`, `weekly on/off`, `monthly on/off` | Automatic summaries (daily at 22:00 Nairobi time) |
| `set budget food 5000`, `budgets` | Budgets and status |
| `categorize Adan as food`, `uncategorize Adan`, `category rules` | Fix categories |
| `anomalies` | Unusual transactions |
| `dashboard` | Private link to the account page (export or delete your data) |
| `pin`, `delete`, `help` | Change PIN, erase everything, full list |
| anything else | A question. Charts arrive as images. |

---

## Deploy with Docker

**Requirements:** a Linux server with Docker and the Compose plugin, PostgreSQL 13 or newer on the host (with `pgcrypto`), a domain pointing at the server, nginx with certbot, and a phone number for the bot.

### 1. Prepare PostgreSQL

```bash
sudo -u postgres createdb "pesapilot-_db"
```

In `postgresql.conf`: `listen_addresses = 'localhost,172.17.0.1'`. In `pg_hba.conf`:

```conf
host  pesapilot-_db  all  172.16.0.0/12  scram-sha-256
```

```bash
sudo systemctl reload postgresql
```

Keep port 5432 closed to the internet.

### 2. Configure

```bash
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
scripts/gen-secrets.sh
```

The script writes `.env` (mode 600) with fresh secrets and refuses to overwrite an existing file. It prints one command that sets the database superuser password; run it. Then edit `.env`:

| Set | Value |
| --- | --- |
| `PP_PUBLIC_BASE_URL` | your domain with `https://` |
| `PP_ALLOWED_HOSTS` | the bare domain |
| `PP_SUPPORT_CONTACT` | shown in the consent message (quote it if it has spaces) |
| `GROQ_API_KEY` | optional |
| `BOT_PAIRING_NUMBER` | optional, pair by code instead of QR (digits only) |

Back up `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` and `PP_INTERNAL_TOKEN`. Without them users cannot be recognised. The three keys must all differ.

### 3. Start

```bash
docker compose up -d --build
docker compose logs -f bot
```

On first start the bot prints a QR code (or pairing code). In WhatsApp open **Linked devices** and link it. The session survives restarts.

On a 1 to 2 GB server use the low-memory overlay and keep 2 GB of swap:

```bash
docker compose -f docker-compose.yml -f docker-compose.lowmem.yml up -d --build
```

### 4. nginx and HTTPS

The `api` container publishes on `127.0.0.1:8000` only. Leave `FORWARDED_ALLOW_IPS` empty.

The shipped `nginx.conf` is HTTP-only for initial setup. For an existing Certbot-managed site, do not overwrite its active config with this file; merge the location rules while preserving its HTTPS server block and certificate directives.

For the existing production site that proxies to `127.0.0.1:8010`, apply the rate-limit change to its active PesaPilot file without replacing its TLS configuration. Run these once after pulling:

```bash
sudo cp -a /etc/nginx/sites-available/pesapilot /etc/nginx/sites-available/pesapilot.before-rate-limit-fix
sudo sed -i 's/limit_req zone=pesapilot burst=30 nodelay;/limit_req zone=pesapilot burst=30;/' /etc/nginx/sites-available/pesapilot
sudo sed -i '/limit_req zone=pesapilot burst=30;/a\        limit_req_status 429;' /etc/nginx/sites-available/pesapilot
sudo nginx -t && sudo systemctl reload nginx
```

This keeps the site's existing HTTPS certificate and `127.0.0.1:8010` proxy settings.

For a new HTTP-only install, use the shipped config:

```bash
sudo cp nginx.conf /etc/nginx/sites-available/pesapilot
sudo ln -s /etc/nginx/sites-available/pesapilot /etc/nginx/sites-enabled/
# edit server_name to your domain
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d pesapilot.example.com
```

The shipped config answers nothing for requests that are not addressed to your domain, rate-limits phone linking and sync more tightly than everything else, caps bodies at 1 MB, allows only GET, POST, DELETE and HEAD, hides docs and dotfiles, returns 404 for `/internal/`, and overwrites `X-Forwarded-For` so clients cannot fake their address. It does not add security headers because the application already sends HSTS, CSP, frame, referrer and content-type headers, and a second copy would conflict.

```bash
curl -fsS https://pesapilot.example.com/healthz
```

Never publish the api as `8000:8000` or set `FORWARDED_ALLOW_IPS=*` while the port is public.

### 5. Invite people

```bash
docker compose run --rm migrate admin join-code --uses 1 --days 7 --label "Name"
```

### 6. Update

```bash
git pull
docker compose up -d --build
```

The schema upgrade is automatic and keeps existing rows. `schema/0001_init.sql` is the only schema file and every statement in it is safe to run again; when its checksum changes `migrate` re-applies it. This release adds the category-fix table, trigger and functions this way, and a nullable `auto_category` column so a fix can be undone. Back up before upgrading.

### Everyday commands

```bash
alias pp-admin='docker compose run --rm migrate admin'
docker compose ps
docker compose logs -f core worker bot
pp-admin users
pp-admin codes
pp-admin reset-pin --user <first 8 characters of the id>
./scripts/backup.sh
```

`scripts/backup.sh` writes a verified, owner-only dump to `~/pesapilot-backups` and keeps the newest 14. Schedule it with `crontab -e`:

```cron
30 2 * * * /home/youruser/PesaPilot-/scripts/backup.sh >> /home/youruser/pesapilot-backup.log 2>&1
```

Keep one copy off the server, store the keys from `.env` separately from the dumps, and test a restore once.

---

## Configuration

Everything lives in `.env` (see `.env.example`).

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_DB_HOST`, `PP_DB_PORT`, `PP_DB_NAME` | `127.0.0.1`, `5432`, `pesapilot-_db` | Quote the name in `psql`. Compose points at `host.docker.internal`. |
| `PP_API_DB_PASSWORD`, `PP_WORKER_DB_PASSWORD` | generated | At least 20 characters, different. |
| `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` | generated | 32 random bytes each, all different. Never rotate casually. |
| `PP_INTERNAL_TOKEN` | generated | At least 32 characters. |
| `PP_JOIN_CODE`, `PP_JOIN_CODE_MAX_USES`, `PP_JOIN_CODE_TTL_DAYS` | generated, `1`, `30` | Bootstrap invite code. |
| `PP_SIGNUPS_OPEN`, `PP_MAX_USERS` | `true`, `500` | Registration switch and cap. |
| `PP_MAX_TRANSACTIONS_PER_USER` | `100000` | Per-account cap. |
| `PP_DEVICE_DAILY_MESSAGES` | `20000` | Messages one phone may send per day. |
| `PP_APP_DOWNLOAD_URL` | empty | Where new users get PesaSync. |
| `PP_LLM_DAILY_LIMIT`, `PP_AI_PER_MIN` | `20`, `20` | AI limits. `0` removes the cap. |
| `PP_DAILY_SUMMARY_HOUR` | `22` | Nairobi hour for the daily summary. |
| `BOT_PROXY_URL` | unset | Outbound proxy if WhatsApp refuses a datacenter IP. |
| `GROQ_API_KEY`, `LLM_MODEL_FAST`, `LLM_MODEL_SMART` | unset, `openai/gpt-oss-20b`, `openai/gpt-oss-120b` | Optional AI. Question text and computed summaries are sent, never raw messages. |
| `DASHBOARD_PASSWORD`, `DASHBOARD_DATA_DIR`, `DASHBOARD_STATE_DIR` | unset, `data/raw`, `data/processed` | Dashboard on your computer. |

---

## Security

Any single layer can fail, so each one limits what the next has to trust.

- **Your computer.** The dashboard reads local files only (the only thing that can leave your computer is a question's text if you set `GROQ_API_KEY`), refuses to run on a server, locks out repeated wrong passwords, and writes its small state files with owner-only permissions through atomic replace. CSV loading caps file size and count, ignores symlinks that point outside the folder, and treats every field as untrusted text.
- **The phone.** PesaSync stores only messages from `MPESA`, encrypted with a key that never leaves the Android Keystore. The device key is stored encrypted, backups are off, traffic is HTTPS only with redirects refused, and the CSV writer neutralises spreadsheet formulas. Exports go only where you choose to save them.
- **Identity.** WhatsApp numbers are never stored in the clear (HMAC lookup, AES-256-GCM address). Registration needs an invite code. PINs are PBKDF2-SHA256 with 600,000 iterations over a peppered value, with escalating lockouts. Trivial PINs are refused.
- **Isolation.** PostgreSQL row-level security separates every user. API and worker roles are not owners and cannot bypass it. Sensitive operations are `SECURITY DEFINER` functions with a pinned `search_path`. The category-fix functions only touch the signed-in user's rows.
- **Questions to SQL.** Generated SQL runs at temperature zero through a pattern allow list, read-only, with a timeout, as a role that reads two tables under row-level security. The offline dashboard never runs generated SQL at all.
- **Network.** Only nginx is public. `core` and `worker` publish nothing. Bodies are capped, hosts allow-listed, rate limits apply per user and per address, and phone linking has its own stricter limit.
- **Containers.** Non-root, all capabilities dropped, read-only filesystems, `no-new-privileges`, resource limits. Secrets live only in `.env`, and logs are scrubbed.

Residual risks: WhatsApp access through Baileys is unofficial and the number can be banned; anyone who controls both a user's WhatsApp and PIN is that user; and anyone who can send an SMS can make it look like it came from `MPESA`, so a forged message can add a fake transaction to that person's own numbers.

---


## Verification

Checked against a real phone export of 3,619 M-Pesa messages:

| Check | Result |
| --- | --- |
| Transactions found | 3,343 |
| Messages skipped as not transactions | 276 (balance checks, failures, notices) |
| Same transactions in two overlapping exports | counted once |
| Fees found | KES 1,714 across 94 charged payments, 2,578 free |
| CSV written by the Kotlin app code, read by Python | identical transactions, amounts and fees |
| Category fix on 196 till payments | applied, survived re-ingest, undone cleanly |
| Fifty everyday questions | all answered by the built-in engine |
| All 10 dashboard pages | no errors |
| 47 chart types, light and dark | all render |
| Prophet forecast | runs, with an honest low-confidence label |
| PostgreSQL 16 schema, fresh and upgrade | applies and re-applies |
| Android sources | compile with Kotlin 2.0.21 against the Android API |

**Not covered:** a live Groq call (the model path was tested with a stand-in), a live WhatsApp session, a Docker build, certificate issuance, and running the Android app on a physical phone. Test SMS delivery on your own handset before relying on it.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Dashboard says no data | Put the CSV in `data/raw` and press **Refresh data** |
| A file is listed as a problem | It has no `body` column, so it is not a PesaSync export |
| Containers cannot reach PostgreSQL | Check `listen_addresses`, `pg_hba.conf`, and reload PostgreSQL |
| `migrate` key error | The three keys must differ and match the stored context key |
| Migration drift | `0001_init.sql` was changed after being applied; restore it |
| No QR code | `docker compose logs -f bot`, and reset the WhatsApp link if stale |
| Host error | `PP_ALLOWED_HOSTS` is missing the host you are using |
| Users unrecognised after editing `.env` | A key or token changed; restore the originals |

## Limits worth knowing

- Categories come from the recipient and the wording. Till payments with no recognisable name go to Merchants, payments to phone numbers go to Personal. That is exactly what category fixes are for.
- A reversal is shown as the money moving back, so a reversed payment still counts as spending and the reversal as received.
- Fuliza messages are ignored on purpose.
- Forgotten PIN: an administrator runs `pp-admin reset-pin`. There is no self-service reset.
- iPhone is not supported, because iOS gives apps no access to SMS.
- Very large accounts (100,000 transactions) make charts and forecasts slow; heavy requests are limited to three at a time.
