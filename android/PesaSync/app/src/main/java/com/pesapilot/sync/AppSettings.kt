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
        // Only forget the link. Export settings belong to the CSV feature and survive an unlink.
        prefs.edit()
            .remove("key")
            .remove("name")
            .remove("full")
            .remove("error")
            .remove("last_sync")
            .remove("notice")
            .remove("last_scan")
            .remove("scanned")
            .commit()
    }

    // Bumped whenever the server learns to read more kinds of messages.
    var requeueVersion: Int
        get() = prefs.getInt("requeue_version", 0)
        set(value) {
            prefs.edit().putInt("requeue_version", value).commit()
        }

    var exportTreeUri: String?
        get() = prefs.getString("export_tree", null)
        set(value) {
            val editor = prefs.edit()
            if (value == null) editor.remove("export_tree") else editor.putString("export_tree", value)
            editor.remove("export_fingerprint").remove("export_error")
            editor.commit()
        }

    val autoExportEnabled: Boolean get() = exportTreeUri != null

    var exportError: String?
        get() = prefs.getString("export_error", null)
        set(value) {
            val editor = prefs.edit()
            if (value == null) editor.remove("export_error") else editor.putString("export_error", value)
            editor.apply()
        }

    var exportFingerprint: String?
        get() = prefs.getString("export_fingerprint", null)
        set(value) {
            val editor = prefs.edit()
            if (value == null) editor.remove("export_fingerprint") else editor.putString("export_fingerprint", value)
            editor.apply()
        }

    var lastAutoExportMs: Long
        get() = prefs.getLong("auto_export_ms", 0L)
        set(value) {
            prefs.edit().putLong("auto_export_ms", value).apply()
        }

    var lastAutoExportCount: Int
        get() = prefs.getInt("auto_export_count", 0)
        set(value) {
            prefs.edit().putInt("auto_export_count", value).apply()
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

    var lastScanMs: Long
        get() = prefs.getLong("last_scan", 0L)
        set(value) {
            prefs.edit().putLong("last_scan", value).apply()
        }

    var lastExportMs: Long
        get() = prefs.getLong("last_export", 0L)
        set(value) {
            prefs.edit().putLong("last_export", value).apply()
        }

    var lastExportCount: Int
        get() = prefs.getInt("last_export_count", 0)
        set(value) {
            prefs.edit().putInt("last_export_count", value).apply()
        }

    var scanned: Boolean
        get() = prefs.getBoolean("scanned", false)
        set(value) {
            prefs.edit().putBoolean("scanned", value).apply()
        }
}
