package com.pesapilot.sync

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.provider.Telephony
import androidx.core.content.ContextCompat

object InboxScanner {
    fun canRead(context: Context): Boolean =
        ContextCompat.checkSelfPermission(context, Manifest.permission.READ_SMS) == PackageManager.PERMISSION_GRANTED

    fun scan(context: Context): Int {
        if (!canRead(context)) return 0
        val vault = Vault()
        val store = Store.get(context)
        val cursor = context.contentResolver.query(
            Telephony.Sms.Inbox.CONTENT_URI,
            arrayOf(Telephony.Sms.ADDRESS, Telephony.Sms.BODY, Telephony.Sms.DATE),
            Telephony.Sms.ADDRESS + " LIKE ? OR " + Telephony.Sms.ADDRESS + " LIKE ?",
            arrayOf("MPESA", "M-PESA"),
            Telephony.Sms.DATE + " ASC"
        ) ?: return 0
        var added = 0
        val database = store.writableDatabase
        database.beginTransaction()
        try {
            while (cursor.moveToNext()) {
                val address = cursor.getString(0)
                val body = cursor.getString(1) ?: continue
                val date = cursor.getLong(2)
                if (!MpesaFilter.isMpesaSender(address)) continue
                val code = MpesaFilter.extractCode(body) ?: continue
                if (store.has(code)) continue
                val encrypted = vault.encrypt(body.toByteArray(Charsets.UTF_8))
                if (store.insertIfNew(code, encrypted, date)) added++
            }
            database.setTransactionSuccessful()
        } finally {
            database.endTransaction()
            cursor.close()
        }
        return added
    }
}
