package com.pesapilot.sync

object MpesaFilter {
    private val codePattern = Regex("^([A-Z0-9]{10})\\s")

    fun isMpesaSender(address: String?): Boolean {
        if (address == null) return false
        val letters = address.uppercase().filter { it in 'A'..'Z' }
        return letters == "MPESA"
    }

    fun extractCode(body: String?): String? {
        if (body == null) return null
        val match = codePattern.find(body.trimStart()) ?: return null
        return match.groupValues[1]
    }
}
