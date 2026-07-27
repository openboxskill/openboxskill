package com.bigbox.remote.network

import com.bigbox.remote.crypto.EncryptedEnvelope
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL

class RelayApi(private val baseUrl: String, private val token: String) {
    fun heartbeat() {
        request("POST", "/v1/presence", JSONObject().put("online", true))
    }

    fun send(envelope: EncryptedEnvelope) {
        request("POST", "/v1/messages", envelope.toJson())
    }

    fun next(): EncryptedEnvelope? {
        val result = request("GET", "/v1/messages/next")
        if (result == JSONObject.NULL) return null
        return EncryptedEnvelope.fromJson((result as JSONObject).getJSONObject("envelope"))
    }

    fun acknowledge(messageId: String) {
        request("POST", "/v1/messages/ack", JSONObject().put("message_id", messageId))
    }

    fun computerOnline(): Boolean {
        val result = request("GET", "/v1/presence?target=computer") as JSONObject
        return result.getBoolean("online")
    }

    fun initializeBlob(
        blobId: String,
        size: Long,
        sha256: String,
    ): Long {
        val result = request(
            "POST",
            "/v1/blobs",
            JSONObject()
                .put("blob_id", blobId)
                .put("sender", "phone")
                .put("recipient", "computer")
                .put("size", size)
                .put("sha256", sha256),
        ) as JSONObject
        return result.getLong("received")
    }

    fun uploadBlob(blobId: String, file: File, initialOffset: Long = 0) {
        var offset = initialOffset
        file.inputStream().buffered().use { input ->
            var remainingSkip = offset
            while (remainingSkip > 0) {
                val skipped = input.skip(remainingSkip)
                if (skipped <= 0) error("Unable to resume encrypted upload")
                remainingSkip -= skipped
            }
            val buffer = ByteArray(1024 * 1024)
            while (true) {
                val count = input.read(buffer)
                if (count < 0) break
                requestBytes(
                    "PUT",
                    "/v1/blobs/$blobId?offset=$offset",
                    if (count == buffer.size) buffer else buffer.copyOf(count),
                )
                offset += count
            }
        }
        request("POST", "/v1/blobs/$blobId/finalize")
    }

    fun downloadBlob(blobId: String, destination: File) {
        val connection = URL(
            baseUrl.trimEnd('/') + "/v1/blobs/$blobId/content"
        ).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "GET"
            connection.connectTimeout = 15_000
            connection.readTimeout = 120_000
            connection.setRequestProperty("Authorization", "Bearer $token")
            val code = connection.responseCode
            if (code !in 200..299) error("Relay returned HTTP $code")
            connection.inputStream.buffered().use { input ->
                destination.outputStream().buffered().use(input::copyTo)
            }
        } finally {
            connection.disconnect()
        }
    }

    fun deleteBlob(blobId: String) {
        request("DELETE", "/v1/blobs/$blobId")
    }

    private fun request(method: String, path: String, body: JSONObject? = null): Any {
        val connection = URL(baseUrl.trimEnd('/') + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = method
            connection.connectTimeout = 10_000
            connection.readTimeout = 30_000
            connection.setRequestProperty("Authorization", "Bearer $token")
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            if (body != null) {
                connection.doOutput = true
                connection.outputStream.use {
                    it.write(body.toString().toByteArray(Charsets.UTF_8))
                }
            }
            val code = connection.responseCode
            if (code !in 200..299) error("Relay returned HTTP $code")
            val text = connection.inputStream.bufferedReader().use { it.readText() }
            if (text.isBlank() || text == "null") return JSONObject.NULL
            return JSONObject(text)
        } finally {
            connection.disconnect()
        }
    }

    private fun requestBytes(method: String, path: String, bytes: ByteArray): JSONObject {
        val connection = URL(baseUrl.trimEnd('/') + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = method
            connection.connectTimeout = 15_000
            connection.readTimeout = 60_000
            connection.doOutput = true
            connection.setRequestProperty("Authorization", "Bearer $token")
            connection.setRequestProperty("Content-Type", "application/octet-stream")
            connection.outputStream.use { it.write(bytes) }
            val code = connection.responseCode
            if (code !in 200..299) error("Relay returned HTTP $code")
            return JSONObject(connection.inputStream.bufferedReader().use { it.readText() })
        } finally {
            connection.disconnect()
        }
    }
}
