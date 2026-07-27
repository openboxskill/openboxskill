package com.bigbox.remote.storage

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

data class InboxItem(
    val messageId: String,
    val payload: JSONObject,
    val receivedAt: Long,
)

/**
 * Durable hand-off between the single relay consumer and the Compose UI.
 *
 * A relay message is acknowledged only after append() commits successfully.
 * UI removal happens only after the payload has been applied.
 */
class InboxStore(context: Context) {
    private val preferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun append(messageId: String, payload: JSONObject): Boolean = synchronized(lock) {
        val items = readArray()
        for (index in 0 until items.length()) {
            if (items.optJSONObject(index)?.optString("message_id") == messageId) return true
        }
        items.put(
            JSONObject()
                .put("message_id", messageId)
                .put("payload", payload)
                .put("received_at", System.currentTimeMillis())
        )
        while (items.length() > MAX_ITEMS) items.remove(0)
        preferences.edit().putString(KEY_ITEMS, items.toString()).commit()
    }

    fun pending(): List<InboxItem> = synchronized(lock) {
        val items = readArray()
        buildList {
            for (index in 0 until items.length()) {
                val item = items.optJSONObject(index) ?: continue
                val id = item.optString("message_id")
                val payload = item.optJSONObject("payload")
                if (id.isNotBlank() && payload != null) {
                    add(InboxItem(id, payload, item.optLong("received_at")))
                }
            }
        }
    }

    fun remove(messageId: String) = synchronized(lock) {
        val source = readArray()
        val remaining = JSONArray()
        for (index in 0 until source.length()) {
            val item = source.optJSONObject(index) ?: continue
            if (item.optString("message_id") != messageId) remaining.put(item)
        }
        preferences.edit().putString(KEY_ITEMS, remaining.toString()).commit()
        Unit
    }

    fun clear() = synchronized(lock) {
        preferences.edit().remove(KEY_ITEMS).commit()
        Unit
    }

    private fun readArray(): JSONArray = try {
        JSONArray(preferences.getString(KEY_ITEMS, "[]") ?: "[]")
    } catch (_: Exception) {
        JSONArray()
    }

    companion object {
        private const val PREFS = "bigbox_inbox"
        private const val KEY_ITEMS = "items"
        private const val MAX_ITEMS = 250
        private val lock = Any()
    }
}
