package com.pesapilot.sync

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL

class ApiResult(val code: Int, val body: String)

class ApiClient(
    private val baseUrl: String,
    private val connectTimeoutMs: Int = 15000,
    private val readTimeoutMs: Int = 30000
) {

    val isSecure: Boolean get() = baseUrl.startsWith("https://")

    fun checkCode(code: String): ApiResult =
        request("POST", "/v1/device/link/check", null, JsonOut.fields("code" to code))

    fun link(code: String, deviceName: String, pin: String): ApiResult =
        request("POST", "/v1/device/link", null, JsonOut.fields("code" to code, "device_name" to deviceName, "pin" to pin))

    fun status(deviceKey: String): ApiResult =
        request("GET", "/v1/device/status", deviceKey, null)

    fun pin(deviceKey: String, pin: String, newPin: String): ApiResult =
        request("POST", "/v1/device/pin", deviceKey, JsonOut.fields("pin" to pin, "new_pin" to newPin))

    fun send(deviceKey: String, json: String): ApiResult =
        request("POST", "/v1/device/messages", deviceKey, json)

    fun unlink(deviceKey: String): ApiResult =
        request("DELETE", "/v1/device", deviceKey, null)

    fun exchangeAccountLink(token: String): ApiResult =
        request("POST", "/v1/session/exchange", null, org.json.JSONObject().put("token", token).toString(), false)

    fun accountSummary(sessionToken: String): ApiResult =
        request("GET", "/v1/me", sessionToken, null)

    fun deleteAccount(sessionToken: String): ApiResult =
        request("DELETE", "/v1/me", sessionToken, """{"confirm":"DELETE"}""")

    @Throws(IOException::class)
    fun downloadExport(deviceKey: String, target: OutputStream, maxBytes: Long = MAX_EXPORT_BYTES): Int {
        return download("/v1/device/export", deviceKey, target, maxBytes)
    }

    @Throws(IOException::class)
    fun downloadAccountExport(sessionToken: String, target: OutputStream, maxBytes: Long = MAX_EXPORT_BYTES): Int {
        return download("/v1/me/export", sessionToken, target, maxBytes)
    }

    private fun download(path: String, token: String, target: OutputStream, maxBytes: Long): Int {
        if (!isSecure) return 0
        val connection = URL(baseUrl + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "GET"
            connection.connectTimeout = connectTimeoutMs
            connection.readTimeout = readTimeoutMs
            connection.instanceFollowRedirects = false
            connection.useCaches = false
            connection.setRequestProperty("Accept", "application/json")
            connection.setRequestProperty("User-Agent", "PesaPilot-/" + BuildConfig.VERSION_NAME)
            connection.setRequestProperty("Authorization", "Bearer $token")
            val status = connection.responseCode
            if (status != 200) return status
            val expected = connection.contentLengthLong
            val buffer = ByteArray(16384)
            var total = 0L
            connection.inputStream.use { input ->
                while (true) {
                    val read = input.read(buffer)
                    if (read < 0) break
                    total += read
                    if (total > maxBytes) throw IOException("The download was larger than expected")
                    target.write(buffer, 0, read)
                }
            }
            if (expected >= 0 && total != expected) throw IOException("The download was cut short")
            target.flush()
            return status
        } finally {
            connection.disconnect()
        }
    }

    private fun request(method: String, path: String, token: String?, json: String?, auth: Boolean = true): ApiResult {
        if (!isSecure) return ApiResult(0, "")
        val connection = URL(baseUrl + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = method
            connection.connectTimeout = connectTimeoutMs
            connection.readTimeout = readTimeoutMs
            connection.instanceFollowRedirects = false
            connection.useCaches = false
            connection.setRequestProperty("Accept", "application/json")
            connection.setRequestProperty("User-Agent", "PesaPilot-/" + BuildConfig.VERSION_NAME)
            if (auth && token != null) {
                connection.setRequestProperty("Authorization", "Bearer $token")
            }
            if (json != null) {
                val payload = json.toByteArray(Charsets.UTF_8)
                connection.doOutput = true
                connection.setFixedLengthStreamingMode(payload.size)
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                connection.outputStream.use { it.write(payload) }
            }
            val status = connection.responseCode
            val stream = if (status >= 400) connection.errorStream else connection.inputStream
            val text = if (stream == null) "" else readLimited(stream)
            return ApiResult(status, text)
        } finally {
            connection.disconnect()
        }
    }

    companion object {
        const val MAX_EXPORT_BYTES = 128L * 1024 * 1024
    }

    private fun readLimited(stream: InputStream): String {
        val limit = 256 * 1024
        val buffer = ByteArray(8192)
        val out = ByteArrayOutputStream()
        stream.use { input ->
            while (out.size() < limit) {
                val read = input.read(buffer)
                if (read < 0) break
                out.write(buffer, 0, read)
            }
        }
        return out.toString("UTF-8")
    }
}
