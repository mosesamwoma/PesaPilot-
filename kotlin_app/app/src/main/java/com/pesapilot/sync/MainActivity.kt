package com.pesapilot.sync

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.DocumentsContract
import android.provider.Settings
import android.text.InputFilter
import android.text.InputType
import android.text.TextWatcher
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.ViewGroup
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private enum class AppTab(val title: String) {
        HOME("Home"),
        ACCOUNT("Account"),
        SYNC("Sync"),
        SETTINGS("Settings")
    }

    private val background: ExecutorService = Executors.newSingleThreadExecutor()
    private val pinRunner: ExecutorService = Executors.newSingleThreadExecutor()
    private val handler = Handler(Looper.getMainLooper())
    private lateinit var root: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var navigation: LinearLayout
    private lateinit var settings: AppSettings
    private var selectedTab = AppTab.HOME
    private var busy = false
    private var message: String? = null
    private var inboxCount = -1
    private var pendingMode = ExportMode.ALL
    private var accountSessionToken: String? = null
    private var accountSummary: AccountSummary? = null
    private var accountLoading = false
    private var accountError: String? = null
    private var accountLinkDraft = ""
    private var linkCodeDraft = ""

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

        val shell = LinearLayout(this)
        shell.orientation = LinearLayout.VERTICAL
        shell.setBackgroundColor(color(R.color.app_background))

        scroll = ScrollView(this)
        scroll.isFillViewport = true
        scroll.clipToPadding = false
        root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setPadding(dp(18), dp(20), dp(18), dp(20))
        root.setBackgroundColor(color(R.color.app_background))
        scroll.addView(root, ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        shell.addView(scroll, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))

        val bottomBar = LinearLayout(this)
        bottomBar.orientation = LinearLayout.VERTICAL
        bottomBar.setBackgroundColor(color(R.color.card))
        val divider = View(this)
        divider.setBackgroundColor(color(R.color.card_border))
        bottomBar.addView(divider, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1)))
        navigation = LinearLayout(this)
        navigation.orientation = LinearLayout.HORIZONTAL
        navigation.setPadding(dp(8), dp(6), dp(8), dp(6))
        bottomBar.addView(navigation, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(64)))
        shell.addView(bottomBar, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        ViewCompat.setOnApplyWindowInsetsListener(shell) { _, insets ->
            val systemBars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            root.setPadding(
                dp(18) + systemBars.left,
                dp(20) + systemBars.top,
                dp(18) + systemBars.right,
                dp(20)
            )
            bottomBar.setPadding(systemBars.left, 0, systemBars.right, systemBars.bottom)
            insets
        }

        setContentView(shell)
        ViewCompat.requestApplyInsets(shell)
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
        pinRunner.shutdown()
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
            try {
                val current = AppSettings(appContext)
                Scheduler.ensure(appContext)
                if (current.isLinked()) {
                    InboxScanner.scan(appContext)
                    Scheduler.syncSoon(appContext)
                }
                if (current.autoExportEnabled) AutoExport.run(appContext)
            } catch (e: Exception) {
                Log.w("PesaPilot", "Catch-up failed: ${e.javaClass.simpleName}")
            }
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
                if (status == 401 && session != null && key != null) status = api.downloadExport(key, it)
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
            401 -> if (key != null) {
                "This phone is no longer linked. Link it again to download your data."
            } else {
                "Your private account link has expired. Sign out and sign in again to download your data."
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

    private fun section(title: String): LinearLayout {
        val card = LinearLayout(this)
        card.orientation = LinearLayout.VERTICAL
        card.setPadding(dp(16), dp(6), dp(16), dp(16))
        card.background = GradientDrawable().apply {
            setColor(color(R.color.card))
            cornerRadius = dp(18).toFloat()
            setStroke(dp(1), color(R.color.card_border))
        }
        val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        params.topMargin = dp(14)
        root.addView(card, params)
        card.addView(label(title, 18f, null, true))
        return card
    }

    private fun action(text: String, enabled: Boolean = true, onClick: () -> Unit): Button {
        val button = Button(this)
        button.text = text
        button.isEnabled = enabled
        button.minimumHeight = dp(48)
        button.backgroundTintList = android.content.res.ColorStateList.valueOf(color(R.color.good))
        button.setTextColor(color(R.color.button_text))
        button.setOnClickListener { onClick() }
        val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        params.topMargin = dp(8)
        button.layoutParams = params
        return button
    }

    private fun destructiveAction(text: String, enabled: Boolean = true, onClick: () -> Unit): Button {
        return action(text, enabled, onClick).apply {
            backgroundTintList = android.content.res.ColorStateList.valueOf(color(R.color.bad))
        }
    }

    private fun color(id: Int): Int = ContextCompat.getColor(this, id)

    private fun keepDraft(input: EditText, onChange: (String) -> Unit) {
        input.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {
                onChange(s?.toString() ?: "")
            }
            override fun afterTextChanged(s: android.text.Editable?) = Unit
        })
    }

    private fun renderNavigation() {
        navigation.removeAllViews()
        for (tab in AppTab.values()) {
            val selected = selectedTab == tab
            val item = TextView(this)
            item.text = tab.title
            item.gravity = Gravity.CENTER
            item.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            item.setTextColor(color(if (selected) R.color.good else R.color.muted))
            item.isSelected = selected
            item.isClickable = true
            item.isFocusable = true
            item.contentDescription = tab.title
            item.background = GradientDrawable().apply {
                setColor(color(if (selected) R.color.nav_selected else R.color.card))
                cornerRadius = dp(14).toFloat()
            }
            val params = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f)
            params.setMargins(dp(4), 0, dp(4), 0)
            navigation.addView(item, params)
            item.setOnClickListener {
                if (selectedTab != tab) {
                    selectedTab = tab
                    message = null
                    scroll.scrollTo(0, 0)
                    render()
                }
            }
        }
    }

    private fun render() {
        lastSignature = signature()
        root.removeAllViews()
        root.addView(label("PesaPilot-", 26f, color(R.color.good), true))
        root.addView(label(selectedTab.title, 14f, color(R.color.muted)))
        val note = message
        if (note != null) root.addView(label(note, 15f, color(R.color.good)))
        when (selectedTab) {
            AppTab.HOME -> {
                if (settings.isLinked()) showUnlock()
                if (hasSmsPermission()) showExport() else showPermission()
            }
            AppTab.ACCOUNT -> {
                if (settings.isLinked()) showPin()
                showAccount()
            }
            AppTab.SYNC -> {
                if (!hasSmsPermission()) showPermission()
                else if (settings.isLinked()) showLinked() else showLink()
            }
            AppTab.SETTINGS -> showSettings()
        }
        renderNavigation()
    }

    private fun showSettings() {
        if (hasSmsPermission()) {
            val permissions = section("SMS access")
            permissions.addView(label("Enabled. Only messages from MPESA are used.", 14f, color(R.color.good)))
            permissions.addView(action("Manage app permissions") {
                try {
                    startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
                } catch (e: ActivityNotFoundException) {
                    message = "Open the phone settings and find PesaPilot- under Apps."
                    render()
                }
            })
        } else {
            showPermission()
        }
        showAutoSave()
        showKeepRunning()
    }

    private fun showAccount() {
        val card = section("Your PesaPilot- account")
        val session = accountSessionToken
        if (session == null) {
            card.addView(
                label(
                    "Send \"dashboard\" to PesaPilot- on WhatsApp, then copy the private link from the reply and paste it here. " +
                        "The link can only be used once and expires.",
                    14f,
                    color(R.color.muted)
                )
            )
            accountError?.let { card.addView(label(it, 14f, color(R.color.bad))) }
            val input = EditText(this)
            input.hint = "Paste your private WhatsApp link"
            input.inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_URI or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            input.setSingleLine(true)
            input.isEnabled = !busy
            input.setText(accountLinkDraft)
            keepDraft(input) { accountLinkDraft = it }
            val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            params.topMargin = dp(12)
            input.layoutParams = params
            card.addView(input)
            card.addView(action(if (busy) "Please wait..." else "Sign in", !busy) {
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
            accountLoading -> card.addView(label("Loading your account summary...", 14f, color(R.color.muted)))
            accountError != null -> card.addView(label(accountError!!, 14f, color(R.color.bad)))
            accountSummary != null -> {
                val summary = accountSummary!!
                card.addView(label("Transactions stored: ${summary.transactions}", 22f, color(R.color.good), true))
                if (summary.transactions > 0) {
                    card.addView(label("From: ${summary.firstTransaction?.take(10) ?: "Unavailable"}", 14f, color(R.color.muted)))
                    card.addView(label("To: ${summary.lastTransaction?.take(10) ?: "Unavailable"}", 14f, color(R.color.muted)))
                }
            }
        }
        card.addView(action("Refresh account", !busy && !accountLoading) { loadAccountSummary() })
        card.addView(action("Download my data (JSON)", !busy && !accountLoading) { startDataExport() })
        card.addView(destructiveAction("Delete everything", !busy && !accountLoading) { confirmAccountDeletion() })
        card.addView(action("Sign out", !busy && !accountLoading) {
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
                        accountLinkDraft = ""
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
        val card = section("SMS access needed")
        card.addView(
            label(
                "PesaPilot- needs permission to read your M-Pesa messages. Only messages from MPESA are used. " +
                    "Every other message stays untouched and is never stored or sent.",
                16f,
                null
            )
        )
        card.addView(action("Allow SMS access") {
            ActivityCompat.requestPermissions(
                this,
                arrayOf(Manifest.permission.RECEIVE_SMS, Manifest.permission.READ_SMS),
                1
            )
        })
        card.addView(
            label(
                "On Android 13 and newer, an app installed from a file may be blocked from SMS access. If the " +
                    "permission cannot be allowed, open App info, tap the three dots and choose Allow restricted settings.",
                14f,
                color(R.color.muted)
            )
        )
        card.addView(action("Open app settings") {
            try {
                startActivity(
                    Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName"))
                )
            } catch (e: ActivityNotFoundException) {
                message = "Open the phone settings and find PesaPilot- under Apps."
                render()
            }
        })
        if (settings.isLinked()) card.addView(unlinkButton())
    }

    private fun showExport() {
        val card = section("M-Pesa messages on this phone")
        val found = if (inboxCount < 0) "Counting your M-Pesa messages..." else "$inboxCount M-Pesa messages on this phone"
        card.addView(label(found, 18f, color(R.color.good), true))
        val last = settings.lastExportMs
        if (last > 0L) {
            val when_ = SimpleDateFormat("d MMM yyyy, HH:mm", Locale.getDefault()).format(Date(last))
            card.addView(label("Last export covered messages up to $when_ (${settings.lastExportCount} saved).", 14f, color(R.color.muted)))
        }
        card.addView(action("Export all M-Pesa messages (CSV)", !busy) { startExport(ExportMode.ALL) })
        card.addView(action("Export only new messages since last export", !busy && last > 0L) { startExport(ExportMode.NEW) })
        card.addView(
            label(
                "The file stays on your phone until you move it. Copy it into the data/raw folder of PesaPilot- on " +
                    "your computer and the dashboard reads it. Exporting never sends anything to a server.",
                14f,
                color(R.color.muted)
            )
        )
    }

    private fun showAutoSave() {
        val card = section("Automatic CSV export")
        val folder = settings.exportTreeUri
        if (folder == null) {
            card.addView(
                label(
                    "Pick a folder once and PesaPilot- keeps ${AutoExport.FILE_NAME} up to date inside it after every " +
                        "new M-Pesa message. Point Syncthing, Google Drive or OneDrive at that folder and it lands in " +
                        "data/raw on your computer by itself.",
                    14f,
                    color(R.color.muted)
                )
            )
            if (!hasSmsPermission()) {
                card.addView(label("Allow SMS access before enabling automatic exports.", 14f, color(R.color.muted)))
            }
            card.addView(action("Choose auto-save folder", !busy && hasSmsPermission()) { chooseFolder() })
            return
        }
        val last = settings.lastAutoExportMs
        val stamp = if (last == 0L) "not yet" else SimpleDateFormat("d MMM yyyy, HH:mm", Locale.getDefault()).format(Date(last))
        card.addView(label("Auto-save is on. Last refreshed: $stamp (${settings.lastAutoExportCount} messages).", 15f, color(R.color.good)))
        val problem = settings.exportError
        if (problem != null) card.addView(label(problem, 15f, color(R.color.bad)))
        card.addView(action("Change folder", !busy && hasSmsPermission()) { chooseFolder() })
        card.addView(action("Turn auto-save off", !busy) { stopAutoSave() })
    }

    private fun showKeepRunning() {
        val card = section("Background activity")
        val allowed = ignoringBatteryLimits()
        card.addView(
            label(
                if (allowed) "Background running is allowed."
                else "Your phone may pause PesaPilot- in the background, which delays new messages.",
                16f,
                if (allowed) color(R.color.good) else color(R.color.bad)
            )
        )
        if (!allowed) card.addView(action("Allow background running") { requestBatteryExemption() })
        card.addView(action("Auto-start settings") { openAutoStart() })
        card.addView(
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
        val card = section("Connect to WhatsApp")
        val notice = settings.notice
        if (notice != null) card.addView(label(notice, 15f, color(R.color.bad)))
        card.addView(
            label(
                "You do not need this to export your CSV. Link only if you also want to ask questions about your " +
                    "money on WhatsApp. New messages are then sent automatically.",
                14f,
                color(R.color.muted)
            )
        )
        card.addView(
            label(
                "1. On WhatsApp, send \"link\" to PesaPilot-.\n" +
                    "2. Enter the code you receive here.\n" +
                    "3. Enter your PIN, or choose one if you are new.",
                16f,
                null
            )
        )
        if (BuildConfig.WHATSAPP_NUMBER.isNotEmpty()) {
            card.addView(action("Open WhatsApp and ask for my code") { openWhatsApp() })
        }
        val input = EditText(this)
        input.hint = "XXXX-XXXX-XX"
        input.inputType = InputType.TYPE_CLASS_TEXT or
            InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS or
            InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
        input.setSingleLine(true)
        input.isEnabled = !busy
        input.setText(linkCodeDraft)
        keepDraft(input) { linkCodeDraft = it }
        val inputParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        inputParams.topMargin = dp(16)
        input.layoutParams = inputParams
        card.addView(input)
        card.addView(action(if (busy) "Please wait..." else "Link this phone", !busy) {
            val code = LinkCode.normalize(input.text.toString())
            if (code == null) {
                message = "That code does not look right. It has 10 letters and numbers, like ABCD-EFGH-JK."
                render()
            } else {
                checkCode(code)
            }
        })
    }

    private fun askPin(title: String, text: String, hints: List<String>, repeated: Boolean, onDone: (List<String>) -> Unit) {
        if (isFinishing || isDestroyed) return
        val form = LinearLayout(this)
        form.orientation = LinearLayout.VERTICAL
        form.setPadding(dp(24), dp(8), dp(24), 0)
        val inputs = hints.map { hint ->
            EditText(this).also {
                it.hint = hint
                it.inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD
                it.filters = arrayOf(InputFilter.LengthFilter(12))
                it.importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
                form.addView(it)
            }
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage(text)
            .setView(form)
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Continue", null)
            .create()
        dialog.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_VISIBLE)
        dialog.setOnShowListener {
            inputs.first().requestFocus()
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val values = inputs.map { it.text.toString() }
                val short = inputs.firstOrNull { it.text.length < 4 }
                if (short != null) {
                    short.error = "A PIN is 4 to 12 digits"
                } else if (repeated && values[values.size - 1] != values[values.size - 2]) {
                    inputs.last().error = "The two PINs are different"
                } else {
                    dialog.dismiss()
                    onDone(values)
                }
            }
        }
        dialog.show()
    }

    private fun showUnlock() {
        val card = section("WhatsApp chat")
        card.addView(label("When PesaPilot- asks for your PIN on WhatsApp, enter it here. The answer then arrives in the chat.", 14f, color(R.color.muted)))
        card.addView(action(if (busy) "Please wait..." else "Unlock WhatsApp chat", !busy) {
            askPin("Enter your PIN", "This unlocks your WhatsApp chat for 15 minutes.", listOf("PIN"), false) {
                sendPin(it[0], "")
            }
        })
    }

    private fun showPin() {
        val card = section("Your PIN")
        card.addView(label("Your PIN protects your answers on WhatsApp.", 14f, color(R.color.muted)))
        card.addView(action(if (busy) "Please wait..." else "Change PIN", !busy) { changePin() })
    }

    private fun askNewPin(reset: Boolean) {
        if (reset) {
            askPin("Choose a new PIN", "Use 4 to 12 digits.", listOf("New PIN", "New PIN again"), true) { sendPin("", it[0]) }
        } else {
            askPin("Change your PIN", "Use 4 to 12 digits.", listOf("Current PIN", "New PIN", "New PIN again"), true) { sendPin(it[0], it[1]) }
        }
    }

    private fun callServer(working: String, call: (ApiClient) -> ApiResult, onResult: (ApiResult) -> Unit) {
        busy = true
        message = working
        render()
        pinRunner.execute {
            val result = try {
                call(ApiClient(BuildConfig.SERVER_URL))
            } catch (e: Exception) {
                ApiResult(0, "")
            }
            runOnUiThread {
                busy = false
                message = null
                onResult(result)
                render()
            }
        }
    }

    private fun problem(result: ApiResult): String = when (result.code) {
        0 -> "Could not reach the server. Check your internet connection and try again."
        429 -> "Too many attempts. Wait a few minutes and try again."
        else -> ResponseParse.detail(result.body) ?: "Something went wrong (server response ${result.code}). Try again."
    }

    private fun changePin() {
        val key = settings.deviceKey() ?: return
        callServer("Checking...", { it.status(key) }) { result ->
            val reset = if (result.code == 200) ResponseParse.newPin(result.body) else null
            if (reset == null) message = problem(result) else askNewPin(reset)
        }
    }

    private fun sendPin(pin: String, newPin: String) {
        val key = settings.deviceKey() ?: return
        callServer("Checking your PIN...", { it.pin(key, pin, newPin) }) { result ->
            when {
                result.code == 200 && newPin.isEmpty() -> message = "Unlocked for 15 minutes. Go back to WhatsApp for your answer."
                result.code == 200 -> message = "Your new PIN is saved."
                result.code == 409 -> askNewPin(true)
                result.code == 401 -> message = "This phone is no longer linked. Open the Sync tab to link it again."
                else -> message = problem(result)
            }
        }
    }

    private fun checkCode(code: String) {
        settings.notice = null
        callServer("Checking your code...", { it.checkCode(code) }) { result ->
            val isNew = if (result.code == 200) ResponseParse.newPin(result.body) else null
            when {
                isNew != null -> askLinkPin(code, isNew)
                result.code == 401 -> message = "That code is wrong or has expired. Send \"link\" on WhatsApp for a new one."
                else -> message = problem(result)
            }
        }
    }

    private fun askLinkPin(code: String, isNew: Boolean) {
        if (isNew) {
            askPin("Choose a PIN", "You will use it to see your answers on WhatsApp. Use 4 to 12 digits and never type it in the chat.",
                listOf("PIN", "PIN again"), true) { startLink(code, it[0]) }
        } else {
            askPin("Enter your PIN", "This links the phone to your account.", listOf("PIN"), false) { startLink(code, it[0]) }
        }
    }

    private fun startLink(code: String, pin: String) {
        busy = true
        message = "Linking..."
        settings.notice = null
        render()
        val appContext = applicationContext
        background.execute {
            val name = (Build.MANUFACTURER + " " + Build.MODEL).trim().take(60)
            val result = try {
                ApiClient(BuildConfig.SERVER_URL).link(code, name, pin)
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
                    else -> problem(result)
                }
            } catch (e: Exception) {
                "Something went wrong while linking. Try again in a moment."
            }
            runOnUiThread {
                busy = false
                message = outcome
                if (settings.isLinked()) linkCodeDraft = ""
                render()
            }
        }
    }

    private fun showLinked() {
        val card = section("Phone sync")
        val store = Store.get(this)
        val counts = store.counts()
        val last = settings.lastSyncMs
        card.addView(label("Linked as " + settings.deviceName(), 18f, color(R.color.good), true))
        card.addView(
            label(
                "Last sync: " + (if (last == 0L) "not yet" else SimpleDateFormat("d MMM yyyy, HH:mm", Locale.getDefault()).format(Date(last))),
                16f,
                null
            )
        )
        card.addView(label("Waiting to send: ${counts.pending}", 15f, null))
        card.addView(label("Sent to PesaPilot-: ${counts.sent}", 15f, null))
        card.addView(label("Skipped (not transactions): ${counts.unreadable}", 14f, color(R.color.muted)))
        val problem = settings.lastError
        if (settings.storageFull) {
            card.addView(label("Your PesaPilot- account has reached its transaction limit, so syncing is paused.", 15f, color(R.color.bad)))
        } else if (problem != null) {
            card.addView(label(problem, 15f, color(R.color.bad)))
        }
        card.addView(action("Sync now", !busy) { syncNow() })
        card.addView(action("Download my data (JSON)", !busy) { startDataExport() })
        card.addView(unlinkButton())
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
            val removed = key == null || try {
                ApiClient(BuildConfig.SERVER_URL).unlink(key).code in setOf(200, 204, 401)
            } catch (e: Exception) {
                false
            }
            AppSettings(appContext).clearLink()
            Store.get(appContext).clear()
            Scheduler.cancelAll(appContext)
            Scheduler.ensure(appContext)
            runOnUiThread {
                message = if (removed) "This phone is unlinked."
                else "This phone is unlinked here, but the server could not be reached. Send \"unlink\" on WhatsApp to remove it there too."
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
