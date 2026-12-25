package com.pesapilot.sync

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract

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
            val folder = Uri.parse(tree)
            val existing = find(context, folder)
            if (existing != null && fingerprint == settings.exportFingerprint) {
                settings.exportError = null
                return true
            }
            val target = existing ?: create(context, folder)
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

    private fun find(context: Context, tree: Uri): Uri? {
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
        return null
    }

    private fun create(context: Context, tree: Uri): Uri? {
        val parent = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree))
        return DocumentsContract.createDocument(context.contentResolver, parent, "text/csv", FILE_NAME)
    }
}
