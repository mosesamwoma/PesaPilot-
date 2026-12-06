package com.pesapilot.sync

import android.content.Context

object IngestQueue {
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
        if (added > 0 && AppSettings(context).isLinked()) {
            Scheduler.syncSoon(context)
        }
        return added
    }
}
