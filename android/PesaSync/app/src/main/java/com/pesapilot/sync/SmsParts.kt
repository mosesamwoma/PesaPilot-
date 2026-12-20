package com.pesapilot.sync

class SmsPart(val address: String?, val body: String?, val timestampMs: Long)

class IncomingSms(val address: String?, val body: String, val timestampMs: Long)

object SmsParts {
    fun merge(parts: List<SmsPart>): List<IncomingSms> {
        val order = ArrayList<String>()
        val bodies = HashMap<String, StringBuilder>()
        val addresses = HashMap<String, String?>()
        val stamps = HashMap<String, Long>()
        for (part in parts) {
            val key = part.address ?: ""
            if (!bodies.containsKey(key)) {
                order.add(key)
                bodies[key] = StringBuilder()
                addresses[key] = part.address
                stamps[key] = part.timestampMs
            }
            bodies[key]!!.append(part.body ?: "")
        }
        return order.map { key -> IncomingSms(addresses[key], bodies[key].toString(), stamps[key] ?: 0L) }
    }
}
