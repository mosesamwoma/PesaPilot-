package com.pesapilot.sync

import android.content.Context
import android.os.SystemClock
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock

enum class SyncOutcome { OK, RETRY, UNLINKED, FULL, NOT_LINKED }

object SyncEngine {
    private const val BATCH_SIZE = 100
    private const val MAX_BODY_CHARS = 1000
    private val lock = ReentrantLock()

    private class Entry(val id: String, val message: OutMessage)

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

            val entries = ArrayList<Entry>()
            val unusable = ArrayList<String>()
            for (row in batch) {
                val text = vault.decrypt(row.body)?.toString(Charsets.UTF_8)
                if (text == null || text.length > MAX_BODY_CHARS) {
                    unusable.add(row.id)
                } else {
                    entries.add(Entry(row.id, OutMessage("MPESA", text, row.receivedAtMs)))
                }
            }
            store.setState(unusable, 2)
            if (entries.isEmpty()) continue

            val stop = send(api, key, entries, store, settings, deadline)
            if (stop != null) return stop
        }
    }

    // Returns null once every entry is settled, or the outcome the whole run should stop with.
    private fun send(
        api: ApiClient,
        key: String,
        entries: List<Entry>,
        store: Store,
        settings: AppSettings,
        deadline: Long
    ): SyncOutcome? {
        if (SystemClock.elapsedRealtime() >= deadline) return SyncOutcome.RETRY
        val result = try {
            api.send(key, JsonOut.batch(entries.map { it.message }))
        } catch (e: Exception) {
            settings.lastError = "No connection to the server"
            return SyncOutcome.RETRY
        }

        val code = result.code
        when {
            code == 200 -> {
                val skipped = ResponseParse.unreadable(result.body)
                val unreadable = ArrayList<String>()
                val accepted = ArrayList<String>()
                for (index in entries.indices) {
                    if (index in skipped) unreadable.add(entries[index].id) else accepted.add(entries[index].id)
                }
                store.setState(accepted, 1)
                store.setState(unreadable, 2)
                settings.lastSyncMs = System.currentTimeMillis()
                settings.lastError = null
                return null
            }
            code == 401 -> {
                settings.clearLink()
                settings.notice = "This phone was unlinked. Send \"link\" on WhatsApp to link it again."
                return SyncOutcome.UNLINKED
            }
            code == 409 && ResponseParse.detail(result.body) == "storage_full" -> {
                settings.storageFull = true
                settings.lastError = "Your account is full"
                return SyncOutcome.FULL
            }
            code == 429 || code >= 500 -> {
                settings.lastError = "Server is busy, will retry"
                return SyncOutcome.RETRY
            }
            code == 400 || code == 413 || code == 422 -> {
                // The server rejected the content of this batch. Split it until the one bad message is
                // found and skip only that one, so a single odd SMS can never hold back (or erase) the rest.
                if (entries.size == 1) {
                    store.setState(listOf(entries[0].id), 2)
                    settings.lastError = "Skipped one message the server could not read"
                    return null
                }
                val middle = entries.size / 2
                val first = send(api, key, entries.subList(0, middle), store, settings, deadline)
                if (first != null) return first
                return send(api, key, entries.subList(middle, entries.size), store, settings, deadline)
            }
            else -> {
                // 403, 404, 405 and the like mean the server address or setup is wrong, not the messages.
                // Keep everything queued and try again later.
                settings.lastError = "Server refused the request (code $code), will retry"
                return SyncOutcome.RETRY
            }
        }
    }
}
