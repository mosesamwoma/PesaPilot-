package com.pesapilot.sync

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
}
