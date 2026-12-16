# PesaSync

PesaSync is the Android app for PesaPilot. It does two jobs, and the first needs no server at all:

1. **Export your M-Pesa messages to a CSV file** for the PesaPilot dashboard on your computer. This replaces SMS Backup & Restore.
2. **Optionally send every new M-Pesa transaction to your PesaPilot server** so you can chat about your money on WhatsApp.

Only messages from `MPESA` are ever read. Every other message stays untouched.

## Export your messages

1. Open PesaSync and tap **Allow SMS access**.
2. Tap **Export all M-Pesa messages (CSV)**, pick a place such as Downloads, and save.
3. Copy the file into the `data/raw` folder of PesaPilot on your computer.
4. Later, tap **Export only new messages since last export** and copy that file too. Overlap between files is harmless because the dashboard counts each transaction once.

The file has one row per message: `code, received_at_ms, received_at, sender, body`, oldest first, UTF-8. Exporting never touches the network. The app does not need to be linked to do this.

## Automatic CSV, no tapping

Tap **Choose auto-save folder** once and pick a folder. From then on PesaSync keeps `pesasync-mpesa-latest.csv` up to date inside it: shortly after every new M-Pesa message, and again every 15 minutes as a safety net. It only rewrites the file when something changed. Point Syncthing, Google Drive or OneDrive at that folder and the file reaches `data/raw` on your computer by itself. The manual export buttons keep working.

If Android takes back access to the folder, the app says so on screen; choose the folder again.

## Automatic sync to WhatsApp (optional)

A new user first registers with PesaPilot on WhatsApp (invite code, consent, PIN). Then:

1. Send `link` on WhatsApp and enter your PIN. You get a code like `K7QD-4MXP-9T`, valid once for 10 minutes.
2. Type it into PesaSync and tap **Link this phone**.
3. The app imports the M-Pesa messages already on the phone and then sends each new one as it arrives. Send `devices` on WhatsApp to see the phone listed. Remove it with **Unlink this phone** or `unlink` on WhatsApp.

### Why syncing no longer needs a tap

- **Sent the moment a message arrives.** The SMS receiver stores the message and tries to send it straight away, while the phone is awake because of the SMS. If that cannot finish, a background job takes over.
- **No jobs stuck behind each other.** A queued sync replaces the one before it, because every run sends everything that is waiting. Earlier versions appended jobs, so a failed attempt waiting on a long retry delay could hold newer messages back.
- **A 15 minute safety net.** Every 15 minutes (the shortest Android allows) the app looks at the inbox for anything it missed and sends it. After the first pass this only looks at the last few days, so it costs almost nothing.
- **Restart proof.** After a reboot or an app update the schedule starts again by itself.
- **"Congratulations!" receipts are included.** Messages that begin with `Congratulations!` before the code were previously not recognised and never synced.
- **One run at a time.** Concurrent runs wait for each other instead of sending the same batch twice.
- **Fuliza messages are kept.** A Fuliza message carries the same code as the payment it topped up. Earlier versions stored messages by code alone and dropped the second one. Messages are now stored by code plus a fingerprint of the text, and the old queue is upgraded automatically.
- **One odd message cannot block the rest.** If the server rejects a batch as unreadable, the app splits it until it finds the one bad message and skips only that one.

### Keeping it running

Some phones stop background apps aggressively, especially Tecno, Infinix, itel, Xiaomi, Oppo, Vivo and Huawei. The **Keep it running** section of the app has buttons for the two settings that matter:

- **Allow background running** asks Android to exempt PesaSync from battery optimisation.
- **Auto-start settings** opens the phone's Auto-start or Protected apps list when the brand has one. Switch PesaSync on there.

Do not use **Force stop**: Android then ignores the app until you open it again.

## Build

You need JDK 17, the Android SDK command-line tools with platform 35 and build-tools 35.0.0, and a phone running Android 8.0 or newer.

```sh
git clone https://github.com/mosesamwoma/PesaSync.git
cd PesaSync
sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.0"
```

Point Gradle at the SDK with `ANDROID_HOME` or `sdk.dir=/path/to/Android/Sdk` in `local.properties`. For the optional server sync, set these in `gradle.properties`:

```
pesapilotUrl=https://your-domain
pesapilotWhatsapp=254700000000
```

