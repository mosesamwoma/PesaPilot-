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
./gradlew :app:assembleDebug
```

To install it on a USB-connected phone with USB debugging enabled:

```sh
./gradlew :app:installDebug
```

The debug APK is written to `app/build/outputs/apk/debug/app-debug.apk`. For a release variant, run `./gradlew :app:assembleRelease`; this creates an unsigned APK at `app/build/outputs/apk/release/app-release-unsigned.apk`. Do not distribute the unsigned APK. A release build must be signed with your own keystore before sharing.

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
