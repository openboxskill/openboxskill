package com.bigbox.remote.notification

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import com.bigbox.remote.MainActivity
import com.bigbox.remote.R

object NotificationHelper {
    const val CONNECTION_CHANNEL_ID = "bigbox_connection"
    private const val REPLY_CHANNEL_ID = "bigbox_replies"

    fun createChannels(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannels(
            listOf(
                NotificationChannel(
                    CONNECTION_CHANNEL_ID,
                    "Bigbox 连接状态",
                    NotificationManager.IMPORTANCE_LOW,
                ),
                NotificationChannel(
                    REPLY_CHANNEL_ID,
                    "Bigbox 新回复",
                    NotificationManager.IMPORTANCE_HIGH,
                ).apply {
                    description = "电脑端 Bigbox 完成任务后的回复"
                    enableVibration(true)
                },
            )
        )
    }

    fun showReply(context: Context, notificationId: Int, body: String) {
        val pendingIntent = PendingIntent.getActivity(
            context,
            notificationId,
            Intent(context, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
            },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification = NotificationCompat.Builder(context, REPLY_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("Bigbox 有新回复")
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setContentIntent(pendingIntent)
            .build()
        context.getSystemService(NotificationManager::class.java)
            .notify(notificationId, notification)
    }
}
