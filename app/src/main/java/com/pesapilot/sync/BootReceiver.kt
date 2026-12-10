package com.pesapilot.sync

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action
        if (action != Intent.ACTION_BOOT_COMPLETED && action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val appContext = context.applicationContext
        if (!AppSettings(appContext).isLinked()) return
        Scheduler.schedulePeriodic(appContext)
        Scheduler.syncSoon(appContext)
    }
}
