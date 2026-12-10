package com.pesapilot.sync

import android.content.Context

object IngestQueue {

    private const val RECEIVER_BUDGET_MS = 7000L

    fun accept(context: Context, messages: List<IncomingSms>): Int {
        val vault = Vault()
        val store = Store.get(context)
        var added = 0
        for (message in messages) {
            if (!MpesaFilter.isMpesaSender(message.address)) continue
            val code = MpesaFilter.extractCode(message.body) ?: continue
            if (store.has(code)) continue
            val encrypted = vault.encrypt(message.body.toByteArray(Charsets.UTF_8))
            if (store.insertIfNew(code, encrypted, message.timestampMs)) added++
        }
        return added
    }

    fun acceptAndSync(context: Context, messages: List<IncomingSms>) {
        val added = accept(context, messages)
        val settings = AppSettings(context)
        if (!settings.isLinked()) return
        if (added == 0 && Store.get(context).counts().pending == 0) return
        val outcome = try {
            SyncEngine.run(context, RECEIVER_BUDGET_MS)
        } catch (e: Exception) {
            SyncOutcome.RETRY
        }
        if (outcome == SyncOutcome.RETRY) Scheduler.syncSoon(context)
    }
}
