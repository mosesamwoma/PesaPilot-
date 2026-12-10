package com.pesapilot.sync

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Telephony

class SmsReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Telephony.Sms.Intents.SMS_RECEIVED_ACTION) return
        val parts = Telephony.Sms.Intents.getMessagesFromIntent(intent)
        if (parts == null || parts.isEmpty()) return
        val merged = SmsParts.merge(
            parts.map { SmsPart(it.originatingAddress, it.messageBody, it.timestampMillis) }
        )
        if (merged.none { MpesaFilter.isMpesaSender(it.address) }) return
        val appContext = context.applicationContext
        val pending = goAsync()
        Thread {
            try {
                IngestQueue.acceptAndSync(appContext, merged)
            } catch (e: Exception) {
                try {
                    if (AppSettings(appContext).isLinked()) Scheduler.syncSoon(appContext)
                } catch (ignored: Exception) {
                }
            } finally {
                pending.finish()
            }
        }.start()
    }
}
