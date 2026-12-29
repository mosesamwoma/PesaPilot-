package com.pesapilot.sync

data class AccountSummary(
    val transactions: Int,
    val firstTransaction: String?,
    val lastTransaction: String?
)

object ResponseParse {
    private val unreadablePattern = Regex("\"unreadable\"\\s*:\\s*\\[([0-9,\\s]*)]")
    private val keyPattern = Regex("\"device_key\"\\s*:\\s*\"([A-Za-z0-9_-]{43})\"")
    private val detailPattern = Regex("\"detail\"\\s*:\\s*\"([^\"]{0,200})\"")

    fun unreadable(body: String): Set<Int> {
        val match = unreadablePattern.find(body) ?: return emptySet()
        return match.groupValues[1]
            .split(',')
            .mapNotNull { it.trim().toIntOrNull() }
            .toSet()
    }

    fun deviceKey(body: String): String? = keyPattern.find(body)?.groupValues?.get(1)

    fun detail(body: String): String? = detailPattern.find(body)?.groupValues?.get(1)

    fun newPin(body: String): Boolean? = try {
        org.json.JSONObject(body).getBoolean("new_pin")
    } catch (e: org.json.JSONException) {
        null
    }

    fun sessionToken(body: String): String? =
        Regex("\"session_token\"\\s*:\\s*\"([A-Fa-f0-9]{64})\"").find(body)?.groupValues?.get(1)

    fun accountSummary(body: String): AccountSummary? = try {
        val payload = org.json.JSONObject(body)
        val transactions = payload.optInt("transactions", -1)
        if (transactions < 0) null
        else AccountSummary(
            transactions,
            payload.optString("first_transaction").takeUnless { it.isBlank() || it == "null" },
            payload.optString("last_transaction").takeUnless { it.isBlank() || it == "null" }
        )
    } catch (e: org.json.JSONException) {
        null
    }

    fun accountDeleted(body: String): Boolean = try {
        org.json.JSONObject(body).optBoolean("deleted")
    } catch (e: org.json.JSONException) {
        false
    }
}
