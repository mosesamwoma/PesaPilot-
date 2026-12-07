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
# PesaSync

PesaSync is the Android companion for PesaPilot. It reads M-Pesa messages on the phone, keeps an encrypted local copy, and sends every new transaction to your PesaPilot server. The user links the phone once, using a code from WhatsApp, and after that only chats on WhatsApp. It replaces SMS Backup & Restore, the web upload page and the paste step.

- Only messages whose sender is `MPESA` are ever stored or sent. Every other message stays untouched.
- The old inbox is imported once at link time. After that, each new message is sent within seconds.
- Nothing is lost offline. Messages wait in a local queue and are sent when the phone is online again.
- Nothing is stored twice. The server skips M-Pesa codes it already has, so relinking or a second phone is safe.

## Get the source

Clone the GitHub repository:

```sh
git clone https://github.com/mosesamwoma/PesaSync.git
cd PesaSync
```

## Status and honest limits

- The app is a single screen with no extra libraries beyond AndroidX core, AppCompat and WorkManager.
- The pure logic (sender filter, M-Pesa code extraction, link code handling, JSON building, response parsing, multi-part message merging) was compiled with the Kotlin compiler and checked. The JSON it produces was verified to parse correctly, and the server side was tested end to end with a real SMS export.
- The Android app can be built from the command line with the included Gradle wrapper; Android Studio is optional.
- A successful build does not replace testing SMS permissions and background delivery on a real phone.

## Requirements

- JDK 17.
- Android SDK command-line tools, Android SDK Platform 35, and Android SDK Build-Tools 35.0.0.
- An Android phone, version 8.0 (API 26) or newer.
- A PesaPilot server with this release deployed, reachable over HTTPS.

## Build from the terminal

1. Install JDK 17 and Android SDK command-line tools. With the command-line tools installed, install the required SDK packages:

   ```sh
   sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.0"
   ```

   Set `ANDROID_HOME` to your Android SDK folder, or set `sdk.dir` in the ignored `local.properties` file. For example:

   ```properties
   sdk.dir=/path/to/Android/Sdk
   ```

2. Set your server address, and optionally the WhatsApp number of the bot. Add these lines to `gradle.properties` in the project folder (or to `~/.gradle/gradle.properties`):

   ```
   pesapilotUrl=https://pesapilot.duckdns.org
   pesapilotWhatsapp=254700000000
   ```

   Without `pesapilotUrl` the app uses `https://pesapilot.duckdns.org`. The address must be HTTPS. With `pesapilotWhatsapp` (digits only, country code first, no plus sign) the link screen shows an **Open WhatsApp and ask for my code** button that opens the bot's chat with `link` already typed.
3. Build the debug APK from the project folder:

```sh
cd kotlin_app
./gradlew :app:assembleDebug
```

To install it on a USB-connected phone with USB debugging enabled:

```sh
./gradlew :app:installDebug
```

The debug APK is written to `kotlin_app/app/build/outputs/apk/debug/app-debug.apk`. For a release variant, run `./gradlew :app:assembleRelease` from `kotlin_app`; this creates an unsigned APK at `kotlin_app/app/build/outputs/apk/release/app-release-unsigned.apk`. Do not distribute the unsigned APK. A release build must be signed with your own keystore before sharing.

### A release APK for other people

Create a keystore and keep it safe. The same keystore is required for every future update, or phones will refuse to update the app. Never commit the keystore or its passwords. Sign the release APK with Android SDK Build Tools `apksigner` before distributing it.

## Install on a phone

1. Open the APK. Allow installing from this source when the phone asks.
2. Open PesaSync and tap **Allow SMS access**.
3. On Android 13 and newer, an app installed from a file can be blocked from SMS access. If the permission cannot be allowed, open **Settings, Apps, PesaSync**, tap the three dots at the top right, choose **Allow restricted settings**, and try again.

## Link the phone

A new user first sends the invite code to PesaPilot on WhatsApp, accepts the consent text and chooses a PIN. Then:

