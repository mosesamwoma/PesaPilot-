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

    // Messages the server once called unreadable are skipped for good. When the server learns a new message
    // format they would never be sent again, so after an update they are queued once more.
    fun requeueSkipped() {
        writableDatabase.execSQL("UPDATE msgs SET state = 0, attempts = 0 WHERE state = 2")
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

    // Version 1 rows were given the id "<code>:v1" because their text is encrypted. Give each one its real
    // id now. A row whose real id already exists is a duplicate from a re-scan, so it is removed and its
    // sent or skipped state is handed to the surviving row. Safe to run any number of times.
    fun normalizeLegacy(vault: Vault): Int {
        val db = writableDatabase
        val legacy = ArrayList<Triple<String, ByteArray, Int>>()
        val cursor = db.rawQuery("SELECT id, body, state FROM msgs WHERE id LIKE '%:v1'", null)
        try {
            while (cursor.moveToNext()) {
                legacy.add(Triple(cursor.getString(0), cursor.getBlob(1), cursor.getInt(2)))
            }
        } finally {
            cursor.close()
        }
        if (legacy.isEmpty()) return 0
        var changed = 0
        db.beginTransaction()
        try {
            for (row in legacy) {
                val text = vault.decrypt(row.second)?.toString(Charsets.UTF_8) ?: continue
                val code = MpesaFilter.extractCode(text) ?: continue
                val realId = MpesaFilter.messageId(code, text)
                if (realId == row.first) continue
                val twin = db.rawQuery("SELECT state FROM msgs WHERE id = ?", arrayOf(realId))
                var twinState = -1
                try {
                    if (twin.moveToFirst()) twinState = twin.getInt(0)
                } finally {
                    twin.close()
                }
                if (twinState >= 0) {
                    if (twinState == 0 && row.third != 0) {
                        db.execSQL("UPDATE msgs SET state = ? WHERE id = ?", arrayOf<Any>(row.third, realId))
                    }
                    db.execSQL("DELETE FROM msgs WHERE id = ?", arrayOf<Any>(row.first))
                } else {
                    db.execSQL("UPDATE msgs SET id = ? WHERE id = ?", arrayOf<Any>(realId, row.first))
                }
                changed++
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        return changed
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
