package com.pesapilot.sync

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.provider.Telephony
import androidx.core.content.ContextCompat

object InboxScanner {
    private const val OVERLAP_MS = 3L * 24 * 60 * 60 * 1000
    private const val CURRENT_REQUEUE_VERSION = 1

    fun canRead(context: Context): Boolean =
        ContextCompat.checkSelfPermission(context, Manifest.permission.READ_SMS) == PackageManager.PERMISSION_GRANTED

    @Synchronized
    fun scan(context: Context, full: Boolean = false): Int {
        if (!canRead(context)) return 0
        val settings = AppSettings(context)
        val since = if (full || settings.lastScanMs <= 0L) 0L else settings.lastScanMs - OVERLAP_MS
        val vault = Vault()
        val store = Store.get(context)
        store.normalizeLegacy(vault)
        if (settings.requeueVersion < CURRENT_REQUEUE_VERSION) {
            store.requeueSkipped()
            settings.requeueVersion = CURRENT_REQUEUE_VERSION
        }
        val addressFilter = Telephony.Sms.ADDRESS + " LIKE ? OR " + Telephony.Sms.ADDRESS + " LIKE ?"
        val selection = if (since > 0L) "(" + addressFilter + ") AND " + Telephony.Sms.DATE + " > ?" else addressFilter
        val args = if (since > 0L) arrayOf("%MPESA%", "%M-PESA%", since.toString()) else arrayOf("%MPESA%", "%M-PESA%")
        val cursor = context.contentResolver.query(
            Telephony.Sms.Inbox.CONTENT_URI,
            arrayOf(Telephony.Sms.ADDRESS, Telephony.Sms.BODY, Telephony.Sms.DATE),
            selection,
            args,
            Telephony.Sms.DATE + " ASC"
        ) ?: return 0
        var added = 0
        var newest = settings.lastScanMs
        val database = store.writableDatabase
        database.beginTransaction()
        try {
            while (cursor.moveToNext()) {
                val address = cursor.getString(0)
                val body = cursor.getString(1) ?: continue
                val date = cursor.getLong(2)
                if (!MpesaFilter.isMpesaSender(address)) continue
                if (date > newest) newest = date
                val code = MpesaFilter.extractCode(body) ?: continue
                val id = MpesaFilter.messageId(code, body)
                if (store.has(id)) continue
                val encrypted = vault.encrypt(body.toByteArray(Charsets.UTF_8))
                if (store.insertIfNew(id, encrypted, date)) added++
            }
            database.setTransactionSuccessful()
        } finally {
            database.endTransaction()
            cursor.close()
        }
        if (newest > settings.lastScanMs) settings.lastScanMs = newest
        return added
    }
}
