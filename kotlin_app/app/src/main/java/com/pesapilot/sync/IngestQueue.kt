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
            val id = MpesaFilter.messageId(code, message.body)
            if (store.has(id)) continue
            val encrypted = vault.encrypt(message.body.toByteArray(Charsets.UTF_8))
            if (store.insertIfNew(id, encrypted, message.timestampMs)) added++
        }
        return added
    }

    fun acceptAndSync(context: Context, messages: List<IncomingSms>) {
        val settings = AppSettings(context)
        if (settings.autoExportEnabled) {
            // The inbox may not hold this message yet, so the export waits a moment before it reads.
            Scheduler.exportSoon(context)
        }
        if (!settings.isLinked()) return
        val added = accept(context, messages)
        if (added == 0 && Store.get(context).counts().pending == 0) return
        val outcome = try {
            SyncEngine.run(context, RECEIVER_BUDGET_MS)
        } catch (e: Exception) {
            SyncOutcome.RETRY
        }
        if (outcome == SyncOutcome.RETRY) Scheduler.syncSoon(context)
    }
}
