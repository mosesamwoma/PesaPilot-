package com.pesapilot.sync

object MpesaFilter {

    // Fuliza sends a second SMS that carries the SAME code as the payment it topped up, so the code
    // alone is not unique. The id is the code plus a short fingerprint of the message text.
    fun messageId(code: String, body: String): String {
        val digest = java.security.MessageDigest.getInstance("SHA-256").digest(body.trim().toByteArray(Charsets.UTF_8))
        val hex = StringBuilder()
        for (i in 0 until 6) hex.append(String.format("%02x", digest[i].toInt() and 0xff))
        return code + ":" + hex
    }

    private val codePattern = Regex("^\\W*(?:Congratulations\\W*)?([A-Z0-9]{10})\\s+confirmed", RegexOption.IGNORE_CASE)
    private val looseCodePattern = Regex("^\\W*(?:Congratulations\\W*)?([A-Z0-9]{10})\\s")

    fun isMpesaSender(address: String?): Boolean {
        if (address == null) return false
        val compact = address.trim().uppercase().filter { it != '-' && it != ' ' && it != '_' }
        return compact == "MPESA"
    }

    fun extractCode(body: String?): String? {
        if (body == null) return null
        val text = body.trimStart()
        val strict = codePattern.find(text)?.groupValues?.get(1)
        if (strict != null) return if (strict == strict.uppercase()) strict else null
        val loose = looseCodePattern.find(text)?.groupValues?.get(1) ?: return null
        return if (loose.any { it.isDigit() } && loose.any { it in 'A'..'Z' }) loose else null
    }
}
