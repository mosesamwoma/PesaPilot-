package com.pesapilot.sync

import android.content.Context
import android.os.SystemClock
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock

enum class SyncOutcome { OK, RETRY, UNLINKED, FULL, NOT_LINKED }

object SyncEngine {
    private const val BATCH_SIZE = 100
    private const val MAX_ATTEMPTS = 5
    private val lock = ReentrantLock()

    fun run(context: Context, budgetMs: Long = 0L): SyncOutcome {
        val deadline = if (budgetMs > 0L) SystemClock.elapsedRealtime() + budgetMs else Long.MAX_VALUE
        val acquired = if (budgetMs > 0L) lock.tryLock(minOf(budgetMs, 3000L), TimeUnit.MILLISECONDS) else {
            lock.lock()
            true
        }
        if (!acquired) return SyncOutcome.RETRY
        try {
            return runLocked(context, deadline, budgetMs > 0L)
        } finally {
            lock.unlock()
        }
    }

    private fun runLocked(context: Context, deadline: Long, fast: Boolean): SyncOutcome {
        val settings = AppSettings(context)
        val key = settings.deviceKey() ?: return SyncOutcome.NOT_LINKED
        val store = Store.get(context)
        val vault = Vault()
        val api = if (fast) ApiClient(BuildConfig.SERVER_URL, 3000, 4000) else ApiClient(BuildConfig.SERVER_URL)
        if (!api.isSecure) {
            settings.lastError = "The server address must start with https://"
            return SyncOutcome.RETRY
        }

        while (true) {
            if (SystemClock.elapsedRealtime() >= deadline) return SyncOutcome.RETRY
            val batch = store.pending(BATCH_SIZE)
            if (batch.isEmpty()) {
                settings.lastError = null
                return SyncOutcome.OK
            }

            val codes = ArrayList<String>()
            val items = ArrayList<OutMessage>()
            val undecryptable = ArrayList<String>()
            for (row in batch) {
                val text = vault.decrypt(row.body)?.toString(Charsets.UTF_8)
                if (text == null) {
                    undecryptable.add(row.code)
                } else {
                    codes.add(row.code)
                    items.add(OutMessage("MPESA", text, row.receivedAtMs))
                }
            }
            store.setState(undecryptable, 2)
            if (items.isEmpty()) continue

            val result = try {
                api.send(key, JsonOut.batch(items))
            } catch (e: Exception) {
                settings.lastError = "No connection to the server"
                return SyncOutcome.RETRY
            }

            when {
                result.code == 200 -> {
                    val skipped = ResponseParse.unreadable(result.body)
                    val unreadable = ArrayList<String>()
                    val accepted = ArrayList<String>()
                    for (index in codes.indices) {
                        if (index in skipped) unreadable.add(codes[index]) else accepted.add(codes[index])
                    }
                    store.setState(accepted, 1)
                    store.setState(unreadable, 2)
                    settings.lastSyncMs = System.currentTimeMillis()
                    settings.lastError = null
                }
                result.code == 401 -> {
                    settings.clearLink()
                    settings.notice = "This phone was unlinked. Send \"link\" on WhatsApp to link it again."
                    return SyncOutcome.UNLINKED
                }
                result.code == 409 && ResponseParse.detail(result.body) == "storage_full" -> {
                    settings.storageFull = true
                    settings.lastError = "Your account is full"
                    return SyncOutcome.FULL
                }
                result.code == 429 || result.code >= 500 -> {
                    settings.lastError = "Server is busy, will retry"
                    return SyncOutcome.RETRY
                }
                else -> {
                    store.bumpAttempts(codes, MAX_ATTEMPTS)
                    settings.lastError = "Server refused a batch (code ${result.code})"
                    return SyncOutcome.RETRY
                }
            }
        }
    }
}
