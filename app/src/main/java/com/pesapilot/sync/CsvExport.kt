package com.pesapilot.sync

import android.content.Context
import android.net.Uri
import android.provider.Telephony
import java.io.BufferedWriter
import java.io.IOException
import java.io.OutputStreamWriter
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone

enum class ExportMode { ALL, NEW }

class ExportResult(val rows: Int, val newestMs: Long)

object CsvExport {
    private val NAIROBI: TimeZone = TimeZone.getTimeZone("Africa/Nairobi")

    fun suggestedName(mode: ExportMode, nowMs: Long = System.currentTimeMillis()): String {
        val stamp = SimpleDateFormat("yyyyMMdd-HHmm", Locale.US)
        stamp.timeZone = NAIROBI
        val kind = if (mode == ExportMode.ALL) "all" else "new"
        return "pesasync-mpesa-" + kind + "-" + stamp.format(nowMs) + ".csv"
    }

    fun countMessages(context: Context): Int {
        if (!InboxScanner.canRead(context)) return 0
        var count = 0
        query(context, 0L)?.use { cursor ->
            while (cursor.moveToNext()) {
                if (MpesaFilter.isMpesaSender(cursor.getString(0))) count++
            }
        }
        return count
    }

    // Cheap "has anything changed" check: how many M-Pesa messages there are and the newest one's time.
    fun fingerprint(context: Context): String {
        var count = 0
        var newest = 0L
        query(context, 0L)?.use { cursor ->
            while (cursor.moveToNext()) {
                if (!MpesaFilter.isMpesaSender(cursor.getString(0))) continue
                count++
                val date = cursor.getLong(2)
                if (date > newest) newest = date
            }
        }
        return "$count:$newest"
    }

    @Throws(IOException::class)
    fun write(context: Context, target: Uri, sinceMs: Long): ExportResult {
        val cursor = query(context, sinceMs) ?: throw IOException("The SMS inbox could not be read")
        val stream = context.contentResolver.openOutputStream(target, "wt")
            ?: run {
                cursor.close()
                throw IOException("The file could not be opened for writing")
            }
        val format = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
        format.timeZone = NAIROBI
        var rows = 0
        var newest = 0L
        try {
            BufferedWriter(OutputStreamWriter(stream, Charsets.UTF_8)).use { out ->
                out.write('\uFEFF'.code)
                CsvWriter.writeHeader(out)
                while (cursor.moveToNext()) {
                    val address = cursor.getString(0)
                    if (!MpesaFilter.isMpesaSender(address)) continue
                    val body = cursor.getString(1) ?: continue
                    val date = cursor.getLong(2)
                    CsvWriter.writeRow(out, MpesaFilter.extractCode(body) ?: "", date, format.format(date), "MPESA", body)
                    rows++
                    if (date > newest) newest = date
                }
                out.flush()
            }
        } finally {
            cursor.close()
        }
        return ExportResult(rows, newest)
    }

    private fun query(context: Context, sinceMs: Long): android.database.Cursor? {
        val addressFilter = Telephony.Sms.ADDRESS + " LIKE ? OR " + Telephony.Sms.ADDRESS + " LIKE ?"
        val selection: String
        val args: Array<String>
        if (sinceMs > 0L) {
            selection = "(" + addressFilter + ") AND " + Telephony.Sms.DATE + " > ?"
            args = arrayOf("%MPESA%", "%M-PESA%", sinceMs.toString())
        } else {
            selection = addressFilter
            args = arrayOf("%MPESA%", "%M-PESA%")
        }
        return context.contentResolver.query(
            Telephony.Sms.Inbox.CONTENT_URI,
            arrayOf(Telephony.Sms.ADDRESS, Telephony.Sms.BODY, Telephony.Sms.DATE),
            selection,
            args,
            Telephony.Sms.DATE + " ASC"
        )
    }
}
