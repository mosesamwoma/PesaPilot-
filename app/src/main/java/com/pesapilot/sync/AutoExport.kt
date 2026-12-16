package com.pesapilot.sync

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract

// Keeps one CSV up to date inside a folder the person picked once, so nothing has to be tapped.
// Point a sync tool (Syncthing, Google Drive, OneDrive) at that folder and the file lands on the
// computer by itself. The dashboard reads every CSV in data/raw and counts each transaction once.
object AutoExport {
    const val FILE_NAME = "pesasync-mpesa-latest.csv"

    @Synchronized
    fun run(context: Context): Boolean {
        val settings = AppSettings(context)
        val tree = settings.exportTreeUri ?: return false
        if (!InboxScanner.canRead(context)) {
            settings.exportError = "SMS permission is off, so the CSV cannot be refreshed"
            return false
        }
        return try {
            val fingerprint = CsvExport.fingerprint(context)
            if (fingerprint == settings.exportFingerprint) return true
            val target = findOrCreate(context, Uri.parse(tree))
            if (target == null) {
                settings.exportError = "The auto-save folder is no longer available. Choose it again."
                return false
            }
            val result = CsvExport.write(context, target, 0L)
            settings.exportFingerprint = fingerprint
            settings.lastAutoExportMs = System.currentTimeMillis()
            settings.lastAutoExportCount = result.rows
            settings.exportError = null
            true
        } catch (e: SecurityException) {
            settings.exportError = "Android took back access to the auto-save folder. Choose it again."
            false
        } catch (e: Exception) {
            settings.exportError = "The CSV could not be saved to the auto-save folder"
            false
        }
    }

    private fun findOrCreate(context: Context, tree: Uri): Uri? {
        val resolver = context.contentResolver
        val treeId = DocumentsContract.getTreeDocumentId(tree)
        val children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, treeId)
        val cursor = resolver.query(
            children,
            arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME),
            null,
            null,
            null
        )
        if (cursor != null) {
            cursor.use {
                while (it.moveToNext()) {
                    if (FILE_NAME == it.getString(1)) {
                        return DocumentsContract.buildDocumentUriUsingTree(tree, it.getString(0))
                    }
                }
            }
        }
        val parent = DocumentsContract.buildDocumentUriUsingTree(tree, treeId)
        return DocumentsContract.createDocument(resolver, parent, "text/csv", FILE_NAME)
    }
}
