package com.bigbox.remote.crypto

import android.util.Base64
import org.json.JSONObject
import java.nio.charset.StandardCharsets
import java.io.File
import java.io.InputStream
import java.io.RandomAccessFile
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

data class EncryptedFileMetadata(
    val nonce: String,
    val size: Long,
    val sha256: String,
)

data class EncryptedEnvelope(
    val version: Int = 1,
    val messageId: String,
    val sender: String,
    val recipient: String,
    val contentType: String,
    val nonce: String,
    val ciphertext: String,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("version", version)
        .put("message_id", messageId)
        .put("sender", sender)
        .put("recipient", recipient)
        .put("content_type", contentType)
        .put("nonce", nonce)
        .put("ciphertext", ciphertext)

    companion object {
        fun fromJson(json: JSONObject): EncryptedEnvelope = EncryptedEnvelope(
            version = json.getInt("version"),
            messageId = json.getString("message_id"),
            sender = json.getString("sender"),
            recipient = json.getString("recipient"),
            contentType = json.getString("content_type"),
            nonce = json.getString("nonce"),
            ciphertext = json.getString("ciphertext"),
        )
    }
}

object EnvelopeCrypto {
    private val random = SecureRandom()
    private const val CONTENT_TYPE = "application/vnd.bigbox.message+json"

    private fun encode(value: ByteArray): String =
        Base64.encodeToString(value, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)

    private fun decode(value: String): ByteArray =
        Base64.decode(value, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)

    private fun associatedData(
        version: Int,
        messageId: String,
        sender: String,
        recipient: String,
        contentType: String,
    ): ByteArray {
        // Matches Python json.dumps(sort_keys=True, separators=(",", ":")).
        val json = """{"content_type":"$contentType","message_id":"$messageId","recipient":"$recipient","sender":"$sender","version":$version}"""
        return json.toByteArray(StandardCharsets.US_ASCII)
    }

    fun encrypt(key: String, payload: JSONObject): EncryptedEnvelope {
        val nonce = ByteArray(12).also(random::nextBytes)
        val messageId = UUID.randomUUID().toString()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(
            Cipher.ENCRYPT_MODE,
            SecretKeySpec(decode(key), "AES"),
            GCMParameterSpec(128, nonce),
        )
        cipher.updateAAD(
            associatedData(1, messageId, "phone", "computer", CONTENT_TYPE)
        )
        val ciphertext = cipher.doFinal(payload.toString().toByteArray(StandardCharsets.UTF_8))
        return EncryptedEnvelope(
            messageId = messageId,
            sender = "phone",
            recipient = "computer",
            contentType = CONTENT_TYPE,
            nonce = encode(nonce),
            ciphertext = encode(ciphertext),
        )
    }

    fun decrypt(key: String, envelope: EncryptedEnvelope): JSONObject {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(
            Cipher.DECRYPT_MODE,
            SecretKeySpec(decode(key), "AES"),
            GCMParameterSpec(128, decode(envelope.nonce)),
        )
        cipher.updateAAD(
            associatedData(
                envelope.version,
                envelope.messageId,
                envelope.sender,
                envelope.recipient,
                envelope.contentType,
            )
        )
        val plaintext = cipher.doFinal(decode(envelope.ciphertext))
        return JSONObject(String(plaintext, StandardCharsets.UTF_8))
    }

    fun encryptFile(
        key: String,
        incoming: InputStream,
        destination: File,
    ): EncryptedFileMetadata {
        val nonce = ByteArray(12).also(random::nextBytes)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(
            Cipher.ENCRYPT_MODE,
            SecretKeySpec(decode(key), "AES"),
            GCMParameterSpec(128, nonce),
        )
        val digest = MessageDigest.getInstance("SHA-256")
        var size = 0L
        incoming.use { input ->
            destination.outputStream().buffered().use { output ->
                val buffer = ByteArray(1024 * 1024)
                while (true) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    val encrypted = cipher.update(buffer, 0, count)
                    if (encrypted != null && encrypted.isNotEmpty()) {
                        output.write(encrypted)
                        digest.update(encrypted)
                        size += encrypted.size
                    }
                }
                val final = cipher.doFinal()
                output.write(final)
                digest.update(final)
                size += final.size
            }
        }
        return EncryptedFileMetadata(
            nonce = encode(nonce),
            size = size,
            sha256 = digest.digest().joinToString("") { "%02x".format(it) },
        )
    }

    fun decryptFile(key: String, source: File, destination: File, nonce: String) {
        require(source.length() > 16) { "Encrypted file is too small" }
        val encryptedLength = source.length() - 16
        RandomAccessFile(source, "r").use { randomFile ->
            randomFile.seek(encryptedLength)
            val tag = ByteArray(16)
            randomFile.readFully(tag)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(
                Cipher.DECRYPT_MODE,
                SecretKeySpec(decode(key), "AES"),
                GCMParameterSpec(128, decode(nonce)),
            )
            source.inputStream().buffered().use { input ->
                destination.outputStream().buffered().use { output ->
                    var remaining = encryptedLength
                    val buffer = ByteArray(1024 * 1024)
                    while (remaining > 0) {
                        val count = input.read(buffer, 0, minOf(buffer.size.toLong(), remaining).toInt())
                        if (count < 0) error("Encrypted file ended unexpectedly")
                        remaining -= count
                        cipher.update(buffer, 0, count)?.let(output::write)
                    }
                    output.write(cipher.doFinal(tag))
                }
            }
        }
    }
}
