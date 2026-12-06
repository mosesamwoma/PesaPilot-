package com.pesapilot.sync

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

class StoredMessage(val code: String, val body: ByteArray, val receivedAtMs: Long)

class Counts(val pending: Int, val sent: Int, val unreadable: Int)

class Store private constructor(context: Context) : SQLiteOpenHelper(context, "pesasync.db", null, 1) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            "CREATE TABLE msgs (" +
                "code TEXT PRIMARY KEY, " +
                "body BLOB NOT NULL, " +
                "received_at INTEGER NOT NULL, " +
                "state INTEGER NOT NULL DEFAULT 0, " +
                "attempts INTEGER NOT NULL DEFAULT 0)"
        )
        db.execSQL("CREATE INDEX idx_msgs_state ON msgs(state, received_at)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
    }

    fun insertIfNew(code: String, body: ByteArray, receivedAtMs: Long): Boolean {
        val values = ContentValues()
        values.put("code", code)
        values.put("body", body)
        values.put("received_at", receivedAtMs)
        return writableDatabase.insertWithOnConflict("msgs", null, values, SQLiteDatabase.CONFLICT_IGNORE) != -1L
    }

    fun has(code: String): Boolean {
        val cursor = readableDatabase.rawQuery("SELECT 1 FROM msgs WHERE code = ? LIMIT 1", arrayOf(code))
        try {
            return cursor.moveToFirst()
        } finally {
            cursor.close()
        }
    }

    fun pending(limit: Int): List<StoredMessage> {
        val result = ArrayList<StoredMessage>()
        val cursor = readableDatabase.rawQuery(
            "SELECT code, body, received_at FROM msgs WHERE state = 0 ORDER BY received_at, code LIMIT ?",
            arrayOf(limit.toString())
        )
        try {
            while (cursor.moveToNext()) {
                result.add(StoredMessage(cursor.getString(0), cursor.getBlob(1), cursor.getLong(2)))
            }
        } finally {
            cursor.close()
        }
        return result
    }

    fun setState(codes: List<String>, state: Int) {
        if (codes.isEmpty()) return
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (code in codes) {
                db.execSQL("UPDATE msgs SET state = ? WHERE code = ?", arrayOf<Any>(state, code))
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    fun bumpAttempts(codes: List<String>, maxAttempts: Int) {
        if (codes.isEmpty()) return
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (code in codes) {
                db.execSQL("UPDATE msgs SET attempts = attempts + 1 WHERE code = ?", arrayOf<Any>(code))
            }
            db.execSQL("UPDATE msgs SET state = 2 WHERE state = 0 AND attempts >= ?", arrayOf<Any>(maxAttempts))
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    fun counts(): Counts {
        var pending = 0
        var sent = 0
        var unreadable = 0
        val cursor = readableDatabase.rawQuery("SELECT state, COUNT(*) FROM msgs GROUP BY state", null)
        try {
            while (cursor.moveToNext()) {
                when (cursor.getInt(0)) {
                    0 -> pending = cursor.getInt(1)
                    1 -> sent = cursor.getInt(1)
                    2 -> unreadable = cursor.getInt(1)
                }
            }
        } finally {
            cursor.close()
        }
        return Counts(pending, sent, unreadable)
    }

    fun clear() {
        writableDatabase.delete("msgs", null, null)
    }

    companion object {
        @Volatile
        private var instance: Store? = null

        fun get(context: Context): Store {
            val existing = instance
            if (existing != null) return existing
            return synchronized(this) {
                instance ?: Store(context.applicationContext).also { instance = it }
            }
        }
    }
}
