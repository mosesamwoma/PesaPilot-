package com.pesapilot.sync

import android.content.Context

class AppSettings(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("pesasync", Context.MODE_PRIVATE)
    private val vault = Vault()

    fun deviceKey(): String? {
        val encoded = prefs.getString("key", null) ?: return null
        return vault.decryptText(encoded)
    }

    fun isLinked(): Boolean = deviceKey() != null

    fun deviceName(): String = prefs.getString("name", null) ?: "This phone"

    fun saveLink(key: String, name: String) {
        prefs.edit()
            .putString("key", vault.encryptText(key))
            .putString("name", name)
            .putBoolean("full", false)
            .remove("error")
            .remove("last_sync")
            .remove("notice")
            .commit()
    }

    fun clearLink() {
        prefs.edit().clear().commit()
    }

    var notice: String?
        get() = prefs.getString("notice", null)
        set(value) {
            val editor = prefs.edit()
            if (value == null) editor.remove("notice") else editor.putString("notice", value)
            editor.commit()
        }

    var lastSyncMs: Long
        get() = prefs.getLong("last_sync", 0L)
        set(value) {
            prefs.edit().putLong("last_sync", value).apply()
        }

    var lastError: String?
        get() = prefs.getString("error", null)
        set(value) {
            val editor = prefs.edit()
            if (value == null) editor.remove("error") else editor.putString("error", value)
            editor.apply()
        }

    var storageFull: Boolean
        get() = prefs.getBoolean("full", false)
        set(value) {
            prefs.edit().putBoolean("full", value).apply()
        }

    var scanned: Boolean
        get() = prefs.getBoolean("scanned", false)
        set(value) {
            prefs.edit().putBoolean("scanned", value).apply()
        }
}
