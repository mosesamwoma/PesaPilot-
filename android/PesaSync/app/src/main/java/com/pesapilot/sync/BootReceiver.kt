package com.pesapilot.sync

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action
        if (action != Intent.ACTION_BOOT_COMPLETED && action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val appContext = context.applicationContext
        val settings = AppSettings(appContext)
        if (!settings.isLinked() && !settings.autoExportEnabled) return
        Scheduler.schedulePeriodic(appContext)
        if (settings.isLinked()) Scheduler.syncSoon(appContext)
        if (settings.autoExportEnabled) Scheduler.exportSoon(appContext)
    }
}
