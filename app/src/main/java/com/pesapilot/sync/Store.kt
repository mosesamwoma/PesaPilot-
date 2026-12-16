package com.pesapilot.sync

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

class StoredMessage(val id: String, val body: ByteArray, val receivedAtMs: Long)

class Counts(val pending: Int, val sent: Int, val unreadable: Int)

class Store private constructor(context: Context) : SQLiteOpenHelper(context, "pesasync.db", null, 2) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            "CREATE TABLE msgs (" +
                "id TEXT PRIMARY KEY, " +
                "body BLOB NOT NULL, " +
                "received_at INTEGER NOT NULL, " +
                "state INTEGER NOT NULL DEFAULT 0, " +
                "attempts INTEGER NOT NULL DEFAULT 0)"
        )
        db.execSQL("CREATE INDEX idx_msgs_state ON msgs(state, received_at)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        if (oldVersion < 2) {
            // Version 1 keyed rows by the M-Pesa code alone, which dropped Fuliza follow-up messages.
            db.beginTransaction()
            try {
                db.execSQL("DROP INDEX IF EXISTS idx_msgs_state")
                db.execSQL("ALTER TABLE msgs RENAME TO msgs_v1")
                onCreate(db)
                db.execSQL(
                    "INSERT INTO msgs (id, body, received_at, state, attempts) " +
                        "SELECT code || ':v1', body, received_at, state, attempts FROM msgs_v1"
                )
                db.execSQL("DROP TABLE msgs_v1")
                db.setTransactionSuccessful()
            } finally {
                db.endTransaction()
            }
        }
    }

    fun insertIfNew(id: String, body: ByteArray, receivedAtMs: Long): Boolean {
        val values = ContentValues()
        values.put("id", id)
        values.put("body", body)
        values.put("received_at", receivedAtMs)
        return writableDatabase.insertWithOnConflict("msgs", null, values, SQLiteDatabase.CONFLICT_IGNORE) != -1L
    }

    fun has(id: String): Boolean {
        val cursor = readableDatabase.rawQuery("SELECT 1 FROM msgs WHERE id = ? LIMIT 1", arrayOf(id))
        try {
            return cursor.moveToFirst()
        } finally {
            cursor.close()
        }
    }

    fun pending(limit: Int): List<StoredMessage> {
        val result = ArrayList<StoredMessage>()
        val cursor = readableDatabase.rawQuery(
            "SELECT id, body, received_at FROM msgs WHERE state = 0 ORDER BY received_at, id LIMIT ?",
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

    fun setState(ids: List<String>, state: Int) {
        if (ids.isEmpty()) return
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (id in ids) {
                db.execSQL("UPDATE msgs SET state = ? WHERE id = ?", arrayOf<Any>(state, id))
            }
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
