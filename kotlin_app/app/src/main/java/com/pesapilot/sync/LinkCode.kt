package com.pesapilot.sync

object LinkCode {
    private const val ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    private const val LENGTH = 10

    fun normalize(text: String?): String? {
        if (text == null) return null
        val cleaned = text.uppercase().filter { it in 'A'..'Z' || it in '0'..'9' }
        if (cleaned.length != LENGTH) return null
        return if (cleaned.all { it in ALPHABET }) cleaned else null
    }

    fun format(code: String): String = "${code.take(4)}-${code.substring(4, 8)}-${code.substring(8)}"
}
