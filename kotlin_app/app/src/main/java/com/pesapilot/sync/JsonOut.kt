package com.pesapilot.sync

class OutMessage(val sender: String, val body: String, val receivedAtMs: Long)

object JsonOut {
    fun quote(text: String): String {
        val out = StringBuilder(text.length + 2)
        out.append('"')
        for (ch in text) {
            when {
                ch == '"' -> out.append("\\\"")
                ch == '\\' -> out.append("\\\\")
                ch == '\n' -> out.append("\\n")
                ch == '\r' -> out.append("\\r")
                ch == '\t' -> out.append("\\t")
                ch < ' ' || ch == '\u2028' || ch == '\u2029' -> out.append("\\u").append(String.format("%04x", ch.code))
                else -> out.append(ch)
            }
        }
        out.append('"')
        return out.toString()
    }

    fun batch(messages: List<OutMessage>): String {
        val out = StringBuilder()
        out.append("{\"messages\":[")
        for ((index, message) in messages.withIndex()) {
            if (index > 0) out.append(',')
            out.append("{\"sender\":").append(quote(message.sender))
            out.append(",\"body\":").append(quote(message.body))
            out.append(",\"received_at_ms\":").append(message.receivedAtMs)
            out.append('}')
        }
        out.append("]}")
        return out.toString()
    }

    fun fields(vararg values: Pair<String, String>): String =
        values.joinToString(",", "{", "}") { (name, value) -> quote(name) + ":" + quote(value) }
}
