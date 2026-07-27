package com.bigbox.remote.service

import android.app.Notification
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.IBinder
import androidx.core.app.NotificationCompat
import com.bigbox.remote.R
import com.bigbox.remote.crypto.EnvelopeCrypto
import com.bigbox.remote.network.RelayApi
import com.bigbox.remote.notification.NotificationHelper
import com.bigbox.remote.storage.InboxStore
import com.bigbox.remote.storage.PairingStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.util.concurrent.atomic.AtomicInteger

/** The only component allowed to consume computer-to-phone relay messages. */
class PushPollingService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var pollingJob: Job? = null
    private val notificationCounter = AtomicInteger(1000)
    @Volatile private var appInForeground = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        NotificationHelper.createChannels(this)
        startForeground(FOREGROUND_ID, buildForegroundNotification())
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_FOREGROUND -> appInForeground = true
            ACTION_BACKGROUND -> appInForeground = false
        }
        if (pollingJob == null) pollingJob = scope.launch { pollLoop() }
        return START_STICKY
    }

    override fun onDestroy() {
        pollingJob?.cancel()
        scope.cancel()
        super.onDestroy()
    }

    private suspend fun pollLoop() {
        val pairingStore = PairingStore(this)
        val inbox = InboxStore(this)
        while (scope.isActive) {
            val config = pairingStore.load()
            if (config != null) {
                try {
                    val api = RelayApi(config.relayUrl, config.phoneToken)
                    api.heartbeat()
                    val envelope = api.next()
                    if (envelope != null) {
                        val payload = EnvelopeCrypto.decrypt(config.encryptionKey, envelope)
                        check(inbox.append(envelope.messageId, payload)) {
                            "Local inbox commit failed"
                        }
                        api.acknowledge(envelope.messageId)
                        if (!appInForeground && payload.optString("type") == "text") {
                            NotificationHelper.showReply(
                                this,
                                notificationCounter.getAndIncrement(),
                                payload.optString("text", "Bigbox 有新回复"),
                            )
                        }
                    }
                } catch (_: Exception) {
                    // Leave unacknowledged relay messages for the next retry.
                }
            }
            delay(if (appInForeground) FOREGROUND_POLL_MS else BACKGROUND_POLL_MS)
        }
    }

    private fun buildForegroundNotification(): Notification =
        NotificationCompat.Builder(this, NotificationHelper.CONNECTION_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("Bigbox 已连接")
            .setContentText("正在安全接收电脑消息")
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setOngoing(true)
            .build()

    companion object {
        private const val FOREGROUND_ID = 1
        private const val FOREGROUND_POLL_MS = 750L
        private const val BACKGROUND_POLL_MS = 1_500L
        private const val ACTION_FOREGROUND = "com.bigbox.remote.APP_FOREGROUND"
        private const val ACTION_BACKGROUND = "com.bigbox.remote.APP_BACKGROUND"

        fun start(context: Context) {
            context.startForegroundService(Intent(context, PushPollingService::class.java))
        }

        fun setAppForeground(context: Context, foreground: Boolean) {
            val intent = Intent(context, PushPollingService::class.java).apply {
                action = if (foreground) ACTION_FOREGROUND else ACTION_BACKGROUND
            }
            context.startService(intent)
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, PushPollingService::class.java))
        }
    }
}
