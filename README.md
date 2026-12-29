# PesaPilot-

**Your M-Pesa, understood.** PesaPilot- turns the M-Pesa messages on your phone into plain-English answers, charts, budgets, forecasts and alerts. Ask "how much did I spend on food last month?", "which payments were free?" or "did I use Fuliza?" and get a straight answer from your own numbers.

It is free, open source and self-hosted. Your messages stay on your phone, your computer or a server you control.

![PesaPilot- WhatsApp assistant demo](./_assets/WhatsApp%20Video%202026-12-21%20at%2008.05.30.gif)

> PesaPilot- is an independent project. It is not made by, endorsed by or affiliated with Safaricom. M-PESA is a trademark of Safaricom PLC.

## Two ways to use it

**On your computer, no server and no account.** The PesaPilot- Android app (download the latest APK from the [Releases](https://github.com/mosesamwoma/PesaPilot-/releases) page) exports your M-Pesa messages to a CSV file. Drop the file in `data/raw` and the Streamlit dashboard reads it. Nothing is uploaded anywhere.

**On WhatsApp, on a server you own.** The PesaPilot- app can also send each new M-Pesa transaction to your server the moment it arrives, and you chat with PesaPilot- on WhatsApp. Summaries, budget alerts and charts come to you.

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
- **Quick wins for categories:** ask `what should I categorize` and PesaPilot- lists the unsorted recipients that matter most.

**Built to be safe with money data**
- Row-level security in PostgreSQL, encrypted identities, PIN protection with lockouts, a read-only SQL sandbox for AI questions, rate limits at every layer. See [Security](#security).

---

## Quick start: the dashboard on your computer

You need Python 3.11 or newer and an Android phone with PesaPilot-. Download the latest APK from [Releases](https://github.com/mosesamwoma/PesaPilot-/releases), open it on the phone and allow installing from that source. The Android app's source is in [kotlin_app](./kotlin_app/), with build instructions below.

1. On the phone, open PesaPilot-, allow SMS access and tap **Export all M-Pesa messages (CSV)**.
2. Copy the file into `data/raw`. Add more files later; a transaction found in two files is counted once.
3. Run the dashboard:

```bash
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
pip install -r requirements.txt
DASHBOARD_PASSWORD=choose-a-password streamlit run streamlit/app.py --server.address 127.0.0.1
```

4. To catch up later, export only the new messages, copy the file into `data/raw` and press **Refresh data**.

**No copying at all:** in PesaPilot- 1.0.0, tap **Choose auto-save folder**. The app keeps `pesasync-mpesa-latest.csv` current in that folder. Point Syncthing, Google Drive or OneDrive at it and the file arrives in `data/raw` by itself.

Your category fixes and budgets are saved in `data/processed`, so exporting again never loses them. The dashboard refuses to run inside Docker or on a server, and without a password it only answers on `localhost`. CSV files are git-ignored so your messages are never committed by accident.

![PesaPilot- Streamlit dashboard](./_assets/screenshot-2026-12-21_08-09-14-brave-origin.png)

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

> The currently released APK sends to the maintainer's PesaPilot- server. CSV export works without a server. To use your own server, build the PesaPilot- Android app from this repository with your server URL configured; see [the build instructions](#build).

A person registers on WhatsApp with an invite code, accepts the consent text and gets a one-time code. They install PesaPilot-, enter the code in the app and choose a PIN there. The PIN is never typed in WhatsApp and there is no web page: every answer about money needs it, the user taps **Unlock WhatsApp chat** in the app, one PIN opens the chat for 15 minutes, and the answer then arrives in the chat by itself. From then on the app imports the inbox once and sends each new message as it arrives. Pasted messages are refused, with a reminder to delete any PIN that was included.

```mermaid
flowchart LR
    U[User on WhatsApp] -->|messages| B[bot<br/>Baileys, TypeScript]
    B -->|internal token| C[core<br/>FastAPI]
    C --> D[(PostgreSQL<br/>row level security)]
    W[worker<br/>summaries, alerts] --> D
    P[PesaPilot- app] -->|HTTPS, device key| X[nginx]
    X --> A[api<br/>FastAPI]
    A --> D
```

| Service | Role |
| --- | --- |
| `bot` | Holds the WhatsApp session, forwards direct messages, sends replies and charts. Never touches the database. |
| `core` | Private API for the bot: registration, commands, admin tools, questions, charts. Not reachable from the internet. |
| `api` | The only public service, behind nginx: phone sync, PIN checks from the app, one-time account links and account sessions. |
| `worker` | Saves synced messages, queues summaries, budget alerts, payment reminders and cash questions, purges expired data. |
| `migrate` | Creates roles and schema, seeds secrets, runs the admin tool. |

### What users can send

| Send | Result |
| --- | --- |
| an invite code | Starts registration |
| `link`, `devices`, `unlink` | Connect, list or remove PesaPilot- phones |
| `today`, `week`, `month` | Short summaries, then `more` or a number for details |
| `clear` | Deletes the bot's replies from the last 2 days, ends the PIN session and signs out app sessions |
| `settings` | Private summaries, reminders, business mode and voice notes on or off |
| `can I spend 2000 today` | Checks balance, coming payments and usual spending |
| `save 10000 by June`, `goal` | Savings goal and progress |
| `how much have I sent Kelvin and got back` | Money between two people |
| `sort`, `cash food` | Fix categories one by one, and say what a withdrawal was for |
| `sales today`, `best customers` | Business view |
| `charts`, `charts all` | Eight main charts, or every type |
| `nimetumia pesa ngapi wiki hii` | Common questions in Swahili and Sheng |
| `daily on/off`, `weekly on/off`, `monthly on/off` | Automatic summaries (daily at 22:00 Nairobi time) |
| `set budget food 5000`, `budgets` | Budgets and status |
| `categorize Adan as food`, `uncategorize Adan`, `category rules` | Fix categories |
| `did I use Fuliza`, `any reversals`, `how much to M-Shwari` | Fuliza, reversal and savings answers |
| `what should I categorize` | The unsorted recipients worth fixing first |
| `anomalies` | Unusual transactions |
| `dashboard` | Private one-time link to paste into the app's Account tab (download or delete your data) |
| `pin`, `delete`, `help`, `help all` | How to change the PIN, erase everything, short and full list |
| anything else | A question. Charts arrive as images. |

### Admin on WhatsApp

An administrator manages people from their own chat, after their PIN. Nobody else sees these commands or gets a hint that they exist, and the database checks the admin right again on every call. Make the first administrator once on the server:

```bash
docker compose run --rm migrate python scripts/admin.py users
docker compose run --rm migrate python scripts/admin.py make-admin --user <first 8 characters of the id>
```

| Send | Result |
| --- | --- |
| `admin` | The list of admin commands |
| `invite Kelvin`, `invite Church group x10 30d` | An invite code with a note, optionally for several people and a number of days |
| `invites`, `revoke a1b2c3`, `revoke all` | Open codes, and cancelling them |
| `users`, `users Kelvin` | Who has joined, with phones, transaction counts and last activity. Never amounts or names from their messages |
| `note a1b2c3 Kelvin, shop owner` | Change the note on a user |
| `reset pin a1b2c3` | The user chooses a new PIN in the app |
| `usage` | Active users, questions and unanswered questions |

`make-admin --user <id> --remove` takes the right away.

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
docker compose run --rm migrate python scripts/admin.py join-code --uses 1 --days 7 --label "Name"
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
alias pp-admin='docker compose run --rm migrate python scripts/admin.py'
docker compose ps
docker compose logs -f core worker bot
pp-admin users
pp-admin usage --days 30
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
| `PP_APP_DOWNLOAD_URL` | empty | Where new users get the PesaPilot- Android app. |
| `PP_LLM_DAILY_LIMIT`, `PP_AI_PER_MIN` | `20`, `20` | AI limits. `0` removes the cap. |
| `PP_DAILY_SUMMARY_HOUR` | `22` | Nairobi hour for the daily summary. |
| `BOT_PROXY_URL` | unset | Outbound proxy if WhatsApp refuses a datacenter IP. |
| `GROQ_API_KEY`, `LLM_MODEL_FAST`, `LLM_MODEL_SMART`, `LLM_MODEL_VOICE` | unset, `openai/gpt-oss-20b`, `openai/gpt-oss-120b`, `whisper-large-v3-turbo` | Optional AI. Question text and computed summaries are sent, never raw messages. Names from the user's history are replaced with labels first. Voice recordings are sent only for users who turned them on. |
| `DASHBOARD_PASSWORD`, `DASHBOARD_DATA_DIR`, `DASHBOARD_STATE_DIR` | unset, `data/raw`, `data/processed` | Dashboard on your computer. |

---

## Security

Any single layer can fail, so each one limits what the next has to trust.

- **Your computer.** The dashboard reads local files only (the one thing that can leave is a question's text if you set `GROQ_API_KEY`), refuses to run on a server, locks out repeated wrong passwords and writes its state files with owner-only permissions. CSV loading caps file size and count, ignores symlinks that point outside the folder and treats every field as untrusted text.
- **The phone.** PesaPilot- stores only messages from `MPESA`, encrypted with a key that never leaves the Android Keystore. Backups are off, traffic is HTTPS only with redirects refused, and the CSV writer neutralises spreadsheet formulas.
- **Identity.** WhatsApp numbers are never stored in the clear (HMAC lookup, AES-256-GCM address). Registration needs an invite code. PINs are PBKDF2-SHA256 with 600,000 iterations over a peppered value, with escalating lockouts. Trivial PINs are refused. The PIN is entered in the Android app, never in the chat or a browser. Linking a phone needs both a one-time code and the PIN. The bot's database role can neither read nor change a PIN.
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
| A file is listed as a problem | It has no `body` column, so it is not a PesaPilot- export |
| Containers cannot reach PostgreSQL | Check `listen_addresses`, `pg_hba.conf`, and reload PostgreSQL |
| `migrate` key error | The three keys must differ and match the stored context key |
| Migration drift | `0001_init.sql` was changed after being applied; restore it |
| No QR code | `docker compose logs -f bot`, and reset the WhatsApp link if stale |
| Host error | `PP_ALLOWED_HOSTS` is missing the host you are using |
| Users unrecognised after editing `.env` | A key or token changed; restore the originals |
## PesaPilot- Android app

The PesaPilot- Android app does two jobs, and the first needs no server at all:

1. **Export your M-Pesa messages to a CSV file** for the PesaPilot- dashboard on your computer. This replaces SMS Backup & Restore.
2. **Optionally send every new M-Pesa transaction to your PesaPilot- server** so you can chat about your money on WhatsApp.

Only messages from `MPESA` are ever read. Every other message stays untouched.

### Export your messages

1. Open PesaPilot- and tap **Allow SMS access**.
2. Tap **Export all M-Pesa messages (CSV)**, pick a place such as Downloads, and save.
3. Copy the file into the `data/raw` folder of PesaPilot- on your computer.
4. Later, tap **Export only new messages since last export** and copy that file too. Overlap between files is harmless because the dashboard counts each transaction once.

The file has one row per message: `code, received_at_ms, received_at, sender, body`, oldest first, UTF-8. Exporting never touches the network. The app does not need to be linked to do this.

### Automatic CSV, no tapping

Tap **Choose auto-save folder** once and pick a folder. From then on PesaPilot- keeps `pesasync-mpesa-latest.csv` up to date inside it: shortly after every new M-Pesa message, and again every 15 minutes as a safety net. It only rewrites the file when something changed. Point Syncthing, Google Drive or OneDrive at that folder and the file reaches `data/raw` on your computer by itself. The manual export buttons keep working.

If Android takes back access to the folder, the app says so on screen; choose the folder again.

### Manage your account in the app

Open the **Account** tab, send `dashboard` to PesaPilot- on WhatsApp, copy the private one-time link from the reply, and paste it into **Your PesaPilot- account**. The app shows your stored transaction count and date range, lets you download your JSON export, and lets you permanently delete your account after you type `DELETE`. The private link expires and can only be used once. The app's **Home**, **Sync** and **Settings** tabs contain local CSV export, phone syncing, and background/export settings. The local Streamlit dashboard workflow is unchanged.

### Automatic sync to WhatsApp (optional)

A new user first registers with PesaPilot- on WhatsApp (invite code, consent, PIN). Then:

1. Send `link` on WhatsApp (new users get the code right after consenting). You get a code like `K7QD-4MXP-9T`, valid once for 10 minutes.
2. Type it into PesaPilot-, tap **Link this phone**, then enter your PIN, or choose one if you are new.
3. The app imports the M-Pesa messages already on the phone and then sends each new one as it arrives. Send `devices` on WhatsApp to see the phone listed. Remove it with **Unlink this phone** or `unlink` on WhatsApp. Tap **Download my data (JSON)** to save everything PesaPilot- stores about you: transactions, budgets and settings.

#### Why syncing no longer needs a tap

- **Sent the moment a message arrives.** The SMS receiver stores the message and tries to send it straight away, while the phone is awake because of the SMS. If that cannot finish, a background job takes over.
- **No jobs stuck behind each other.** A queued sync replaces the one before it, because every run sends everything that is waiting. Earlier versions appended jobs, so a failed attempt waiting on a long retry delay could hold newer messages back.
- **A 15 minute safety net.** Every 15 minutes (the shortest Android allows) the app looks at the inbox for anything it missed and sends it. After the first pass this only looks at the last few days, so it costs almost nothing.
- **Restart proof.** After a reboot or an app update the schedule starts again by itself.
- **"Congratulations!" receipts are included.** Messages that begin with `Congratulations!` before the code were previously not recognised and never synced.
- **One run at a time.** Concurrent runs wait for each other instead of sending the same batch twice.
- **Fuliza messages are kept.** A Fuliza message carries the same code as the payment it topped up. Earlier versions stored messages by code alone and dropped the second one. Messages are now stored by code plus a fingerprint of the text, and the old queue is upgraded automatically.
- **One odd message cannot block the rest.** If the server rejects a batch as unreadable, the app splits it until it finds the one bad message and skips only that one.

#### Keeping it running

Some phones stop background apps aggressively, especially Tecno, Infinix, itel, Xiaomi, Oppo, Vivo and Huawei. The **Keep it running** section of the app has buttons for the two settings that matter:

- **Allow background running** asks Android to exempt PesaPilot- from battery optimisation.
- **Auto-start settings** opens the phone's Auto-start or Protected apps list when the brand has one. Switch PesaPilot- on there.

Do not use **Force stop**: Android then ignores the app until you open it again.

### Build

You need JDK 17, the Android SDK command-line tools with platform 35 and build-tools 35.0.0, and a phone running Android 8.0 or newer.

```sh
git clone https://github.com/mosesamwoma/PesaPilot-.git
cd PesaPilot-
sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.0"
```

Point Gradle at the SDK with `ANDROID_HOME` or `sdk.dir=/path/to/Android/Sdk` in `local.properties`. For the optional server sync, set these in `gradle.properties`:

```
pesapilotUrl=https://your-domain
pesapilotWhatsapp=254700000000
```

The address must be HTTPS. With the WhatsApp number (digits only, no plus) the link screen shows a button that opens the chat with `link` typed. CSV export works whatever you put here.

```sh
cd kotlin_app
./gradlew :app:assembleDebug
```

To install it on a USB-connected phone with USB debugging enabled:

```sh
cd kotlin_app
./gradlew :app:installDebug
```

The debug APK at `kotlin_app/app/build/outputs/apk/debug/app-debug.apk` is for testing only; do not upload it as the official release. With signing configured, `./gradlew :app:assembleRelease` creates the signed, versioned APK `kotlin_app/app/build/outputs/official/PesaPilot-1.0.2.apk`. Without `kotlin_app/keystore.properties`, Gradle creates an unsigned APK instead; do not distribute it.

### A release APK for other people

Create a keystore and keep it safe. The same keystore is required for every future update, or phones will refuse to update the app. Never commit the keystore or its passwords. Sign the release APK with Android SDK Build Tools `apksigner` before distributing it.

### Install on a phone

1. Open the APK and allow installing from this source.
2. Open PesaPilot- and tap **Allow SMS access**.
3. On Android 13 and newer, an app installed from a file can be blocked from SMS access. Open **Settings, Apps, PesaPilot-**, tap the three dots, choose **Allow restricted settings**, and try again.
4. Open the app once after installing or updating. Android does not deliver messages to an app that has never been opened.

### How sync behaves

- A message the server accepts is marked sent. One it says is not a transaction (a failed payment, a balance check) is marked skipped and not resent.
- No connection, a busy server (429) or a server error (5xx) stops the run and it is retried with a short growing delay.
- If the server rejects the content of a batch (400, 413 or 422), the batch is split in halves until the bad message is found and only that message is skipped.
- Any other refusal (403, 404 and so on) means the server address or setup is wrong, so everything stays queued and is retried.
- A 401 means the phone was unlinked. The app clears its key and says so.
- If the account is full, syncing pauses and the screen says why.
- The app refuses to send anything unless the server address starts with `https://`.

### Privacy and security

- Permissions: `RECEIVE_SMS` and `READ_SMS`, `INTERNET` and `ACCESS_NETWORK_STATE`, plus `RECEIVE_BOOT_COMPLETED` (restart the schedule) and `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` (the background-running button). No contacts, location, storage or notification permissions. The CSV is written through Android's save-file picker, so the app has no storage access.
- Messages from other senders are dropped in memory. The sender must be exactly `MPESA` or `M-PESA`.
- The local queue is encrypted with a key held in the Android Keystore. The device key is stored encrypted. Backups and device transfer are off, and the app trusts only the system certificate store (no user-added certificates, no cleartext).
- A device key can add M-Pesa messages, read its own sync status and download its own account data (5 downloads an hour). It can also submit the PIN, with a lockout after 5 wrong attempts. It cannot delete data or change settings. If the phone is lost, send `unlink` on WhatsApp and it stops working at once.
- Traffic is HTTPS only, redirects are not followed, and replies are size-limited. The data download is streamed to the file and capped at 128 MB.
- In the CSV, any field that starts with `=`, `+`, `-`, `@` or a control character gets a leading apostrophe so a spreadsheet cannot run it as a formula.
- Anyone can send an SMS that looks like M-Pesa, so the server cannot prove a message is genuine. The effect is limited to that user's own numbers.

### Release signing

Copy `kotlin_app/keystore.properties.example` to `kotlin_app/keystore.properties`, fill in your keystore path, passwords and alias, then build from the Android project directory:

```sh
cd kotlin_app
./gradlew :app:assembleRelease
```

The signed APK appears at `kotlin_app/app/build/outputs/official/PesaPilot-1.0.2.apk`. Never commit the keystore or `kotlin_app/keystore.properties`.

### Testing

The pure logic (sender filter, code extraction including `Congratulations!`, CSV writing, link codes, JSON, multi-part merging) was compiled with Kotlin 2.0.21 and checked, and a CSV written by the app's own writer loaded in PesaPilot- with identical transactions, amounts and fees. The rest of the sources were compiled against the Android API.

Not covered: running on a physical phone. Check on your own handset that a test payment arrives in the dashboard export and, if linked, on WhatsApp within seconds, and that it still does after the phone has been idle overnight.

### Troubleshooting

| Problem | What to check |
| --- | --- |
| Permission cannot be allowed | Allow restricted settings (see Install) |
| Messages arrive late | Use **Allow background running** and **Auto-start settings** in the app, and do not Force stop |
| Export says the file could not be saved | Choose another place, such as Downloads |
| "That code is wrong or has expired" | Codes work once for 10 minutes; send `link` for a new one |
| "Could not reach the server" | Check the internet and that `pesapilotUrl` is the right HTTPS address |
| Many messages show as skipped | Failed attempts, offers and notices are not transactions; that is normal |
| Link refused: maximum phones | An account can have 5 phones; send `unlink` on WhatsApp first |

### Not covered

- iPhone: iOS gives apps no access to SMS.
- Google Play: Google restricts SMS permissions and a read-only tracker is commonly refused. Distribute the signed APK directly.