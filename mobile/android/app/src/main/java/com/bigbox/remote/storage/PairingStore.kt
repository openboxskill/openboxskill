package com.bigbox.remote.storage

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class PairingConfig(
    val relayUrl: String,
    val phoneToken: String,
    val encryptionKey: String,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("relay_url", relayUrl)
        .put("phone_token", phoneToken)
        .put("encryption_key", encryptionKey)

    companion object {
        fun parse(text: String): PairingConfig {
            val json = JSONObject(text.trim())
            val relayUrl = json.getString("relay_url").trimEnd('/')
            require(relayUrl.startsWith("https://")) { "中继地址必须使用 HTTPS" }
            val token = json.getString("phone_token")
            val key = json.getString("encryption_key")
            require(token.length >= 24) { "手机令牌无效" }
            require(key.length >= 40) { "加密密钥无效" }
            return PairingConfig(relayUrl, token, key)
        }
    }
}

class PairingStore(context: Context) {
    private val preferences =
        context.getSharedPreferences("bigbox_pairing", Context.MODE_PRIVATE)

    fun save(config: PairingConfig) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, masterKey())
        val ciphertext = cipher.doFinal(config.toJson().toString().toByteArray(Charsets.UTF_8))
        preferences.edit()
            .putString("nonce", encode(cipher.iv))
            .putString("ciphertext", encode(ciphertext))
            .apply()
    }

    fun load(): PairingConfig? {
        val nonce = preferences.getString("nonce", null) ?: return null
        val ciphertext = preferences.getString("ciphertext", null) ?: return null
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, masterKey(), GCMParameterSpec(128, decode(nonce)))
        val plaintext = cipher.doFinal(decode(ciphertext))
        return PairingConfig.parse(String(plaintext, Charsets.UTF_8))
    }

    fun clear() {
        preferences.edit().clear().apply()
    }

    private fun masterKey(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_AES,
            "AndroidKeyStore",
        )
        generator.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return generator.generateKey()
    }

    private fun encode(value: ByteArray): String =
        Base64.encodeToString(value, Base64.NO_WRAP)

    private fun decode(value: String): ByteArray =
        Base64.decode(value, Base64.NO_WRAP)

    private companion object {
        const val KEY_ALIAS = "bigbox-pairing-master-v1"
    }
}
