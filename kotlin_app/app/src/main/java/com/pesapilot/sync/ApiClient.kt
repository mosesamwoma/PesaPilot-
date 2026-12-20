package com.pesapilot.sync

import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL

class ApiResult(val code: Int, val body: String)

class ApiClient(
    private val baseUrl: String,
    private val connectTimeoutMs: Int = 15000,
    private val readTimeoutMs: Int = 30000
) {

    val isSecure: Boolean get() = baseUrl.startsWith("https://")

    fun link(code: String, deviceName: String): ApiResult =
        request("POST", "/v1/device/link", null, JsonOut.link(code, deviceName))

    fun send(deviceKey: String, json: String): ApiResult =
        request("POST", "/v1/device/messages", deviceKey, json)

    fun unlink(deviceKey: String): ApiResult =
        request("DELETE", "/v1/device", deviceKey, null)

    private fun request(method: String, path: String, deviceKey: String?, json: String?): ApiResult {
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
            if (deviceKey != null) {
                connection.setRequestProperty("Authorization", "Bearer $deviceKey")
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
