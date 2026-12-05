package com.pesapilot.sync

import android.content.Context
import androidx.work.Worker
import androidx.work.WorkerParameters

class SyncWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    override fun doWork(): Result = when (SyncEngine.run(applicationContext)) {
        SyncOutcome.RETRY -> Result.retry()
        else -> Result.success()
    }
}

class CatchUpWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    override fun doWork(): Result {
        if (!AppSettings(applicationContext).isLinked()) return Result.success()
        InboxScanner.scan(applicationContext)
        return when (SyncEngine.run(applicationContext)) {
            SyncOutcome.RETRY -> Result.retry()
            else -> Result.success()
        }
    }
}
