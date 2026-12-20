# PesaPilot

**Your M-Pesa, understood.** PesaPilot turns the M-Pesa messages on your phone into plain-English answers, charts, budgets, forecasts and alerts. Ask "how much did I spend on food last month?", "which payments were free?" or "did I use Fuliza?" and get a straight answer from your own numbers.

It is free, open source and self-hosted. Your messages stay on your phone, your computer or a server you control.

> PesaPilot is an independent project. It is not made by, endorsed by or affiliated with Safaricom. M-PESA is a trademark of Safaricom PLC.

## Two ways to use it

**On your computer, no server and no account.** The PesaSync Android app (download the APK from the [Releases](https://github.com/mosesamwoma/PesaPilot-/releases) page) exports your M-Pesa messages to a CSV file. Drop the file in `data/raw` and the Streamlit dashboard reads it. Nothing is uploaded anywhere.

**On WhatsApp, on a server you own.** PesaSync can also send each new M-Pesa transaction to your server the moment it arrives, and you chat with PesaPilot on WhatsApp. Summaries, budget alerts and charts come to you.

Both use the same parser and the same question engine.

---

## Features

**Understands M-Pesa the way you do**
- Money received, money paid, till and paybill payments, sends to people, withdrawals, deposits, airtime and data bundles.
- "Congratulations!" receipts and multi-part messages.
- **Fuliza.** Overdraft top-ups and repayments are tracked, kept out of your spending and income, and their fees count as a cost. See how often you used it, what it cost and a rough estimate of what you still owe.
- **Reversals.** A reversed payment that comes back to you is a refund, not income, so your totals stay honest.
- **M-Shwari.** Transfers to and from M-Shwari are recorded as savings moves. They are kept out of spending and income, and you can ask how much you saved.
- **Balance checks.** Balance enquiry messages keep your latest balance accurate between payments.

**Every shilling of cost, free or charged**
- Total fees, free vs charged transactions, month by month.
- What withdrawals cost you, your biggest charges, and which recipients cost you most.

**Answers in plain English**
- "my last 5 payments", "who sent me the most money", "what did I pay on 4th December", "money in vs money out this month", "my highest balance", "transactions above 1000", "which month did I spend the most".
- Typos are forgiven, and a name that matches nobody is reported instead of guessed.
- Dates such as `yesterday`, `last friday`, `this month`, `last 10 days`, `in October`, `4/12/26` and `1 to 15 November`.
- Works fully offline. An optional AI key only adds open-ended advice such as "is my spending healthy?".

**Fix any category yourself**
- Till payments often land in one big Merchants group. Say `categorize Adan as food` and every payment to Adan moves, in every chart, budget and answer, including future ones.
- Invent your own categories (`categorize Kamau as church`), undo with `uncategorize Adan`, review with `category rules`.

**Charts and insight**
- More than 40 chart types: category pies, trends, heatmaps, calendar, balance over time, weekday and hour patterns, cash flow and a financial health scorecard.
- Forecasts with Prophet plus a statistical model, with an honest confidence label when history is short.
- Budgets and alerts per category, anomaly detection, recurring payment detection and cash runway.
- Describe a chart in words in Chart Studio and download it as PNG.
- **Monthly statement** for any month as PDF, Excel or CSV, built on your computer.
- **Quick wins for categories:** ask `what should I categorize` and PesaPilot lists the unsorted recipients that matter most.

**Built to be safe with money data**
- Row-level security in PostgreSQL, encrypted identities, PIN protection with lockouts, a read-only SQL sandbox for AI questions, rate limits at every layer. See [Security](#security).

---

## Quick start: the dashboard on your computer

You need Python 3.11 or newer and an Android phone with PesaSync. Download the latest `PesaSync.apk` from [Releases](https://github.com/mosesamwoma/PesaPilot-/releases), open it on the phone and allow installing from that source. The Android app's source and build instructions are included in [android/PesaSync](./android/PesaSync/README.md).

1. On the phone, open PesaSync, allow SMS access and tap **Export all M-Pesa messages (CSV)**.
2. Copy the file into `data/raw`. Add more files later; a transaction found in two files is counted once.
3. Run the dashboard:

```bash
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
pip install -r requirements.txt
DASHBOARD_PASSWORD=choose-a-password streamlit run dashboard/app.py --server.address 127.0.0.1
```

4. To catch up later, export only the new messages, copy the file into `data/raw` and press **Refresh data**.

**No copying at all:** in PesaSync 1.3 and newer, tap **Choose auto-save folder**. The app keeps `pesasync-mpesa-latest.csv` current in that folder. Point Syncthing, Google Drive or OneDrive at it and the file arrives in `data/raw` by itself.

Your category fixes and budgets are saved in `data/processed`, so exporting again never loses them. The dashboard refuses to run inside Docker or on a server, and without a password it only answers on `localhost`. CSV files are git-ignored so your messages are never committed by accident.

### Pages

| Page | What it does |
| --- | --- |
| Dashboard | Totals, trend, categories, top recipients and the monthly statement download |
| Smart Insights | Health score, recurring payments, cash runway, habits |
| Fees | Free vs charged, fees by kind and month, Fuliza cost, reversals |
| Chart Studio | Describe a chart in words and download it |
| Forecast | Expected spending for the coming days |
| Budgets | Category limits and progress |
| Categories | Fix categories in a few clicks |
| Ask AI | Ask anything; everyday questions are answered locally |
| Transactions | Search and filter everything |
| Anomalies | Unusual payments, with the reason |

### The CSV format

One row per M-Pesa message, oldest first, UTF-8, every field quoted: `code`, `received_at_ms`, `received_at`, `sender`, `body`. The dashboard parses the text itself, so parser improvements apply to old exports too.

---

## The WhatsApp assistant

> The released PesaSync APK sends to the maintainer's PesaPilot server. CSV export works without a server. To use your own server, build PesaSync from this repository with your server URL configured; see [the build instructions](./android/PesaSync/README.md#build).

A person registers on WhatsApp with an invite code, accepts the consent text and picks a PIN. They install PesaSync, send `link`, and type the one-time code into the app. From then on the app imports the inbox once and sends each new message as it arrives. Pasted messages are refused, with a reminder to delete any PIN that was included.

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
| `api` | The only public service, behind nginx: phone sync, the account page and sessions. |
| `worker` | Saves synced messages, queues daily, weekly and monthly summaries and budget alerts, purges expired data. |
| `migrate` | Creates roles and schema, seeds secrets, runs the admin tool. |

### What users can send

| Send | Result |
| --- | --- |
| an invite code | Starts registration |
| `link`, `devices`, `unlink` | Connect, list or remove PesaSync phones |
| `today`, `week`, `month` | Summaries |
| `daily on/off`, `weekly on/off`, `monthly on/off` | Automatic summaries (daily at 22:00 Nairobi time) |
| `set budget food 5000`, `budgets` | Budgets and status |
| `categorize Adan as food`, `uncategorize Adan`, `category rules` | Fix categories |
| `did I use Fuliza`, `any reversals`, `how much to M-Shwari` | Fuliza, reversal and savings answers |
| `what should I categorize` | The unsorted recipients worth fixing first |
| `anomalies` | Unusual transactions |
| `dashboard` | Private link to the account page (export or delete your data) |
| `pin`, `delete`, `help` | Change PIN, erase everything, full list |
| anything else | A question. Charts arrive as images. |

---

## Self-host with Docker

**You need:** a Linux server with Docker and the Compose plugin, PostgreSQL 13 or newer on the host (with `pgcrypto`), a domain pointing at the server, nginx with certbot, and a phone number for the bot.

**1. Prepare PostgreSQL**

```bash
sudo -u postgres createdb "pesapilot-_db"
```

In `postgresql.conf` set `listen_addresses = 'localhost,172.17.0.1'`, and in `pg_hba.conf` add:

```conf
host  pesapilot-_db  all  172.16.0.0/12  scram-sha-256
```

Reload PostgreSQL and keep port 5432 closed to the internet.

**2. Configure**

```bash
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
scripts/gen-secrets.sh
```

The script writes `.env` (mode 600) with fresh secrets, refuses to overwrite an existing file and prints one command that sets the database superuser password. Run it, then edit `.env`: set `PP_PUBLIC_BASE_URL`, `PP_ALLOWED_HOSTS` and `PP_SUPPORT_CONTACT`, and optionally `GROQ_API_KEY` and `BOT_PAIRING_NUMBER`.

Back up `PP_CONTEXT_KEY`, `PP_ENCRYPTION_KEY`, `PP_HMAC_KEY` and `PP_INTERNAL_TOKEN`. Without them users cannot be recognised. The three keys must all differ.

**3. Start**

```bash
docker compose up -d --build
docker compose logs -f bot
```

On first start the bot prints a QR code (or pairing code). In WhatsApp open **Linked devices** and link it. The session survives restarts. On a 1 to 2 GB server use the low-memory overlay and keep 2 GB of swap:

```bash
docker compose -f docker-compose.yml -f docker-compose.lowmem.yml up -d --build
```

**4. nginx and HTTPS**

The `api` container publishes on `127.0.0.1:8000` only. Use the shipped `nginx.conf` as your starting point, set `server_name` to your domain and get a certificate:

```bash
sudo cp nginx.conf /etc/nginx/sites-available/pesapilot
sudo ln -s /etc/nginx/sites-available/pesapilot /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d pesapilot.example.com
curl -fsS https://pesapilot.example.com/healthz
```

If you already have a certbot-managed site, merge the location rules into it instead of overwriting its HTTPS configuration. The shipped config answers nothing for other hostnames, rate-limits phone linking and sync more tightly than everything else, caps bodies at 1 MB, allows only GET, POST, DELETE and HEAD, hides docs and dotfiles, returns 404 for `/internal/` and overwrites `X-Forwarded-For` so clients cannot fake their address. Never publish the api as `8000:8000` or set `FORWARDED_ALLOW_IPS=*` while the port is public.

**5. Invite people**

```bash
docker compose run --rm migrate admin join-code --uses 1 --days 7 --label "Moses"
```

**6. Update**

```bash
./scripts/backup.sh
git pull
docker compose up -d --build
```

The schema upgrade is automatic and keeps existing rows: `schema/0001_init.sql` is the only schema file, every statement in it is safe to run again, and `migrate` re-applies it when its checksum changes. Back up before upgrading.

**Everyday commands**

```bash
alias pp-admin='docker compose run --rm migrate admin'
docker compose ps
docker compose logs -f core worker bot
pp-admin users
pp-admin codes
pp-admin reset-pin --user <first 8 characters of the id>
./scripts/backup.sh
```

`scripts/backup.sh` writes a verified, owner-only dump to `~/pesapilot-backups` and keeps the newest 14. Schedule it with `crontab -e`, keep one copy off the server, store the keys from `.env` separately from the dumps, and test a restore once.

---

## Configuration

Everything lives in `.env` (see `.env.example`).

| Variable | Default | Notes |
| --- | --- | --- |
| `PP_DB_HOST`, `PP_DB_PORT`, `PP_DB_NAME` | `127.0.0.1`, `5432`, `pesapilot-_db` | Quote the name in `psql`. Compose points at `host.docker.internal`. |
| `PP_DB_SSLMODE`, `PP_DB_SSLROOTCERT` | `require`, empty | Encrypt PostgreSQL connections. Use `verify-ca` or `verify-full` with a CA certificate. |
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

- **Your computer.** The dashboard reads local files only (the one thing that can leave is a question's text if you set `GROQ_API_KEY`), refuses to run on a server, locks out repeated wrong passwords and writes its state files with owner-only permissions. CSV loading caps file size and count, ignores symlinks that point outside the folder and treats every field as untrusted text.
- **The phone.** PesaSync stores only messages from `MPESA`, encrypted with a key that never leaves the Android Keystore. Backups are off, traffic is HTTPS only with redirects refused, and the CSV writer neutralises spreadsheet formulas.
- **Identity.** WhatsApp numbers are never stored in the clear (HMAC lookup, AES-256-GCM address). Registration needs an invite code. PINs are PBKDF2-SHA256 with 600,000 iterations over a peppered value, with escalating lockouts. Trivial PINs are refused.
- **Isolation.** PostgreSQL row-level security separates every user. API and worker roles are not owners and cannot bypass it. Sensitive operations are `SECURITY DEFINER` functions with a pinned `search_path`.
- **Questions to SQL.** Generated SQL runs at temperature zero through a pattern allow list, read-only, with a timeout, as a role that reads two tables under row-level security. The offline dashboard never runs generated SQL.
- **Network.** Only nginx is public. `core` and `worker` publish nothing. Bodies are capped, hosts allow-listed, and rate limits apply per user and per address.
- **Containers.** Non-root, all capabilities dropped, read-only filesystems, `no-new-privileges`, resource limits. Secrets live only in `.env`, and logs are scrubbed.

**Residual risks:** WhatsApp access through Baileys is unofficial and the number can be banned. Anyone who controls both a user's WhatsApp and PIN is that user. Anyone who can send an SMS can make it look like it came from `MPESA`, so a forged message can add a fake transaction to that person's own numbers.

**Found a vulnerability?** Please do not open a public issue. Use the repository's **Security** tab and choose **Report a vulnerability** to tell the maintainer privately, and allow a reasonable time to fix it before disclosing.

---

## How well does it work?

Checked against a real phone export of 3,683 M-Pesa messages:

| Check | Result |
| --- | --- |
| Transactions found | 3,405, including 1 Fuliza top-up, 1 Fuliza repayment and 5 reversals |
| Balance checks used to keep the balance current | 75 |
| Messages skipped as not transactions | 203 (failed attempts, notices, offers) |
| Same transactions in overlapping exports | counted once |
| Phone-to-server path on PostgreSQL 16 | identical rows, amounts and fees as the local parse; re-sending changes nothing |
| Schema upgrade | applies on a fresh and an existing database, and can be re-run |
| Dashboard | all 10 pages load without errors on real data |
| Prophet forecast | runs, with an honest low-confidence label |
| Everyday questions | a battery of about 80 answered by the built-in engine |

**Not covered:** a live Groq call (the model path was tested with a stand-in), a live WhatsApp session, a Docker build in CI and certificate issuance. Test SMS delivery on your own phone before relying on it.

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