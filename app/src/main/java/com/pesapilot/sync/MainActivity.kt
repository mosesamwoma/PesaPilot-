package com.pesapilot.sync

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.InputType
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
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private val background: ExecutorService = Executors.newSingleThreadExecutor()
    private val handler = Handler(Looper.getMainLooper())
    private lateinit var root: LinearLayout
    private lateinit var settings: AppSettings
    private var busy = false
    private var message: String? = null

    private val refresh = object : Runnable {
        override fun run() {
            if (settings.isLinked() && hasSmsPermission()) {
                if (!busy) message = null
                render()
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
        catchUp()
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
    }

    private fun catchUp() {
        if (!settings.isLinked() || !hasSmsPermission()) return
        val appContext = applicationContext
        Scheduler.schedulePeriodic(appContext)
        background.execute {
            InboxScanner.scan(appContext)
            Scheduler.syncSoon(appContext)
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

    private fun action(text: String, enabled: Boolean = true, onClick: () -> Unit): Button {
        val button = Button(this)
        button.text = text
        button.isEnabled = enabled
        button.setOnClickListener { onClick() }
        val params = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        params.topMargin = dp(16)
        button.layoutParams = params
        return button
    }

    private fun color(id: Int): Int = ContextCompat.getColor(this, id)

    private fun render() {
        root.removeAllViews()
        root.addView(label("PesaSync", 28f, null, true))
        val note = message
        if (note != null) root.addView(label(note, 15f, color(R.color.good)))
        when {
            !hasSmsPermission() -> showPermission()
            settings.isLinked() -> showLinked()
            else -> showLink()
        }
    }

    private fun showPermission() {
        root.addView(
            label(
                "PesaSync needs permission to read your M-Pesa messages. Only messages from MPESA are kept. " +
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
                message = "Open the phone settings and find PesaSync under Apps."
                render()
            }
        })
        if (settings.isLinked()) root.addView(unlinkButton())
    }

    private fun showLink() {
        val notice = settings.notice
        if (notice != null) root.addView(label(notice, 15f, color(R.color.bad)))
        root.addView(
            label(
                "New here? Ask the administrator for an invite code and send it to PesaPilot on WhatsApp first.",
                14f,
                color(R.color.muted)
            )
        )
        root.addView(
            label(
                "1. On WhatsApp, send \"link\" to PesaPilot and enter your PIN.\n" +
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
        root.addView(action(if (busy) "Linking..." else "Link this phone", !busy) {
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
            } catch (e: IOException) {
                null
            }
            val outcome: String = when {
                result == null -> "Could not reach the server. Check your internet connection and try again."
                result.code == 200 -> {
                    val key = ResponseParse.deviceKey(result.body)
                    if (key == null) {
                        "The server gave an unexpected reply. Try again."
                    } else {
                        AppSettings(appContext).saveLink(key, name)
                        InboxScanner.scan(appContext)
                        AppSettings(appContext).scanned = true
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
            runOnUiThread {
                busy = false
                message = outcome
                render()
            }
        }
    }

    private fun showLinked() {
        val store = Store.get(this)
        val counts = store.counts()
        val last = settings.lastSyncMs
        root.addView(label("Linked as " + settings.deviceName(), 18f, color(R.color.good), true))
        root.addView(
            label(
                "Last sync: " + (if (last == 0L) "not yet" else SimpleDateFormat("d MMM yyyy, HH:mm", Locale.getDefault()).format(Date(last))),
                16f,
                null
            )
        )
        root.addView(label("Waiting to send: ${counts.pending}", 16f, null))
        root.addView(label("Sent to PesaPilot: ${counts.sent}", 16f, null))
        root.addView(label("Skipped (not transactions): ${counts.unreadable}", 16f, color(R.color.muted)))
        val problem = settings.lastError
        if (settings.storageFull) {
            root.addView(label("Your PesaPilot account has reached its transaction limit, so syncing is paused.", 15f, color(R.color.bad)))
        } else if (problem != null) {
            root.addView(label(problem, 15f, color(R.color.bad)))
        }
        root.addView(action("Sync now") {
            message = "Checking your messages..."
            render()
            val appContext = applicationContext
            background.execute {
                InboxScanner.scan(appContext)
                Scheduler.syncSoon(appContext)
                runOnUiThread {
                    message = "Sync started."
                    render()
                }
            }
        })
        root.addView(action("Battery settings") {
            try {
                startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
            } catch (e: ActivityNotFoundException) {
                message = "Open the phone settings, find Battery, and allow PesaSync to run in the background."
                render()
            }
        })
        root.addView(
            label(
                "Tip: if your phone stops background apps, allow PesaSync in Battery settings so new M-Pesa messages arrive instantly.",
                14f,
                color(R.color.muted)
            )
        )
        root.addView(unlinkButton())
    }

    private fun unlinkButton(): Button = action("Unlink this phone") {
        AlertDialog.Builder(this)
            .setTitle("Unlink this phone?")
            .setMessage("PesaSync will stop sending new M-Pesa messages and clear its local copy. Your data in PesaPilot stays.")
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
            runOnUiThread {
                message = "This phone is unlinked."
                render()
            }
        }
    }
}
