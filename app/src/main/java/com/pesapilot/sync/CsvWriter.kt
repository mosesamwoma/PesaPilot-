package com.pesapilot.sync

import java.io.Writer

object CsvWriter {
    const val HEADER = "code,received_at_ms,received_at,sender,body"

    private val formulaStarts = charArrayOf('=', '+', '-', '@', '\t', '\r')

    fun field(value: String): String {
        var text = value
        if (text.isNotEmpty() && text[0] in formulaStarts) text = "'" + text
        return "\"" + text.replace("\"", "\"\"") + "\""
    }

    fun row(code: String, receivedAtMs: Long, receivedAt: String, sender: String, body: String): String =
        field(code) + "," + receivedAtMs + "," + field(receivedAt) + "," + field(sender) + "," + field(body)

    fun writeHeader(out: Writer) {
        out.write(HEADER)
        out.write("\r\n")
    }

    fun writeRow(out: Writer, code: String, receivedAtMs: Long, receivedAt: String, sender: String, body: String) {
        out.write(row(code, receivedAtMs, receivedAt, sender, body))
        out.write("\r\n")
    }
}