1. On WhatsApp send `link` to PesaPilot and enter your PIN. You receive a code like `K7QD-4MXP-9T`. It works once and lasts 10 minutes.
2. In PesaSync type the code and tap **Link this phone**.
3. The app imports your M-Pesa messages and shows how many are waiting and how many were sent. Send `devices` on WhatsApp to see the phone listed.

To remove a phone, tap **Unlink this phone** in the app, or send `unlink` on WhatsApp.

## How it works

| Part | File | Job |
| --- | --- | --- |
| Receiver | `SmsReceiver.kt` | Gets each incoming SMS, keeps only M-Pesa messages |
| Filter | `MpesaFilter.kt` | Accepts the sender `MPESA` or `M-PESA` and a message that starts with a 10 character M-Pesa code |
| Local store | `Store.kt`, `Vault.kt` | SQLite queue keyed by M-Pesa code. Every message body is encrypted with a key held in the Android Keystore |
| Inbox scanner | `InboxScanner.kt` | Reads the old M-Pesa messages at link time, every time the app is opened, and every 6 hours as a safety net. Messages already stored are skipped without being read again |
| Sync engine | `SyncEngine.kt` | Sends up to 100 messages per request, oldest first, and marks them sent |
| Scheduling | `Scheduler.kt`, `Workers.kt` | WorkManager jobs with network constraints and exponential backoff |
| Server calls | `ApiClient.kt`, `JsonOut.kt`, `ResponseParse.kt` | HTTPS requests with the device key |
| Settings | `AppSettings.kt` | The device key, encrypted with the Keystore, plus status values |
| Screen | `MainActivity.kt` | Permission, link, status, sync now, battery help, unlink |

**Sync rules**

- A message the server accepts is marked sent. A message the server says is not a transaction (a failed payment, a balance check) is marked skipped and not resent.
- No connection, a busy server (429) or a server error (5xx) stops the run and WorkManager retries later with a growing delay.
- Any other refusal counts an attempt against those messages. After 5 attempts they are skipped so one bad message cannot block the queue.
- If the server answers 401, the phone was unlinked. The app clears its key and tells the user to link again.
- If the server answers that the account is full, syncing pauses and the screen says why.

## Privacy and security

- Permissions: `RECEIVE_SMS` and `READ_SMS` for the messages, `INTERNET` and `ACCESS_NETWORK_STATE` for syncing. There are no contacts, location, storage or notification permissions.
- Messages from other senders are dropped in memory and never reach the database or the network.
- The device key is stored encrypted with a Keystore key that never leaves the phone. Backups and device-to-device transfer are switched off for the app.
- The key can only add M-Pesa messages and read the phone's own sync status. If the phone is lost, send `unlink` on WhatsApp and the key stops working at once.
- Traffic is HTTPS only, and redirects are not followed.
- Anyone can send an SMS that looks like M-Pesa, so the server cannot prove a message is genuine. The effect is limited to that user's own numbers.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| The permission cannot be allowed | Allow restricted settings (see Install) |
| Messages arrive late or only when the app is opened | Open **Battery settings** in the app and allow PesaSync to run in the background. Some brands also have an auto-start or app-lock list that must include it |
| "That code is wrong or has expired" | Codes work once and last 10 minutes. Send `link` on WhatsApp for a new one |
| "Could not reach the server" | Check the internet connection and that `pesapilotUrl` is the correct HTTPS address |
| Many messages show as skipped | Failed payments, balance checks and statements are not transactions. That is normal |
| The app shows "linked" but the bot says no phone | The phone was unlinked from WhatsApp. The app notices on its next sync |
| Link refused: maximum phones | An account can have 5 linked phones. Send `unlink` on WhatsApp first |

## Not covered

- iPhone. iOS gives apps no access to SMS, so iPhone users keep pasting messages into WhatsApp.
- Google Play. Google restricts apps that request SMS permissions, and a read-only tracker is commonly refused. Distribute the signed APK directly, or make PesaSync a full default messaging app before applying. Check the current Play Console policy first.
- Dual-SIM specifics. Messages from `MPESA` on either SIM are handled the same way.
