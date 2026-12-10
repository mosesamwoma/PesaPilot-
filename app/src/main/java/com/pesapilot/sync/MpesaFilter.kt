package com.pesapilot.sync

object MpesaFilter {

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
