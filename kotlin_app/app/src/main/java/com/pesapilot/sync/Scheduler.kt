package com.pesapilot.sync

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequest
import androidx.work.PeriodicWorkRequest
import androidx.work.WorkManager
import java.util.concurrent.TimeUnit

object Scheduler {
    private const val SYNC_NAME = "pesasync-sync"
    private const val CATCH_UP_NAME = "pesasync-catchup"
    private const val EXPORT_NAME = "pesasync-export"

    private fun network(): Constraints =
        Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    fun syncSoon(context: Context) {
        val request = OneTimeWorkRequest.Builder(SyncWorker::class.java)
            .setConstraints(network())
            .setBackoffCriteria(BackoffPolicy.LINEAR, 20, TimeUnit.SECONDS)
            .build()
        WorkManager.getInstance(context.applicationContext)
            .enqueueUniqueWork(SYNC_NAME, ExistingWorkPolicy.REPLACE, request)
    }

    fun exportSoon(context: Context) {
        val request = OneTimeWorkRequest.Builder(AutoExportWorker::class.java)
            .setInitialDelay(20, TimeUnit.SECONDS)
            .setBackoffCriteria(BackoffPolicy.LINEAR, 1, TimeUnit.MINUTES)
            .build()
        WorkManager.getInstance(context.applicationContext)
            .enqueueUniqueWork(EXPORT_NAME, ExistingWorkPolicy.REPLACE, request)
    }

    // Makes sure the 15 minute safety net exists whenever something needs it.
    fun ensure(context: Context) {
        val settings = AppSettings(context)
        if (settings.isLinked() || settings.autoExportEnabled) schedulePeriodic(context)
    }

    fun schedulePeriodic(context: Context) {
        val request = PeriodicWorkRequest.Builder(CatchUpWorker::class.java, 15, TimeUnit.MINUTES)
            .setConstraints(network())
            .setBackoffCriteria(BackoffPolicy.LINEAR, 1, TimeUnit.MINUTES)
            .build()
        WorkManager.getInstance(context.applicationContext)
            .enqueueUniquePeriodicWork(CATCH_UP_NAME, ExistingPeriodicWorkPolicy.UPDATE, request)
    }

    fun cancelAll(context: Context) {
        val manager = WorkManager.getInstance(context.applicationContext)
        manager.cancelUniqueWork(SYNC_NAME)
        manager.cancelUniqueWork(CATCH_UP_NAME)
        manager.cancelUniqueWork(EXPORT_NAME)
    }
}