The address must be HTTPS. With the WhatsApp number (digits only, no plus) the link screen shows a button that opens the chat with `link` typed. CSV export works whatever you put here.

```sh
./gradlew :app:assembleDebug     # app/build/outputs/apk/debug/app-debug.apk
./gradlew :app:installDebug      # to a USB-connected phone
./gradlew :app:assembleRelease   # unsigned; sign with your own keystore before sharing
```

Keep the keystore safe and out of git. The same one is needed for every future update.

## Install on a phone

1. Open the APK and allow installing from this source.
2. Open PesaSync and tap **Allow SMS access**.
3. On Android 13 and newer, an app installed from a file can be blocked from SMS access. Open **Settings, Apps, PesaSync**, tap the three dots, choose **Allow restricted settings**, and try again.
4. Open the app once after installing or updating. Android does not deliver messages to an app that has never been opened.

## How sync behaves

- A message the server accepts is marked sent. One it says is not a transaction (a failed payment, a balance check) is marked skipped and not resent.
- No connection, a busy server (429) or a server error (5xx) stops the run and it is retried with a short growing delay.
- If the server rejects the content of a batch (400, 413 or 422), the batch is split in halves until the bad message is found and only that message is skipped.
- Any other refusal (403, 404 and so on) means the server address or setup is wrong, so everything stays queued and is retried.
- A 401 means the phone was unlinked. The app clears its key and says so.
- If the account is full, syncing pauses and the screen says why.
- The app refuses to send anything unless the server address starts with `https://`.

## Privacy and security

- Permissions: `RECEIVE_SMS` and `READ_SMS`, `INTERNET` and `ACCESS_NETWORK_STATE`, plus `RECEIVE_BOOT_COMPLETED` (restart the schedule) and `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` (the background-running button). No contacts, location, storage or notification permissions. The CSV is written through Android's save-file picker, so the app has no storage access.
- Messages from other senders are dropped in memory. The sender must be exactly `MPESA` or `M-PESA`.
- The local queue is encrypted with a key held in the Android Keystore. The device key is stored encrypted. Backups and device transfer are off, and the app trusts only the system certificate store (no user-added certificates, no cleartext).
- A device key can only add M-Pesa messages and read its own sync status. If the phone is lost, send `unlink` on WhatsApp and it stops working at once.
- Traffic is HTTPS only, redirects are not followed, and replies are size-limited.
- In the CSV, any field that starts with `=`, `+`, `-`, `@` or a control character gets a leading apostrophe so a spreadsheet cannot run it as a formula.
- Anyone can send an SMS that looks like M-Pesa, so the server cannot prove a message is genuine. The effect is limited to that user's own numbers.

## Release signing

Copy `keystore.properties.example` to `keystore.properties`, fill in your keystore path, passwords and alias, and run `./gradlew :app:assembleRelease`. The signed APK appears in `app/build/outputs/apk/release/`. Without that file the release build is left unsigned. Never commit the keystore or `keystore.properties`.

## Testing

The pure logic (sender filter, code extraction including `Congratulations!`, CSV writing, link codes, JSON, multi-part merging) was compiled with Kotlin 2.0.21 and checked, and a CSV written by the app's own writer loaded in PesaPilot with identical transactions, amounts and fees. The rest of the sources were compiled against the Android API.

Not covered: running on a physical phone. Check on your own handset that a test payment arrives in the dashboard export and, if linked, on WhatsApp within seconds, and that it still does after the phone has been idle overnight.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| Permission cannot be allowed | Allow restricted settings (see Install) |
| Messages arrive late | Use **Allow background running** and **Auto-start settings** in the app, and do not Force stop |
| Export says the file could not be saved | Choose another place, such as Downloads |
| "That code is wrong or has expired" | Codes work once for 10 minutes; send `link` for a new one |
| "Could not reach the server" | Check the internet and that `pesapilotUrl` is the right HTTPS address |
| Many messages show as skipped | Failed payments and balance checks are not transactions; that is normal |
| Link refused: maximum phones | An account can have 5 phones; send `unlink` on WhatsApp first |

## Not covered

- iPhone: iOS gives apps no access to SMS.
- Google Play: Google restricts SMS permissions and a read-only tracker is commonly refused. Distribute the signed APK directly.
