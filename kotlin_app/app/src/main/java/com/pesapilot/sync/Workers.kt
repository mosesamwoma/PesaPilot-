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

class AutoExportWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    override fun doWork(): Result {
        if (!AppSettings(applicationContext).autoExportEnabled) return Result.success()
        return try {
            if (AutoExport.run(applicationContext)) Result.success() else Result.retry()
        } catch (e: Exception) {
            Result.retry()
        }
    }
}

class CatchUpWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    override fun doWork(): Result {
        val settings = AppSettings(applicationContext)
        val linked = settings.isLinked()
        val exporting = settings.autoExportEnabled
        if (!linked && !exporting) return Result.success()
        return try {
            var retry = false
            if (exporting && !AutoExport.run(applicationContext)) retry = true
            if (linked) {
                InboxScanner.scan(applicationContext)
                if (SyncEngine.run(applicationContext) == SyncOutcome.RETRY) retry = true
            }
            if (retry) Result.retry() else Result.success()
        } catch (e: Exception) {
            Result.retry()
        }
    }
}
