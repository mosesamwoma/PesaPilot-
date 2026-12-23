package com.pesapilot.sync

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.DocumentsContract
import android.provider.Settings
import android.text.InputType
import android.text.TextWatcher
import android.util.TypedValue
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import java.io.IOException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private val background: ExecutorService = Executors.newSingleThreadExecutor()
    private val handler = Handler(Looper.getMainLooper())
    private lateinit var root: LinearLayout
    private lateinit var settings: AppSettings
    private var busy = false
    private var message: String? = null
    private var inboxCount = -1
    private var pendingMode = ExportMode.ALL
    private var accountSessionToken: String? = null
    private var accountSummary: AccountSummary? = null
    private var accountLoading = false
    private var accountError: String? = null

    private var lastSignature = ""

    private fun signature(): String {
        val counts = Store.get(this).counts()
        return listOf(
            settings.isLinked(), counts.pending, counts.sent, counts.unreadable, settings.lastSyncMs,
            settings.lastError, settings.storageFull, settings.lastAutoExportMs, settings.exportError,
            settings.exportTreeUri
        ).joinToString("|")
    }

    private val refresh = object : Runnable {
        override fun run() {
            if (hasSmsPermission() && !busy) {
                val now = signature()
                if (now != lastSignature) render()
            }
            handler.postDelayed(this, 3000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = AppSettings(this)
        val scroll = ScrollView(this)
        root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setPadding(dp(24), dp(32), dp(24), dp(32))
        scroll.addView(root, ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        setContentView(scroll)
    }

    override fun onResume() {
        super.onResume()
        render()
        if (accountSessionToken != null && accountSummary == null && !accountLoading) loadAccountSummary()
        catchUp()
        refreshInboxCount()
        handler.postDelayed(refresh, 3000)
    }

    override fun onPause() {
        handler.removeCallbacks(refresh)
        super.onPause()
    }

    override fun onDestroy() {
        background.shutdown()
        super.onDestroy()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        render()
        catchUp()
        refreshInboxCount()
    }

    @Deprecated("Framework result callback, used for the save-file picker")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQUEST_TREE) {
            if (resultCode == RESULT_OK) saveFolder(data?.data)
            return
        }
        if (requestCode == REQUEST_DATA) {
            if (resultCode == RESULT_OK) saveServerData(data?.data)
            return
        }
        if (requestCode != REQUEST_EXPORT || resultCode != RESULT_OK) return
        val target = data?.data ?: return
        val mode = pendingMode
        val appContext = applicationContext
        busy = true
        message = "Saving your M-Pesa messages..."
        render()
        background.execute {
            val appSettings = AppSettings(appContext)
            val since = if (mode == ExportMode.NEW) appSettings.lastExportMs else 0L
            val outcome = try {
                val result = CsvExport.write(appContext, target, since)
                if (result.newestMs > appSettings.lastExportMs) appSettings.lastExportMs = result.newestMs
                appSettings.lastExportCount = result.rows
                if (result.rows == 0) "Saved. There were no new M-Pesa messages to add."
                else "Saved ${result.rows} M-Pesa messages. Copy the file into the data/raw folder of PesaPilot- on your computer."
            } catch (e: Exception) {
                "The file could not be saved. Pick another place, such as Downloads, and try again."
            }
            runOnUiThread {
                busy = false
                message = outcome
                render()
            }
        }
    }

    private fun catchUp() {
        if (!hasSmsPermission()) return
        val appContext = applicationContext
        background.execute {
            val current = AppSettings(appContext)
            Scheduler.ensure(appContext)
            if (current.isLinked()) {
                InboxScanner.scan(appContext)
                Scheduler.syncSoon(appContext)
            }
            if (current.autoExportEnabled) AutoExport.run(appContext)
        }
    }

    private fun chooseFolder() {
        try {
            val intent = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
            intent.addFlags(
                Intent.FLAG_GRANT_READ_URI_PERMISSION or
                    Intent.FLAG_GRANT_WRITE_URI_PERMISSION or
                    Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
            )
            startActivityForResult(intent, REQUEST_TREE)
        } catch (e: ActivityNotFoundException) {
            message = "This phone has no folder picker. Use the manual export instead."
            render()
        }
    }

    private fun saveFolder(uri: Uri?) {
        if (uri == null) return
        try {
            contentResolver.takePersistableUriPermission(
                uri,
                Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
            )
        } catch (e: SecurityException) {
            message = "Android would not keep access to that folder. Pick a different one."
            render()
            return
        }
        val previous = settings.exportTreeUri
        if (previous != null && previous != uri.toString()) {
            try {
                contentResolver.releasePersistableUriPermission(
                    Uri.parse(previous),
                    Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                )
            } catch (e: Exception) {
            }
        }
        settings.exportTreeUri = uri.toString()
        Scheduler.ensure(applicationContext)
        message = "Auto-save is on. Your CSV will refresh by itself in that folder."
        render()
        val appContext = applicationContext
        background.execute { AutoExport.run(appContext) }
    }

    private fun stopAutoSave() {
        val previous = settings.exportTreeUri
        if (previous != null) {
            try {
                contentResolver.releasePersistableUriPermission(
                    Uri.parse(previous),
                    Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                )
            } catch (e: Exception) {
            }
        }
        settings.exportTreeUri = null
        message = "Auto-save is off."
        render()
    }

    private fun refreshInboxCount() {
        if (!hasSmsPermission()) return
        val appContext = applicationContext
        background.execute {
            val count = try {
                CsvExport.countMessages(appContext)
            } catch (e: Exception) {
                -1
            }
            runOnUiThread {
                inboxCount = count
                if (!busy) render()
            }
        }
    }

    private fun startExport(mode: ExportMode) {
        pendingMode = mode
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT)
        intent.addCategory(Intent.CATEGORY_OPENABLE)
        intent.type = "text/csv"
        intent.putExtra(Intent.EXTRA_TITLE, CsvExport.suggestedName(mode))
        try {
            startActivityForResult(intent, REQUEST_EXPORT)
        } catch (e: ActivityNotFoundException) {
            message = "This phone has no file picker. Install Files by Google and try again."
            render()
        }
    }

    private fun startDataExport() {
        val stamp = SimpleDateFormat("yyyyMMdd-HHmm", Locale.US)
        stamp.timeZone = TimeZone.getTimeZone("Africa/Nairobi")
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT)
        intent.addCategory(Intent.CATEGORY_OPENABLE)
        intent.type = "application/json"
        intent.putExtra(Intent.EXTRA_TITLE, "pesapilot-data-" + stamp.format(Date()) + ".json")
        try {
            startActivityForResult(intent, REQUEST_DATA)
        } catch (e: ActivityNotFoundException) {
            message = "This phone has no file picker. Install Files by Google and try again."
            render()
        }
    }

    private fun saveServerData(target: Uri?) {
        if (target == null) return
        val appContext = applicationContext
        busy = true
        message = "Downloading your PesaPilot- data..."
        render()
        background.execute {
            val outcome = downloadServerData(appContext, target)
            runOnUiThread {
                busy = false
                message = outcome
                render()
            }
        }
    }

    private fun downloadServerData(appContext: Context, target: Uri): String {
        val session = accountSessionToken
        val key = AppSettings(appContext).deviceKey()
        if (session == null && key == null) return "Sign in or link this phone to download your data."
        var status = -1
        try {
            val stream = appContext.contentResolver.openOutputStream(target, "wt")
                ?: return "The file could not be saved. Pick another place, such as Downloads, and try again."
            stream.use {
                val api = ApiClient(BuildConfig.SERVER_URL, 15000, 120000)
                status = when {
                    session != null -> api.downloadAccountExport(session, it)
                    key != null -> api.downloadExport(key, it)
                    else -> return "Sign in or link this phone to download your data."
                }
            }
        } catch (e: Exception) {
            status = -1
        }
        if (status != 200) {
            try {
                DocumentsContract.deleteDocument(appContext.contentResolver, target)
            } catch (e: Exception) {
            }
        }
        return when (status) {
            200 -> "Saved. The file holds your transactions, budgets and settings from PesaPilot-."
            401 -> if (session != null) {
                "Your private account link has expired. Sign out and sign in again to download your data."
            } else {
                "This phone is no longer linked. Link it again to download your data."
            }
            429 -> "You have downloaded your data a few times already. Try again in an hour."
            0, -1 -> "Could not download your data. Check your internet connection and try again."
            else -> "Could not download your data. Try again in a moment."
        }
    }

    private fun openWhatsApp() {
        val number = BuildConfig.WHATSAPP_NUMBER
        if (number.isEmpty()) return
        val uri = Uri.parse("https://wa.me/$number?text=link")
        val official = Intent(Intent.ACTION_VIEW, uri)
        official.setPackage("com.whatsapp")
        try {
            startActivity(official)
            return
        } catch (e: ActivityNotFoundException) {
        }
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        } catch (e: ActivityNotFoundException) {
            message = "WhatsApp is not installed on this phone."
            render()
        }
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private fun hasSmsPermission(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.RECEIVE_SMS) == PackageManager.PERMISSION_GRANTED &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.READ_SMS) == PackageManager.PERMISSION_GRANTED

    private fun ignoringBatteryLimits(): Boolean {
        val power = getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return false
        return power.isIgnoringBatteryOptimizations(packageName)
    }

    private fun label(text: String, size: Float = 16f, color: Int? = null, bold: Boolean = false): TextView {
        val view = TextView(this)
        view.text = text
        view.setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        if (color != null) view.setTextColor(color)
        if (bold) view.setTypeface(view.typeface, Typeface.BOLD)
        val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        params.topMargin = dp(12)
        view.layoutParams = params
        return view
    }

    private fun heading(text: String): TextView {
        val view = label(text, 20f, null, true)
        (view.layoutParams as LinearLayout.LayoutParams).topMargin = dp(28)
        return view
    }

    private fun action(text: String, enabled: Boolean = true, onClick: () -> Unit): Button {
        val button = Button(this)
        button.text = text
        button.isEnabled = enabled
        button.setOnClickListener { onClick() }
        val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        params.topMargin = dp(12)
        button.layoutParams = params
        return button
    }

    private fun color(id: Int): Int = ContextCompat.getColor(this, id)

    private fun render() {
        lastSignature = signature()
        root.removeAllViews()
        root.addView(label("PesaPilot-", 28f, null, true))
        val note = message
        if (note != null) root.addView(label(note, 15f, color(R.color.good)))
        showAccount()
        if (!hasSmsPermission()) {
            showPermission()
            return
        }
        showExport()
        showKeepRunning()
        if (settings.isLinked()) showLinked() else showLink()
    }

    private fun showAccount() {
        root.addView(heading("Your PesaPilot- account"))
        val session = accountSessionToken
        if (session == null) {
            root.addView(
                label(
                    "Send \"dashboard\" to PesaPilot- on WhatsApp, then copy the private link from the reply and paste it here. " +
                        "The link can only be used once and expires.",
                    14f,
                    color(R.color.muted)
                )
            )
            accountError?.let { root.addView(label(it, 14f, color(R.color.bad))) }
            val input = EditText(this)
            input.hint = "Paste your private WhatsApp link"
            input.inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_URI or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            input.setSingleLine(true)
            input.isEnabled = !busy
            val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            params.topMargin = dp(12)
            input.layoutParams = params
            root.addView(input)
            root.addView(action(if (busy) "Please wait..." else "Sign in", !busy) {
                val token = dashboardToken(input.text.toString())
                if (token == null) {
                    accountError = "Paste the complete private link from the WhatsApp reply."
                    render()
                } else {
                    signInToAccount(token)
                }
            })
            return
        }

        when {
            accountLoading -> root.addView(label("Loading your account summary...", 14f, color(R.color.muted)))
            accountError != null -> root.addView(label(accountError!!, 14f, color(R.color.bad)))
            accountSummary != null -> {
                val summary = accountSummary!!
                root.addView(label("Transactions stored: ${summary.transactions}", 16f, null))
                if (summary.transactions > 0) {
                    root.addView(label("From: ${summary.firstTransaction?.take(10) ?: "Unavailable"}", 14f, color(R.color.muted)))
                    root.addView(label("To: ${summary.lastTransaction?.take(10) ?: "Unavailable"}", 14f, color(R.color.muted)))
                }
            }
        }
        root.addView(action("Refresh account", !busy && !accountLoading) { loadAccountSummary() })
        root.addView(action("Download my data (JSON)", !busy && !accountLoading) { startDataExport() })
        root.addView(action("Delete everything", !busy && !accountLoading) { confirmAccountDeletion() })
        root.addView(action("Sign out", !busy && !accountLoading) {
            accountSessionToken = null
            accountSummary = null
            accountError = null
            render()
        })
    }

    private fun dashboardToken(value: String): String? {
        val trimmed = value.trim()
        val candidate = if (trimmed.contains("#")) {
            val fragment = Uri.parse(trimmed).fragment ?: return null
            if (!fragment.startsWith("t=")) return null
            fragment.removePrefix("t=")
        } else {
            trimmed
        }
        return candidate.takeIf { Regex("[A-Za-z0-9_-]{20,200}").matches(it) }
    }

    private fun signInToAccount(token: String) {
        busy = true
        accountError = null
        render()
        background.execute {
            val result = try {
                ApiClient(BuildConfig.SERVER_URL).exchangeAccountLink(token)
            } catch (e: Exception) {
                null
            }
            val session = if (result?.code == 200) ResponseParse.sessionToken(result.body) else null
            runOnUiThread {
                busy = false
                when {
                    session != null -> {
                        accountSessionToken = session
                        accountSummary = null
                        accountError = null
                        render()
                        loadAccountSummary()
                    }
                    result == null || result.code == 0 ->
                        accountError = "Could not reach the server. Check your connection and try again."
                    result.code == 401 ->
                        accountError = "That link is invalid, already used, or expired. Send \"dashboard\" on WhatsApp for a new one."
                    result.code == 429 ->
                        accountError = "Too many sign-in attempts. Wait a few minutes and try again."
                    else ->
                        accountError = "Could not sign in (server response ${result.code}). Try again."
                }
                render()
            }
        }
    }

    private fun loadAccountSummary() {
        val session = accountSessionToken ?: return
        if (accountLoading) return
        accountLoading = true
        accountError = null
        render()
        background.execute {
            val result = try {
                ApiClient(BuildConfig.SERVER_URL).accountSummary(session)
            } catch (e: Exception) {
                null
            }
            val summary = if (result?.code == 200) ResponseParse.accountSummary(result.body) else null
            runOnUiThread {
                accountLoading = false
                if (accountSessionToken != session) return@runOnUiThread
                when {
                    summary != null -> accountSummary = summary
                    result == null || result.code == 0 ->
                        accountError = "Could not load your account summary. Check your connection and refresh."
                    result.code == 401 -> {
                        accountSessionToken = null
                        accountSummary = null
                        accountError = "Your private account link expired. Send \"dashboard\" on WhatsApp and sign in again."
                    }
                    else -> accountError = "Could not load your account summary (server response ${result.code})."
                }
                render()
            }
        }
    }

    private fun confirmAccountDeletion() {
        val input = EditText(this)
        input.hint = "Type DELETE to confirm"
        input.inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS
        input.setSingleLine(true)
        val dialog = AlertDialog.Builder(this)
            .setTitle("Delete your PesaPilot- account?")
            .setMessage("This permanently deletes your account, transactions, budgets and linked phones.")
            .setView(input)
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Delete everything", null)
            .create()
        dialog.setOnShowListener {
            val delete = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
            delete.isEnabled = false
            input.addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
                override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {
                    delete.isEnabled = s.toString() == "DELETE"
                }
                override fun afterTextChanged(s: android.text.Editable?) = Unit
            })
            delete.setOnClickListener {
                if (input.text.toString() == "DELETE") {
                    dialog.dismiss()
                    deleteAccount()
                }
            }
        }
        dialog.show()
    }

    private fun deleteAccount() {
        val session = accountSessionToken ?: return
        busy = true
        message = "Deleting your account..."
        render()
        val appContext = applicationContext
        background.execute {
            val result = try {
                ApiClient(BuildConfig.SERVER_URL).deleteAccount(session)
            } catch (e: Exception) {
                null
            }
            val deleted = result?.code == 200 && ResponseParse.accountDeleted(result.body)
            runOnUiThread {
                busy = false
                if (accountSessionToken != session) return@runOnUiThread
                if (deleted) {
                    accountSessionToken = null
                    accountSummary = null
                    accountError = null
                    settings.clearLink()
                    Store.get(appContext).clear()
                    Scheduler.cancelAll(appContext)
                    Scheduler.ensure(appContext)
                    message = "Your account and server data have been deleted."
                } else {
                    message = null
                    if (result?.code == 401) {
                        accountSessionToken = null
                        accountSummary = null
                    }
                    accountError = when {
                        result == null || result.code == 0 ->
                            "Could not confirm account deletion. Request a fresh account link to check the account status."
                        result.code == 401 ->
                            "Your private account link expired. Sign in again and retry."
                        result.code == 400 ->
                            "The server could not confirm the deletion. Try again."
                        else ->
                            "Could not delete your account (server response ${result.code}). Try again."
                    }
                }
                render()
            }
        }
    }

    private fun showPermission() {
        root.addView(
            label(
                "PesaPilot- needs permission to read your M-Pesa messages. Only messages from MPESA are used. " +
                    "Every other message stays untouched and is never stored or sent.",
                16f,
                null
            )
        )
        root.addView(action("Allow SMS access") {
            ActivityCompat.requestPermissions(
                this,
                arrayOf(Manifest.permission.RECEIVE_SMS, Manifest.permission.READ_SMS),
                1
            )
        })
        root.addView(
            label(
                "On Android 13 and newer, an app installed from a file may be blocked from SMS access. If the " +
                    "permission cannot be allowed, open App info, tap the three dots and choose Allow restricted settings.",
                14f,
                color(R.color.muted)
            )
        )
        root.addView(action("Open app settings") {
            try {
                startActivity(
                    Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName"))
                )
            } catch (e: ActivityNotFoundException) {
                message = "Open the phone settings and find PesaPilot- under Apps."
                render()
            }
        })
        if (settings.isLinked()) root.addView(unlinkButton())
    }

    private fun showExport() {
        root.addView(heading("Your M-Pesa messages"))
        val found = if (inboxCount < 0) "Counting your M-Pesa messages..." else "$inboxCount M-Pesa messages on this phone"
        root.addView(label(found, 16f, null))
        val last = settings.lastExportMs
        if (last > 0L) {
            val when_ = SimpleDateFormat("d MMM yyyy, HH:mm", Locale.getDefault()).format(Date(last))
            root.addView(label("Last export covered messages up to $when_ (${settings.lastExportCount} saved).", 14f, color(R.color.muted)))
        }
        root.addView(action("Export all M-Pesa messages (CSV)", !busy) { startExport(ExportMode.ALL) })
        root.addView(action("Export only new messages since last export", !busy && last > 0L) { startExport(ExportMode.NEW) })
        root.addView(
            label(
                "The file stays on your phone until you move it. Copy it into the data/raw folder of PesaPilot- on " +
                    "your computer and the dashboard reads it. Exporting never sends anything to a server.",
                14f,
                color(R.color.muted)
            )
        )
        showAutoSave()
    }

    private fun showAutoSave() {
        root.addView(heading("Automatic CSV (no tapping)"))
        val folder = settings.exportTreeUri
        if (folder == null) {
            root.addView(
                label(
                    "Pick a folder once and PesaPilot- keeps ${AutoExport.FILE_NAME} up to date inside it after every " +
                        "new M-Pesa message. Point Syncthing, Google Drive or OneDrive at that folder and it lands in " +
                        "data/raw on your computer by itself.",
                    14f,
                    color(R.color.muted)
                )
            )
            root.addView(action("Choose auto-save folder", !busy) { chooseFolder() })
            return
        }
        val last = settings.lastAutoExportMs
        val stamp = if (last == 0L) "not yet" else SimpleDateFormat("d MMM yyyy, HH:mm", Locale.getDefault()).format(Date(last))
        root.addView(label("Auto-save is on. Last refreshed: $stamp (${settings.lastAutoExportCount} messages).", 15f, color(R.color.good)))
        val problem = settings.exportError
        if (problem != null) root.addView(label(problem, 15f, color(R.color.bad)))
        root.addView(action("Change folder", !busy) { chooseFolder() })
        root.addView(action("Turn auto-save off", !busy) { stopAutoSave() })
    }

    private fun showKeepRunning() {
        root.addView(heading("Keep it running"))
        val allowed = ignoringBatteryLimits()
        root.addView(
            label(
                if (allowed) "Background running is allowed."
                else "Your phone may pause PesaPilot- in the background, which delays new messages.",
                16f,
                if (allowed) color(R.color.good) else color(R.color.bad)
            )
        )
        if (!allowed) root.addView(action("Allow background running") { requestBatteryExemption() })
        root.addView(action("Auto-start settings") { openAutoStart() })
        root.addView(
            label(
                "Tecno, Infinix, itel, Xiaomi, Oppo, Vivo and Huawei phones also have an Auto-start or " +
                    "Protected apps list: switch PesaPilot- on there. Do not use Force stop, because Android then ignores " +
                    "PesaPilot- until you open it again.",
                14f,
                color(R.color.muted)
            )
        )
    }

    private fun requestBatteryExemption() {
        try {
            startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
            return
        } catch (e: Exception) {
        }
        try {
            startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
        } catch (e: Exception) {
            message = "Open the phone settings, find Battery, and allow PesaPilot- to run in the background."
            render()
        }
    }

    private fun openAutoStart() {
        val screens = listOf(
            ComponentName("com.transsion.phonemaster", "com.cyin.himgr.autostart.AutoStartActivity"),
            ComponentName("com.miui.securitycenter", "com.miui.permcenter.autostart.AutoStartManagementActivity"),
            ComponentName("com.coloros.safecenter", "com.coloros.safecenter.permission.startup.StartupAppListActivity"),
            ComponentName("com.oppo.safe", "com.oppo.safe.permission.startup.StartupAppListActivity"),
            ComponentName("com.vivo.permissionmanager", "com.vivo.permissionmanager.activity.BgStartUpManagerActivity"),
            ComponentName("com.huawei.systemmanager", "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity")
        )
        for (screen in screens) {
            try {
                startActivity(Intent().setComponent(screen))
                return
            } catch (e: Exception) {
            }
        }
        try {
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
        } catch (e: Exception) {
            message = "Open the phone settings and find PesaPilot- under Apps."
            render()
        }
    }

    private fun showLink() {
        root.addView(heading("PesaPilot- on WhatsApp (optional)"))
        val notice = settings.notice
        if (notice != null) root.addView(label(notice, 15f, color(R.color.bad)))
        root.addView(
            label(
                "You do not need this to export your CSV. Link only if you also want to ask questions about your " +
                    "money on WhatsApp. New messages are then sent automatically.",
                14f,
                color(R.color.muted)
            )
        )
        root.addView(
            label(
                "1. On WhatsApp, send \"link\" to PesaPilot- and enter your PIN.\n" +
                    "2. Type the code you receive here.",
                16f,
                null
            )
        )
        if (BuildConfig.WHATSAPP_NUMBER.isNotEmpty()) {
            root.addView(action("Open WhatsApp and ask for my code") { openWhatsApp() })
        }
        val input = EditText(this)
        input.hint = "XXXX-XXXX-XX"
        input.inputType = InputType.TYPE_CLASS_TEXT or
            InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS or
            InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
        input.setSingleLine(true)
        input.isEnabled = !busy
        val inputParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        inputParams.topMargin = dp(16)
        input.layoutParams = inputParams
        root.addView(input)
        root.addView(action(if (busy) "Please wait..." else "Link this phone", !busy) {
            val code = LinkCode.normalize(input.text.toString())
            if (code == null) {
                message = "That code does not look right. It has 10 letters and numbers, like ABCD-EFGH-JK."
                render()
            } else {
                startLink(code)
            }
        })
    }

    private fun startLink(code: String) {
        busy = true
        message = "Linking..."
        settings.notice = null
        render()
        val appContext = applicationContext
        background.execute {
            val name = (Build.MANUFACTURER + " " + Build.MODEL).trim().take(60)
            val result = try {
                ApiClient(BuildConfig.SERVER_URL).link(code, name)
            } catch (e: Exception) {
                null
            }
            val outcome: String = try {
                when {
                    result == null || result.code == 0 -> "Could not reach the server. Check your internet connection and try again."
                    result.code == 200 -> {
                        val key = ResponseParse.deviceKey(result.body)
                        if (key == null) {
                            "The server gave an unexpected reply. Try again."
                        } else {
                            AppSettings(appContext).saveLink(key, name)
                            try {
                                InboxScanner.scan(appContext, true)
                                AppSettings(appContext).scanned = true
                            } catch (e: Exception) {
                            }
                            Scheduler.schedulePeriodic(appContext)
                            Scheduler.syncSoon(appContext)
                            "Linked. Importing your M-Pesa history now."
                        }
                    }
                    result.code == 401 -> "That code is wrong or has expired. Send \"link\" on WhatsApp for a new one."
                    result.code == 409 -> ResponseParse.detail(result.body) ?: "This account cannot link another phone."
                    result.code == 429 -> "Too many attempts. Wait a few minutes and try again."
                    else -> "The server could not link this phone (code ${result.code})."
                }
            } catch (e: Exception) {
                "Something went wrong while linking. Try again in a moment."
            }
            runOnUiThread {
                busy = false
                message = outcome
                render()
            }
        }
    }

    private fun showLinked() {
        root.addView(heading("PesaPilot- on WhatsApp"))
        val store = Store.get(this)
        val counts = store.counts()
        val last = settings.lastSyncMs
        root.addView(label("Linked as " + settings.deviceName(), 17f, color(R.color.good), true))
        root.addView(
            label(
                "Last sync: " + (if (last == 0L) "not yet" else SimpleDateFormat("d MMM yyyy, HH:mm", Locale.getDefault()).format(Date(last))),
                16f,
                null
            )
        )
        root.addView(label("Waiting to send: ${counts.pending}", 16f, null))
        root.addView(label("Sent to PesaPilot-: ${counts.sent}", 16f, null))
        root.addView(label("Skipped (not transactions): ${counts.unreadable}", 16f, color(R.color.muted)))
        val problem = settings.lastError
        if (settings.storageFull) {
            root.addView(label("Your PesaPilot- account has reached its transaction limit, so syncing is paused.", 15f, color(R.color.bad)))
        } else if (problem != null) {
            root.addView(label(problem, 15f, color(R.color.bad)))
        }
        root.addView(action("Sync now", !busy) { syncNow() })
        root.addView(action("Download my data (JSON)", !busy) { startDataExport() })
        root.addView(unlinkButton())
    }

    private fun syncNow() {
        busy = true
        message = "Checking your messages..."
        render()
        val appContext = applicationContext
        background.execute {
            val outcome = try {
                InboxScanner.scan(appContext, true)
                when (SyncEngine.run(appContext)) {
                    SyncOutcome.OK -> "Everything is sent."
                    SyncOutcome.RETRY -> {
                        Scheduler.syncSoon(appContext)
                        "Could not finish now. PesaPilot- will keep trying by itself."
                    }
                    SyncOutcome.FULL -> "Your account has reached its transaction limit."
                    SyncOutcome.UNLINKED -> "This phone was unlinked."
                    SyncOutcome.NOT_LINKED -> "This phone is not linked."
                }
            } catch (e: Exception) {
                "Something went wrong. Try again in a moment."
            }
            runOnUiThread {
                busy = false
                message = outcome
                render()
            }
        }
    }

    private fun unlinkButton(): Button = action("Unlink this phone") {
        AlertDialog.Builder(this)
            .setTitle("Unlink this phone?")
            .setMessage("PesaPilot- will stop sending new M-Pesa messages to WhatsApp and clear its local copy. Your PesaPilot- account data stays. CSV export keeps working.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Unlink") { _, _ -> unlink() }
            .show()
    }

    private fun unlink() {
        val appContext = applicationContext
        background.execute {
            val key = AppSettings(appContext).deviceKey()
            if (key != null) {
                try {
                    ApiClient(BuildConfig.SERVER_URL).unlink(key)
                } catch (e: IOException) {
                }
            }
            AppSettings(appContext).clearLink()
            Store.get(appContext).clear()
            Scheduler.cancelAll(appContext)
            Scheduler.ensure(appContext)
            runOnUiThread {
                message = "This phone is unlinked."
                render()
            }
        }
    }

    companion object {
        private const val REQUEST_EXPORT = 4711
        private const val REQUEST_TREE = 4712
        private const val REQUEST_DATA = 4713
    }
}
