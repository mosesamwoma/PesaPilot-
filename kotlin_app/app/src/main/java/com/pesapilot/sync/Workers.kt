package com.pesapilot.sync

import android.content.Context
import androidx.work.Worker
import androidx.work.WorkerParameters

class SyncWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    override fun doWork(): Result {
        val outcome = try {
            SyncEngine.run(applicationContext)
        } catch (e: Exception) {
            SyncOutcome.RETRY
        }
        return if (outcome == SyncOutcome.RETRY) Result.retry() else Result.success()
    }
}

class CatchUpWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    override fun doWork(): Result {
        if (!AppSettings(applicationContext).isLinked()) return Result.success()
        return try {
            InboxScanner.scan(applicationContext)
            if (SyncEngine.run(applicationContext) == SyncOutcome.RETRY) Result.retry() else Result.success()
        } catch (e: Exception) {
            Result.retry()
        }
    }
}
