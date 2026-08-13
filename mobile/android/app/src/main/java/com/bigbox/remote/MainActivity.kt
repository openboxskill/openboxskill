package com.bigbox.remote

import android.Manifest
import android.app.Application
import android.content.ContentResolver
import android.content.pm.PackageManager
import android.net.Uri
import android.media.MediaPlayer
import android.media.AudioAttributes
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.getValue
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import com.bigbox.remote.crypto.EnvelopeCrypto
import com.bigbox.remote.network.RelayApi
import com.bigbox.remote.service.PushPollingService
import com.bigbox.remote.storage.InboxItem
import com.bigbox.remote.storage.InboxStore
import com.bigbox.remote.storage.PairingConfig
import com.bigbox.remote.storage.PairingStore
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import com.google.mlkit.vision.barcode.common.Barcode
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.Locale
import java.io.File
import java.util.UUID

data class ChatMessage(
    val id: String,
    val text: String,
    val fromMe: Boolean,
    val quotedText: String? = null,
)

data class ProjectOption(
    val name: String,
    val kind: String,
    val projectId: String,
    val projectHostId: String,
    val portableKey: String,
)

data class TaskOption(
    val threadId: String,
    val title: String,
    val updatedAt: String,
    val projectName: String,
    val pinned: Boolean,
    val archived: Boolean,
    val collaborationMode: String,
)

data class ProjectMoveReview(
    val threadId: String,
    val expectedUpdatedAt: String,
    val targetName: String,
    val targetProjectId: String,
    val targetProjectHostId: String,
    val targetPortableKey: String,
    val unbind: Boolean,
    val goalObjective: String?,
    val automationCount: Int,
    val worktreeCount: Int,
    val semanticRestartGoal: Boolean,
    val retargetAutomations: Boolean,
    val removeCleanWorktrees: Boolean,
    val hasUnsafeBlockers: Boolean,
)

internal const val TASK_PROJECT_MOVE_PREVIEW = "task_project_move_preview"
internal const val TASK_PROJECT_MOVE_EXECUTE = "task_project_move_execute"

internal fun mobileProjectReference(project: ProjectOption): Map<String, String> =
    buildMap {
        put("project_id", project.projectId)
        put("project_host_id", project.projectHostId)
        if (project.portableKey.isNotBlank()) put("portable_key", project.portableKey)
    }

internal fun projectMoveId(uuid: String): String =
    "project_move_${uuid.replace("-", "")}"

data class ProjectTreeEntry(
    val name: String,
    val path: String,
    val type: String,
)

internal fun markdownText(source: String, fromMe: Boolean): AnnotatedString =
    buildAnnotatedString {
        val baseColor = if (fromMe) Color.White else Color(0xFF17211D)
        source.lines().forEachIndexed { lineIndex, original ->
            val heading = original.takeWhile { it == '#' }
            val line = if (heading.isNotEmpty() && original.getOrNull(heading.length) == ' ') {
                original.drop(heading.length + 1)
            } else {
                original
            }
            val prefix = when {
                Regex("^\\s*[-*+]\\s+").containsMatchIn(line) -> "• "
                Regex("^\\s*>\\s?").containsMatchIn(line) -> "▎ "
                else -> ""
            }
            val cleaned = line
                .replace(Regex("^\\s*[-*+]\\s+"), "")
                .replace(Regex("^\\s*>\\s?"), "")
            if (lineIndex > 0) append('\n')
            if (prefix.isNotEmpty()) {
                pushStyle(SpanStyle(color = if (fromMe) Color(0xFFB8D4C8) else Color(0xFF397A62)))
                append(prefix)
                pop()
            }
            var cursor = 0
            val tokens = Regex("(\\*\\*[^*\\n]+\\*\\*|`[^`\\n]+`|\\*[^*\\n]+\\*)")
            tokens.findAll(cleaned).forEach { match ->
                append(cleaned.substring(cursor, match.range.first))
                val token = match.value
                val style = when {
                    token.startsWith("**") -> SpanStyle(fontWeight = FontWeight.Bold)
                    token.startsWith("`") -> SpanStyle(
                        fontFamily = FontFamily.Monospace,
                        background = if (fromMe) Color(0xFF1A6B50) else Color(0xFFE3EEE9),
                    )
                    else -> SpanStyle(fontStyle = FontStyle.Italic)
                }
                pushStyle(style)
                append(token.trim('*', '`'))
                pop()
                cursor = match.range.last + 1
            }
            append(cleaned.substring(cursor))
            if (heading.isNotEmpty()) {
                addStyle(
                    SpanStyle(fontWeight = FontWeight.Bold, fontSize = 18.sp, color = baseColor),
                    length - cleaned.length,
                    length,
                )
            }
            if (original.contains('|')) {
                addStyle(
                    SpanStyle(fontFamily = FontFamily.Monospace, fontSize = 12.sp),
                    (length - cleaned.length).coerceAtLeast(0),
                    length,
                )
            }
        }
    }

internal fun splitForTts(text: String, maxLength: Int = 3_000): List<String> {
    require(maxLength > 0)
    val normalized = text.trim()
    if (normalized.isEmpty()) return emptyList()
    val chunks = mutableListOf<String>()
    var start = 0
    while (start < normalized.length) {
        val hardEnd = minOf(start + maxLength, normalized.length)
        var end = hardEnd
        if (hardEnd < normalized.length) {
            val boundary = normalized.substring(start, hardEnd)
                .indexOfLast { it in "。！？；.!?;\n" }
            if (boundary >= maxLength / 3) end = start + boundary + 1
        }
        val chunk = normalized.substring(start, end).trim()
        if (chunk.isNotEmpty()) chunks += chunk
        start = end
    }
    return chunks
}

internal class TtsQueuePlayer(private val textToSpeech: TextToSpeech) {
    private val pending = ArrayDeque<Pair<String, String>>()
    private var activePrefix = ""

    init {
        textToSpeech.setOnUtteranceProgressListener(
            object : UtteranceProgressListener() {
                override fun onStart(utteranceId: String?) = Unit

                override fun onDone(utteranceId: String?) {
                    continueAfter(utteranceId)
                }

                @Deprecated("Deprecated in Java")
                override fun onError(utteranceId: String?) {
                    continueAfter(utteranceId)
                }

                override fun onError(utteranceId: String?, errorCode: Int) {
                    continueAfter(utteranceId)
                }
            },
        )
    }

    @Synchronized
    fun play(replyId: String, text: String) {
        textToSpeech.stop()
        pending.clear()
        activePrefix = "bigbox-reply-$replyId-"
        val maximum = minOf(800, TextToSpeech.getMaxSpeechInputLength())
        splitForTts(text, maximum).forEachIndexed { index, chunk ->
            pending.addLast("$activePrefix$index" to chunk)
        }
        speakNext()
    }

    @Synchronized
    fun stop() {
        activePrefix = ""
        pending.clear()
        textToSpeech.stop()
    }

    @Synchronized
    private fun continueAfter(utteranceId: String?) {
        if (utteranceId?.startsWith(activePrefix) == true && activePrefix.isNotEmpty()) {
            speakNext()
        }
    }

    private fun speakNext() {
        val next = pending.removeFirstOrNull() ?: return
        val result = textToSpeech.speak(
            next.second,
            TextToSpeech.QUEUE_FLUSH,
            null,
            next.first,
        )
        if (result == TextToSpeech.ERROR) speakNext()
    }
}

class ChatViewModel(application: Application) : AndroidViewModel(application) {
    var input by mutableStateOf("")
    var pairingInput by mutableStateOf("")
    var pairingError by mutableStateOf("")
    var status by mutableStateOf("尚未配对")
    var paired by mutableStateOf(false)
    var latestReply by mutableStateOf("")
    var latestReplyId by mutableStateOf("")
    var latestAudioPath by mutableStateOf("")
    var latestAudioId by mutableStateOf("")
    var quotedMessage by mutableStateOf<ChatMessage?>(null)
    var selectedProject by mutableStateOf<ProjectOption?>(null)
    var selectedTask by mutableStateOf<TaskOption?>(null)
    var projectMoveReview by mutableStateOf<ProjectMoveReview?>(null)
    var projectRelativePath by mutableStateOf(".")
    val projects = mutableStateListOf<ProjectOption>()
    val tasks = mutableStateListOf<TaskOption>()
    val projectEntries = mutableStateListOf<ProjectTreeEntry>()
    val selectedProjectFiles = mutableStateListOf<String>()
    val messages = mutableStateListOf<ChatMessage>()

    private val store = PairingStore(application)
    private val inbox = InboxStore(application)
    private var config: PairingConfig? = store.load()
    private val receivedIds = mutableSetOf<String>()
    private var inboxPollingStarted = false
    private var pendingMoveProject: ProjectOption? = null

    init {
        paired = config != null
        if (paired) {
            status = "正在连接电脑…"
            startInboxPolling()
            startPushService()
            requestHistory()
            requestProjects()
            requestTasks()
        }
    }

    fun pair() {
        try {
            val parsed = PairingConfig.parse(pairingInput)
            store.save(parsed)
            config = parsed
            paired = true
            pairingError = ""
            pairingInput = ""
            status = "已配对，正在连接…"
            startInboxPolling()
            startPushService()
            requestHistory()
            requestProjects()
            requestTasks()
        } catch (error: Exception) {
            pairingError = error.message ?: "配对信息无效"
        }
    }

    fun unpair() {
        store.clear()
        config = null
        paired = false
        status = "尚未配对"
        messages.clear()
        inbox.clear()
        stopPushService()
    }

    fun send() {
        sendText("text")
    }

    fun saveKnowledge() {
        sendText("knowledge_note")
    }

    fun quote(message: ChatMessage) {
        quotedMessage = message
    }

    fun clearQuote() {
        quotedMessage = null
    }

    private fun startPushService() {
        PushPollingService.start(getApplication())
    }

    private fun stopPushService() {
        PushPollingService.stop(getApplication())
    }

    private fun requestHistory() {
        val current = config ?: return
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    val request = EnvelopeCrypto.encrypt(
                        current.encryptionKey,
                        JSONObject().put("type", "history_request"),
                    )
                    RelayApi(current.relayUrl, current.phoneToken).send(request)
                }
                status = "正在同步历史会话…"
            } catch (error: Exception) {
                status = "历史会话稍后自动重试"
            }
        }
    }

    fun requestProjects() {
        val current = config ?: return
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    val request = EnvelopeCrypto.encrypt(
                        current.encryptionKey,
                        JSONObject().put("type", "project_request"),
                    )
                    RelayApi(current.relayUrl, current.phoneToken).send(request)
                }
                status = "正在同步项目…"
            } catch (error: Exception) {
                status = "项目列表稍后自动重试"
            }
        }
    }

    fun requestTasks() {
        val current = config ?: return
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    RelayApi(current.relayUrl, current.phoneToken).send(
                        EnvelopeCrypto.encrypt(
                            current.encryptionKey,
                            JSONObject()
                                .put("type", "task_list_request")
                                .put("limit", 100)
                                .put("include_archived", true),
                        ),
                    )
                }
                status = "正在同步任务…"
            } catch (error: Exception) {
                status = "任务列表稍后自动重试"
            }
        }
    }

    fun selectTask(task: TaskOption?) {
        selectedTask = task
        projectMoveReview = null
        if (task != null) requestTaskDetail(task.threadId)
    }

    fun renameSelectedTask(title: String) {
        sendTaskCommand(
            JSONObject()
                .put("type", "task_update")
                .put("title", title.trim()),
            "正在重命名任务…",
        )
    }

    fun toggleSelectedTaskPin() {
        val task = selectedTask ?: return
        sendTaskCommand(
            JSONObject()
                .put("type", "task_update")
                .put("pinned", !task.pinned),
            "正在更新置顶状态…",
        )
    }

    fun toggleSelectedTaskArchive() {
        val task = selectedTask ?: return
        sendTaskCommand(
            JSONObject()
                .put("type", "task_update")
                .put("archived", !task.archived),
            "正在更新归档状态…",
        )
    }

    fun setSelectedTaskMode(mode: String) {
        sendTaskCommand(
            JSONObject()
                .put("type", "task_mode")
                .put("mode", mode),
            "正在切换任务模式…",
        )
    }

    fun forkSelectedTask() {
        sendTaskCommand(
            JSONObject()
                .put("type", "task_fork")
                .put("new_thread_id", "mobile-fork-${UUID.randomUUID()}"),
            "正在分叉任务…",
        )
    }

    fun deleteSelectedTask() {
        val task = selectedTask ?: return
        if (!task.archived) {
            status = "永久删除前必须先归档任务"
            return
        }
        sendTaskCommand(JSONObject().put("type", "task_delete"), "正在永久删除任务…")
    }

    private fun sendTaskCommand(payload: JSONObject, pendingStatus: String) {
        val current = config ?: return
        val task = selectedTask ?: return
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    payload.put("thread_id", task.threadId)
                    RelayApi(current.relayUrl, current.phoneToken).send(
                        EnvelopeCrypto.encrypt(current.encryptionKey, payload),
                    )
                }
                status = pendingStatus
            } catch (error: Exception) {
                status = "任务操作失败：${error.message ?: "连接异常"}"
            }
        }
    }

    private fun requestTaskDetail(threadId: String) {
        val current = config ?: return
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    RelayApi(current.relayUrl, current.phoneToken).send(
                        EnvelopeCrypto.encrypt(
                            current.encryptionKey,
                            JSONObject()
                                .put("type", "task_detail_request")
                                .put("thread_id", threadId),
                        ),
                    )
                }
                status = "正在读取任务…"
            } catch (error: Exception) {
                status = "任务读取失败：${error.message ?: "连接异常"}"
            }
        }
    }

    fun selectProject(project: ProjectOption?) {
        selectedProject = project
        projectRelativePath = "."
        projectEntries.clear()
        selectedProjectFiles.clear()
        if (project != null) requestProjectTree(".")
    }

    fun requestProjectTree(relativePath: String) {
        val current = config ?: return
        val project = selectedProject ?: return
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    val payload = JSONObject()
                        .put("type", "project_tree_request")
                        .put("relative_path", relativePath)
                    mobileProjectReference(project).forEach(payload::put)
                    val request = EnvelopeCrypto.encrypt(current.encryptionKey, payload)
                    RelayApi(current.relayUrl, current.phoneToken).send(request)
                }
                status = "正在读取项目目录…"
            } catch (error: Exception) {
                status = "项目目录读取失败：${error.message ?: "连接异常"}"
            }
        }
    }

    fun toggleProjectFile(path: String) {
        if (selectedProjectFiles.contains(path)) selectedProjectFiles.remove(path)
        else if (selectedProjectFiles.size < 20) selectedProjectFiles.add(path)
    }

    fun projectParent() {
        if (projectRelativePath == ".") return
        requestProjectTree(
            projectRelativePath.substringBeforeLast("/", ".").ifBlank { "." }
        )
    }

    fun previewSelectedTaskMove() {
        val current = config ?: return
        val task = selectedTask ?: return
        pendingMoveProject = selectedProject
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    val payload = JSONObject()
                        .put("type", TASK_PROJECT_MOVE_PREVIEW)
                        .put("thread_id", task.threadId)
                        .put("expected_updated_at", task.updatedAt)
                    putMoveTarget(payload, pendingMoveProject)
                    RelayApi(current.relayUrl, current.phoneToken).send(
                        EnvelopeCrypto.encrypt(current.encryptionKey, payload),
                    )
                }
                status = "正在检查任务迁移…"
            } catch (error: Exception) {
                status = "任务迁移预检失败：${error.message ?: "连接异常"}"
            }
        }
    }

    fun confirmSelectedTaskMove() {
        val current = config ?: return
        val review = projectMoveReview ?: return
        if (review.hasUnsafeBlockers) return
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    val payload = JSONObject()
                        .put("type", TASK_PROJECT_MOVE_EXECUTE)
                        .put("thread_id", review.threadId)
                        .put("expected_updated_at", review.expectedUpdatedAt)
                        .put(
                            "move_id",
                            projectMoveId(UUID.randomUUID().toString()),
                        )
                        .put("semantic_restart_goal", review.semanticRestartGoal)
                        .put("retarget_automations", review.retargetAutomations)
                        .put("remove_clean_worktrees", review.removeCleanWorktrees)
                        .put("confirmed", true)
                    putMoveTarget(payload, review)
                    RelayApi(current.relayUrl, current.phoneToken).send(
                        EnvelopeCrypto.encrypt(current.encryptionKey, payload),
                    )
                }
                status = "正在迁移任务…"
            } catch (error: Exception) {
                status = "任务迁移失败：${error.message ?: "连接异常"}"
            }
        }
    }

    fun dismissProjectMoveReview() {
        projectMoveReview = null
    }

    private fun putMoveTarget(payload: JSONObject, project: ProjectOption?) {
        if (project == null) {
            payload.put("unbind", true)
        } else {
            mobileProjectReference(project).forEach { (key, value) ->
                payload.put(
                    when (key) {
                        "project_id" -> "target_project_id"
                        "project_host_id" -> "target_project_host_id"
                        else -> "target_portable_key"
                    },
                    value,
                )
            }
        }
    }

    private fun putMoveTarget(payload: JSONObject, review: ProjectMoveReview) {
        if (review.unbind) {
            payload.put("unbind", true)
        } else {
            payload
                .put("target_project_id", review.targetProjectId)
                .put("target_project_host_id", review.targetProjectHostId)
            if (review.targetPortableKey.isNotBlank()) {
                payload.put("target_portable_key", review.targetPortableKey)
            }
        }
    }

    private fun sendText(messageType: String) {
        val value = input.trim()
        val current = config ?: return
        if (value.isEmpty()) return
        val quote = quotedMessage
        val outboundText = if (quote == null) {
            value
        } else {
            "引用消息：\n${quote.text}\n\n我的回复：\n$value"
        }
        input = ""
        quotedMessage = null
        viewModelScope.launch {
            try {
                val envelope = withContext(Dispatchers.IO) {
                    val payload = JSONObject()
                        .put(
                            "type",
                            if (messageType == "text" && selectedTask != null) {
                                "task_continue"
                            } else {
                                messageType
                            },
                        )
                        .put("text", outboundText)
                    selectedTask?.let { payload.put("thread_id", it.threadId) }
                    selectedProject?.let { project ->
                        payload.put(
                            "project_context",
                            JSONObject()
                                .put("project_name", project.name)
                                .put("project_id", project.projectId)
                                .put("project_host_id", project.projectHostId)
                                .put("relative_path", projectRelativePath)
                                .put("selected_files", org.json.JSONArray(selectedProjectFiles.toList())),
                        )
                        if (project.portableKey.isNotBlank()) {
                            payload.getJSONObject("project_context")
                                .put("portable_key", project.portableKey)
                        }
                    }
                    val encrypted = EnvelopeCrypto.encrypt(current.encryptionKey, payload)
                    RelayApi(current.relayUrl, current.phoneToken).send(encrypted)
                    encrypted
                }
                messages += ChatMessage(
                    envelope.messageId,
                    if (messageType == "knowledge_note") "知识记录：$value" else value,
                    true,
                    quote?.text,
                )
                status = if (messageType == "knowledge_note") {
                    "正在存入知识库…"
                } else {
                    "已发送，等待 Bigbox…"
                }
            } catch (error: Exception) {
                input = value
                quotedMessage = quote
                status = "发送失败：${error.message ?: "网络异常"}"
            }
        }
    }

    fun sendAttachment(uri: Uri, resolver: ContentResolver) {
        val current = config ?: return
        viewModelScope.launch {
            try {
                status = "正在加密附件…"
                val prepared = withContext(Dispatchers.IO) {
                    val name = resolver.query(
                        uri,
                        arrayOf(OpenableColumns.DISPLAY_NAME),
                        null,
                        null,
                        null,
                    )?.use { cursor ->
                        if (cursor.moveToFirst()) cursor.getString(0) else null
                    } ?: "attachment.bin"
                    val declaredSize = resolver.query(
                        uri,
                        arrayOf(OpenableColumns.SIZE),
                        null,
                        null,
                        null,
                    )?.use { cursor ->
                        if (cursor.moveToFirst() && !cursor.isNull(0)) cursor.getLong(0) else null
                    }
                    if (declaredSize != null) {
                        require(declaredSize <= 500L * 1024 * 1024) {
                            "当前版本单个附件不能超过 500 MB"
                        }
                    }
                    val blobId = UUID.randomUUID().toString().replace("-", "")
                    val encryptedFile = File(
                        getApplication<Application>().cacheDir,
                        "$blobId.blob",
                    )
                    try {
                        val input = resolver.openInputStream(uri) ?: error("无法读取附件")
                        val fileMetadata = EnvelopeCrypto.encryptFile(
                            current.encryptionKey,
                            input,
                            encryptedFile,
                        )
                        require(fileMetadata.size <= 500L * 1024 * 1024) {
                            "当前版本单个附件不能超过 500 MB"
                        }
                        val api = RelayApi(current.relayUrl, current.phoneToken)
                        val resumeOffset = api.initializeBlob(
                            blobId,
                            fileMetadata.size,
                            fileMetadata.sha256,
                        )
                        api.uploadBlob(blobId, encryptedFile, resumeOffset)
                        val payload = JSONObject()
                            .put("type", "blob_attachment")
                            .put("text", "请分析附件：$name")
                            .put("filename", name)
                            .put("content_type", resolver.getType(uri).orEmpty())
                            .put("blob_id", blobId)
                            .put("nonce", fileMetadata.nonce)
                            .put("encrypted_size", fileMetadata.size)
                        val encrypted = EnvelopeCrypto.encrypt(current.encryptionKey, payload)
                        api.send(encrypted)
                        encrypted to name
                    } finally {
                        encryptedFile.delete()
                    }
                }
                messages += ChatMessage(
                    prepared.first.messageId,
                    "附件：${prepared.second}",
                    true,
                )
                status = "附件已加密发送，等待 Bigbox…"
            } catch (error: Exception) {
                status = "附件发送失败：${error.message ?: "未知错误"}"
            }
        }
    }

    private fun startInboxPolling() {
        if (inboxPollingStarted) return
        inboxPollingStarted = true
        viewModelScope.launch {
            while (isActive && paired) {
                val pending = withContext(Dispatchers.IO) { inbox.pending() }
                pending.forEach { item ->
                    try {
                        applyInboxItem(item)
                        withContext(Dispatchers.IO) { inbox.remove(item.messageId) }
                    } catch (error: Exception) {
                        status = "本地消息处理失败，稍后重试…"
                    }
                }
                if (pending.isEmpty()) {
                    status = if (config == null) "尚未配对" else status
                }
                delay(750)
            }
            inboxPollingStarted = false
        }
    }

    private suspend fun applyInboxItem(item: InboxItem) {
        val payload = item.payload
        if (receivedIds.contains(item.messageId)) return
        when (payload.optString("type")) {
            "history" -> {
                            val restored = buildList {
                                val values = payload.optJSONArray("messages")
                                if (values != null) {
                                    for (index in 0 until values.length()) {
                                        val item = values.optJSONObject(index) ?: continue
                                        val content = item.optString("content").trim()
                                        if (content.isBlank()) continue
                                        add(
                                            ChatMessage(
                                                id = item.optString("id").ifBlank {
                                                    UUID.randomUUID().toString()
                                                },
                                                text = content,
                                                fromMe = item.optString("role") == "user",
                                            )
                                        )
                                    }
                                }
                            }
                            messages.clear()
                            messages.addAll(restored)
                            status = "历史会话已同步"
            }
            "projects" -> {
                            val restored = buildList {
                                val values = payload.optJSONArray("items")
                                if (values != null) {
                                    for (index in 0 until values.length()) {
                                        val item = values.optJSONObject(index) ?: continue
                                        val projectId = item.optString("project_id").trim()
                                        if (projectId.isBlank()) continue
                                        add(
                                            ProjectOption(
                                                name = item.optString("name", projectId),
                                                kind = item.optString("kind", "Project"),
                                                projectId = projectId,
                                                projectHostId = item.optString("project_host_id"),
                                                portableKey = item.optString("portable_key")
                                                    .takeUnless { it == "null" }.orEmpty(),
                                            )
                                        )
                                    }
                                }
                            }
                            projects.clear()
                            projects.addAll(restored)
                            val previousId = selectedProject?.projectId
                            selectedProject = projects.firstOrNull { it.projectId == previousId }
                                ?: projects.firstOrNull { it.name == "Bigbox-AI-Agent" }
                            status = "项目列表已同步"
            }
            "task_list" -> {
                            val restored = buildList {
                                val values = payload.optJSONArray("items")
                                if (values != null) {
                                    for (index in 0 until values.length()) {
                                        val item = values.optJSONObject(index) ?: continue
                                        val threadId = item.optString("thread_id").trim()
                                        val updatedAt = item.optString("updated_at").trim()
                                        if (threadId.isBlank() || updatedAt.isBlank()) continue
                                        val context = item.optJSONObject("project_context")
                                        add(
                                            TaskOption(
                                                threadId = threadId,
                                                title = item.optString("title", threadId),
                                                updatedAt = updatedAt,
                                                projectName = context?.optString("project_name").orEmpty(),
                                                pinned = item.optBoolean("pinned"),
                                                archived = item.optBoolean("archived"),
                                                collaborationMode = item.optString(
                                                    "collaboration_mode",
                                                    "build",
                                                ),
                                            )
                                        )
                                    }
                                }
                            }
                            val previousId = selectedTask?.threadId
                            tasks.clear()
                            tasks.addAll(restored)
                            selectedTask = tasks.firstOrNull { it.threadId == previousId }
                            status = "任务列表已同步"
            }
            "task_detail" -> {
                            val task = payload.optJSONObject("task")
                            val values = task?.optJSONArray("messages")
                            if (values != null) {
                                val restored = buildList {
                                    for (index in 0 until values.length()) {
                                        val message = values.optJSONObject(index) ?: continue
                                        val content = message.optString("content").trim()
                                        if (content.isBlank()) continue
                                        add(
                                            ChatMessage(
                                                id = message.optString("id").ifBlank {
                                                    UUID.randomUUID().toString()
                                                },
                                                text = content,
                                                fromMe = message.optString("role") == "user",
                                            )
                                        )
                                    }
                                }
                                messages.clear()
                                messages.addAll(restored)
                            }
                            val selected = selectedTask
                            val updatedAt = task?.optString("updated_at").orEmpty()
                            if (selected != null && updatedAt.isNotBlank()) {
                                val refreshed = selected.copy(updatedAt = updatedAt)
                                val index = tasks.indexOfFirst { it.threadId == selected.threadId }
                                if (index >= 0) tasks[index] = refreshed
                                selectedTask = refreshed
                            }
                            status = "任务已打开"
            }
            "task_project_move_preview" -> {
                            val required = payload.optJSONObject("required_options")
                            val target = pendingMoveProject
                            projectMoveReview = ProjectMoveReview(
                                threadId = payload.optString("thread_id"),
                                expectedUpdatedAt = payload.optString("expected_updated_at"),
                                targetName = target?.name ?: "个人任务",
                                targetProjectId = target?.projectId.orEmpty(),
                                targetProjectHostId = target?.projectHostId.orEmpty(),
                                targetPortableKey = target?.portableKey.orEmpty(),
                                unbind = target == null,
                                goalObjective = payload.optJSONObject("goal")
                                    ?.optString("objective")?.takeIf { it.isNotBlank() },
                                automationCount = payload.optJSONArray("automations")?.length() ?: 0,
                                worktreeCount = payload.optJSONArray("worktrees")?.length() ?: 0,
                                semanticRestartGoal = required?.optBoolean(
                                    "semantic_restart_goal",
                                ) == true,
                                retargetAutomations = required?.optBoolean(
                                    "retarget_automations",
                                ) == true,
                                removeCleanWorktrees = required?.optBoolean(
                                    "remove_clean_worktrees",
                                ) == true,
                                hasUnsafeBlockers = payload.optBoolean("has_unsafe_blockers"),
                            )
                            status = "迁移预检完成，请确认"
            }
            "task_project_move" -> {
                            projectMoveReview = null
                            status = if (payload.optBoolean("changed")) {
                                "任务迁移完成"
                            } else {
                                "任务迁移已完成，无需重复处理"
                            }
                            requestTasks()
            }
            "task_update", "task_mode", "task_fork", "task_delete" -> {
                            if (payload.optString("type") == "task_delete") {
                                selectedTask = null
                                messages.clear()
                            }
                            status = "任务操作完成"
                            requestTasks()
            }
            "request_error" -> {
                            status = payload.optString("message", "请求被电脑端拒绝")
            }
            "project_tree" -> {
                            val restored = buildList {
                                val values = payload.optJSONArray("entries")
                                if (values != null) {
                                    for (index in 0 until values.length()) {
                                        val item = values.optJSONObject(index) ?: continue
                                        add(
                                            ProjectTreeEntry(
                                                name = item.optString("name"),
                                                path = item.optString("path"),
                                                type = item.optString("type"),
                                            )
                                        )
                                    }
                                }
                            }
                            projectRelativePath = payload.optString("relative_path", ".")
                            projectEntries.clear()
                            projectEntries.addAll(restored)
                            status = "项目目录已同步"
            }
            "notification" -> Unit
            "audio_reply" -> {
                val text = payload.optString("text", "Bigbox 返回了语音消息")
                val audioPath = withContext(Dispatchers.IO) {
                    downloadSpokenReply(payload, item.messageId)
                }
                messages += ChatMessage(item.messageId, text, false)
                latestReply = text
                latestReplyId = item.messageId
                latestAudioPath = audioPath
                latestAudioId = item.messageId
                status = "电脑在线"
            }
            else -> {
                val text = payload.optString("text", "Bigbox 返回了非文字消息")
                messages += ChatMessage(item.messageId, text, false)
                latestReply = text
                latestReplyId = item.messageId
                status = "电脑在线"
                if (selectedTask != null) requestTasks()
            }
        }
        receivedIds.add(item.messageId)
    }

    private fun downloadSpokenReply(payload: JSONObject, messageId: String): String {
        val current = config ?: error("尚未配对")
        val blobId = payload.getString("blob_id")
        val nonce = payload.getString("nonce")
        val encrypted = File(getApplication<Application>().cacheDir, "$blobId.reply.blob")
        val audioDir = File(getApplication<Application>().filesDir, "spoken_replies").apply {
            mkdirs()
        }
        val destination = File(audioDir, "$messageId.mp3")
        val api = RelayApi(current.relayUrl, current.phoneToken)
        try {
            api.downloadBlob(blobId, encrypted)
            EnvelopeCrypto.decryptFile(
                current.encryptionKey,
                encrypted,
                destination,
                nonce,
            )
            api.deleteBlob(blobId)
            return destination.absolutePath
        } catch (error: Exception) {
            destination.delete()
            throw error
        } finally {
            encrypted.delete()
        }
    }
}

class MainActivity : ComponentActivity() {

    private val notificationPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { _ ->
            // Result doesn't matter — if denied, notifications simply won't show.
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        requestNotificationPermissionIfNeeded()
        setContent {
            val model: ChatViewModel = viewModel()
            MaterialTheme(
                colorScheme = lightColorScheme(
                    primary = Color(0xFF175C45),
                    onPrimary = Color.White,
                    background = Color(0xFFF8F7F2),
                    surface = Color(0xFFFFFEFA),
                    onSurface = Color(0xFF17211D),
                ),
            ) {
                Surface(color = Color(0xFFF8F7F2)) {
                    if (!model.paired) {
                        PairingScreen(model)
                    } else {
                        ChatScreen(model)
                    }
                }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        if (PairingStore(this).load() != null) {
            PushPollingService.start(this)
            PushPollingService.setAppForeground(this, true)
        }
    }

    override fun onStop() {
        if (PairingStore(this).load() != null) {
            PushPollingService.setAppForeground(this, false)
        }
        super.onStop()
    }

    private fun requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED
            ) {
                notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }
}

@androidx.compose.runtime.Composable
private fun PairingScreen(model: ChatViewModel) {
    val context = LocalContext.current
    Column(
        modifier = Modifier.fillMaxSize().padding(24.dp),
        verticalArrangement = Arrangement.Center,
    ) {
        Text("连接你的 Bigbox", style = MaterialTheme.typography.headlineMedium)
        Text(
            "把电脑端生成的配对信息粘贴到这里。密钥会由 Android Keystore 加密保存。",
            modifier = Modifier.padding(top = 12.dp, bottom = 18.dp),
        )
        OutlinedTextField(
            value = model.pairingInput,
            onValueChange = { model.pairingInput = it },
            modifier = Modifier.fillMaxWidth(),
            minLines = 5,
            label = { Text("配对信息") },
        )
        if (model.pairingError.isNotBlank()) {
            Text(model.pairingError, color = Color(0xFFB3261E), modifier = Modifier.padding(top = 8.dp))
        }
        Button(onClick = model::pair, modifier = Modifier.fillMaxWidth().padding(top = 16.dp)) {
            Text("完成配对")
        }
        Button(
            onClick = {
                val options = GmsBarcodeScannerOptions.Builder()
                    .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
                    .enableAutoZoom()
                    .build()
                GmsBarcodeScanning.getClient(context, options)
                    .startScan()
                    .addOnSuccessListener { barcode ->
                        val value = barcode.rawValue
                        if (!value.isNullOrBlank()) {
                            model.pairingInput = value
                            model.pair()
                        }
                    }
                    .addOnFailureListener { error ->
                        model.pairingError = error.message ?: "二维码扫描失败"
                    }
            },
            modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
        ) {
            Text("扫描电脑二维码")
        }
    }
}

@androidx.compose.runtime.Composable
private fun ChatScreen(model: ChatViewModel) {
    val context = LocalContext.current
    val filePicker = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) model.sendAttachment(uri, context.contentResolver)
    }
    var ttsReady by remember { mutableStateOf(false) }
    val textToSpeech = remember {
        TextToSpeech(context) { status ->
            ttsReady = status == TextToSpeech.SUCCESS
        }
    }
    val ttsPlayer = remember(textToSpeech) { TtsQueuePlayer(textToSpeech) }
    var mediaPlayer by remember { mutableStateOf<MediaPlayer?>(null) }
    var cloudAudioPlaying by remember { mutableStateOf(false) }
    val listState = rememberLazyListState()
    var knowledgeMode by rememberSaveable { mutableStateOf(false) }
    var projectMenuExpanded by remember { mutableStateOf(false) }
    var taskMenuExpanded by remember { mutableStateOf(false) }
    var taskActionMenuExpanded by remember { mutableStateOf(false) }
    var renameDialogVisible by remember { mutableStateOf(false) }
    var renameValue by remember { mutableStateOf("") }
    var deleteDialogVisible by remember { mutableStateOf(false) }
    DisposableEffect(textToSpeech) {
        onDispose {
            ttsPlayer.stop()
            mediaPlayer?.release()
            textToSpeech.shutdown()
        }
    }
    LaunchedEffect(ttsReady) {
        if (ttsReady) {
            val result = textToSpeech.setLanguage(Locale.SIMPLIFIED_CHINESE)
            if (result == TextToSpeech.LANG_MISSING_DATA ||
                result == TextToSpeech.LANG_NOT_SUPPORTED
            ) {
                ttsReady = false
            }
        }
    }
    LaunchedEffect(model.latestReplyId, model.latestAudioId, ttsReady) {
        if (
            ttsReady &&
            model.latestReplyId.isNotBlank() &&
            model.latestAudioId != model.latestReplyId
        ) {
            ttsPlayer.play(model.latestReplyId, model.latestReply)
        }
    }
    LaunchedEffect(model.latestAudioId, model.latestAudioPath) {
        if (model.latestAudioId.isNotBlank() && model.latestAudioPath.isNotBlank()) {
            ttsPlayer.stop()
            mediaPlayer?.release()
            mediaPlayer = MediaPlayer().apply {
                setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_ASSISTANCE_ACCESSIBILITY)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build()
                )
                setDataSource(model.latestAudioPath)
                setOnCompletionListener { cloudAudioPlaying = false }
                setOnErrorListener { _, _, _ ->
                    cloudAudioPlaying = false
                    false
                }
                prepare()
                start()
            }
            cloudAudioPlaying = true
        }
    }
    LaunchedEffect(model.messages.size) {
        if (model.messages.isNotEmpty()) {
            listState.animateScrollToItem(model.messages.lastIndex)
        }
    }
    model.projectMoveReview?.let { review ->
        AlertDialog(
            onDismissRequest = model::dismissProjectMoveReview,
            title = { Text("确认迁移任务") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        "目标：${review.targetName}",
                        fontWeight = FontWeight.SemiBold,
                    )
                    review.goalObjective?.let { Text("Goal 将语义重启并保持暂停：$it") }
                    if (review.automationCount > 0) {
                        Text("${review.automationCount} 个自动任务将改绑到新项目")
                    }
                    if (review.worktreeCount > 0) {
                        Text("${review.worktreeCount} 个干净 worktree 将移除，分支保留")
                    }
                    if (review.hasUnsafeBlockers) {
                        Text("存在运行中对象或不安全 worktree，请先在电脑端处理。")
                    }
                }
            },
            confirmButton = {
                TextButton(
                    onClick = model::confirmSelectedTaskMove,
                    enabled = !review.hasUnsafeBlockers,
                ) { Text("确认迁移") }
            },
            dismissButton = {
                TextButton(onClick = model::dismissProjectMoveReview) { Text("取消") }
            },
        )
    }
    if (renameDialogVisible) {
        AlertDialog(
            onDismissRequest = { renameDialogVisible = false },
            title = { Text("重命名任务") },
            text = {
                OutlinedTextField(
                    value = renameValue,
                    onValueChange = { renameValue = it },
                    singleLine = true,
                    label = { Text("任务标题") },
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        model.renameSelectedTask(renameValue)
                        renameDialogVisible = false
                    },
                    enabled = renameValue.trim().isNotEmpty(),
                ) { Text("保存") }
            },
            dismissButton = {
                TextButton(onClick = { renameDialogVisible = false }) { Text("取消") }
            },
        )
    }
    if (deleteDialogVisible) {
        AlertDialog(
            onDismissRequest = { deleteDialogVisible = false },
            title = { Text("永久删除任务？") },
            text = { Text("仅已归档且空闲的任务可删除；此操作会清除任务内容。") },
            confirmButton = {
                TextButton(onClick = {
                    model.deleteSelectedTask()
                    deleteDialogVisible = false
                }) { Text("永久删除", color = Color(0xFFB3261E)) }
            },
            dismissButton = {
                TextButton(onClick = { deleteDialogVisible = false }) { Text("取消") }
            },
        )
    }
    Column(
        modifier = Modifier
            .fillMaxSize()
            .statusBarsPadding()
            .imePadding(),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 18.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                modifier = Modifier
                    .size(42.dp)
                    .background(Color(0xFF175C45), CircleShape),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    "B",
                    color = Color.White,
                    fontSize = 20.sp,
                    fontWeight = FontWeight.SemiBold,
                )
            }
            Column(modifier = Modifier.weight(1f).padding(start = 12.dp)) {
                Text(
                    "Bigbox",
                    fontSize = 19.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = Color(0xFF17211D),
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(
                        Modifier
                            .size(7.dp)
                            .background(
                                if (model.status == "电脑在线") {
                                    Color(0xFF35A56F)
                                } else {
                                    Color(0xFFE09A3E)
                                },
                                CircleShape,
                            )
                    )
                    Text(
                        model.status,
                        modifier = Modifier.padding(start = 6.dp),
                        fontSize = 12.sp,
                        color = Color(0xFF69736E),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            TextButton(onClick = model::unpair) {
                Text("断开", color = Color(0xFF69736E), fontSize = 13.sp)
            }
        }
        HorizontalDivider(color = Color(0xFFE7E6E0))
        LazyColumn(
            state = listState,
            modifier = Modifier.weight(1f).fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (model.messages.isEmpty()) {
                item {
                    EmptyConversation()
                }
            }
            items(model.messages, key = { it.id }) { message ->
                MessageBubble(message, onQuote = model::quote)
            }
        }
        Surface(
            color = Color(0xFFFFFEFA),
            shadowElevation = 12.dp,
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .navigationBarsPadding()
                    .padding(horizontal = 14.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                model.quotedMessage?.let { quoted ->
                    QuoteComposerPreview(
                        message = quoted,
                        onDismiss = model::clearQuote,
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.Bottom,
                ) {
                    TextButton(onClick = { filePicker.launch(arrayOf("*/*")) }) {
                        Text("📎", fontSize = 18.sp)
                    }
                    Box(modifier = Modifier.weight(1f)) {
                        BasicTextField(
                            value = model.input,
                            onValueChange = { model.input = it },
                            modifier = Modifier
                                .fillMaxWidth()
                                .background(Color(0xFFF3F2ED), RoundedCornerShape(20.dp))
                                .padding(horizontal = 16.dp, vertical = 10.dp)
                                .heightIn(min = 20.dp, max = 120.dp),
                            textStyle = androidx.compose.ui.text.TextStyle(
                                fontSize = 15.sp,
                                color = Color(0xFF17211D),
                            ),
                            decorationBox = { innerTextField ->
                                if (model.input.isEmpty()) {
                                    Text(
                                        if (knowledgeMode) "记录一条知识…" else "发消息给 Bigbox…",
                                        color = Color(0xFF9EA8A3),
                                        fontSize = 15.sp,
                                    )
                                }
                                innerTextField()
                            },
                        )
                    }
                    Button(
                        onClick = if (knowledgeMode) model::saveKnowledge else model::send,
                        modifier = Modifier.size(42.dp),
                        contentPadding = PaddingValues(0.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF175C45)),
                    ) {
                        Text("↑", fontSize = 18.sp, color = Color.White)
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    TextButton(
                        onClick = { knowledgeMode = !knowledgeMode },
                        modifier = Modifier.padding(0.dp),
                    ) {
                        Text(
                            if (knowledgeMode) "💡 知识模式" else "💬 对话模式",
                            fontSize = 12.sp,
                            color = if (knowledgeMode) Color(0xFF175C45) else Color(0xFF69736E),
                        )
                    }
                    Box {
                        TextButton(onClick = { projectMenuExpanded = true }) {
                            Text(
                                model.selectedProject?.name ?: "选择项目",
                                fontSize = 12.sp,
                                color = Color(0xFF69736E),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        DropdownMenu(
                            expanded = projectMenuExpanded,
                            onDismissRequest = { projectMenuExpanded = false },
                        ) {
                            DropdownMenuItem(
                                text = { Text("不指定项目") },
                                onClick = {
                                    model.selectProject(null)
                                    projectMenuExpanded = false
                                },
                            )
                            model.projects.forEach { project ->
                                DropdownMenuItem(
                                    text = { Text(project.name) },
                                    onClick = {
                                        model.selectProject(project)
                                        projectMenuExpanded = false
                                    },
                                )
                            }
                        }
                    }
                    if (model.selectedProject != null) {
                        TextButton(onClick = { model.requestProjectTree(".") }) {
                            Text("📂 文件", fontSize = 12.sp, color = Color(0xFF69736E))
                        }
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(modifier = Modifier.weight(1f)) {
                        TextButton(onClick = { taskMenuExpanded = true }) {
                            Text(
                                model.selectedTask?.title ?: "当前手机对话",
                                fontSize = 12.sp,
                                color = Color(0xFF69736E),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        DropdownMenu(
                            expanded = taskMenuExpanded,
                            onDismissRequest = { taskMenuExpanded = false },
                        ) {
                            DropdownMenuItem(
                                text = { Text("当前手机对话") },
                                onClick = {
                                    model.selectTask(null)
                                    taskMenuExpanded = false
                                },
                            )
                            model.tasks.forEach { task ->
                                DropdownMenuItem(
                                    text = {
                                        Text(
                                            if (task.projectName.isBlank()) task.title
                                            else "${task.title} · ${task.projectName}",
                                        )
                                    },
                                    onClick = {
                                        model.selectTask(task)
                                        taskMenuExpanded = false
                                    },
                                )
                            }
                        }
                    }
                    TextButton(onClick = model::requestTasks) {
                        Text("同步", fontSize = 12.sp)
                    }
                    if (model.selectedTask != null) {
                        TextButton(onClick = model::previewSelectedTaskMove) {
                            Text("迁移到此项目", fontSize = 12.sp)
                        }
                        Box {
                            TextButton(onClick = { taskActionMenuExpanded = true }) {
                                Text("管理", fontSize = 12.sp)
                            }
                            DropdownMenu(
                                expanded = taskActionMenuExpanded,
                                onDismissRequest = { taskActionMenuExpanded = false },
                            ) {
                                DropdownMenuItem(
                                    text = { Text("重命名") },
                                    onClick = {
                                        renameValue = model.selectedTask?.title.orEmpty()
                                        renameDialogVisible = true
                                        taskActionMenuExpanded = false
                                    },
                                )
                                DropdownMenuItem(
                                    text = {
                                        Text(if (model.selectedTask?.pinned == true) "取消置顶" else "置顶")
                                    },
                                    onClick = {
                                        model.toggleSelectedTaskPin()
                                        taskActionMenuExpanded = false
                                    },
                                )
                                DropdownMenuItem(
                                    text = {
                                        Text(if (model.selectedTask?.archived == true) "恢复" else "归档")
                                    },
                                    onClick = {
                                        model.toggleSelectedTaskArchive()
                                        taskActionMenuExpanded = false
                                    },
                                )
                                DropdownMenuItem(
                                    text = {
                                        Text(
                                            if (model.selectedTask?.collaborationMode == "plan") {
                                                "切换到 Build"
                                            } else {
                                                "切换到 Plan"
                                            },
                                        )
                                    },
                                    onClick = {
                                        model.setSelectedTaskMode(
                                            if (model.selectedTask?.collaborationMode == "plan") {
                                                "build"
                                            } else {
                                                "plan"
                                            },
                                        )
                                        taskActionMenuExpanded = false
                                    },
                                )
                                DropdownMenuItem(
                                    text = { Text("分叉") },
                                    onClick = {
                                        model.forkSelectedTask()
                                        taskActionMenuExpanded = false
                                    },
                                )
                                DropdownMenuItem(
                                    text = { Text("永久删除") },
                                    onClick = {
                                        deleteDialogVisible = true
                                        taskActionMenuExpanded = false
                                    },
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@androidx.compose.runtime.Composable
private fun EmptyConversation() {
    Column(
        modifier = Modifier.fillMaxWidth().padding(top = 60.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text("👋", fontSize = 40.sp)
        Text(
            "发一条消息开始对话",
            modifier = Modifier.padding(top = 12.dp),
            color = Color(0xFF69736E),
            fontSize = 15.sp,
        )
    }
}

@androidx.compose.runtime.Composable
private fun MessageBubble(message: ChatMessage, onQuote: (ChatMessage) -> Unit) {
    val clipboardManager = LocalClipboardManager.current
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .pointerInput(message.id) {
                detectTapGestures(
                    onLongPress = {
                        clipboardManager.setText(AnnotatedString(message.text))
                    },
                    onDoubleTap = { onQuote(message) },
                )
            },
        horizontalArrangement = if (message.fromMe) Arrangement.End else Arrangement.Start,
    ) {
        Column(
            modifier = Modifier
                .widthIn(max = 300.dp)
                .background(
                    if (message.fromMe) Color(0xFF175C45) else Color(0xFFFFFEFA),
                    RoundedCornerShape(
                        topStart = 16.dp,
                        topEnd = 16.dp,
                        bottomStart = if (message.fromMe) 16.dp else 4.dp,
                        bottomEnd = if (message.fromMe) 4.dp else 16.dp,
                    ),
                )
                .padding(horizontal = 14.dp, vertical = 10.dp),
        ) {
            message.quotedText?.let { quoted ->
                Text(
                    quoted,
                    fontSize = 12.sp,
                    color = if (message.fromMe) Color(0xFFB8D4C8) else Color(0xFF9EA8A3),
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(bottom = 6.dp)
                        .background(
                            if (message.fromMe) Color(0xFF1A6B50) else Color(0xFFF3F2ED),
                            RoundedCornerShape(8.dp),
                        )
                        .padding(8.dp),
                )
            }
            Text(
                markdownText(message.text, message.fromMe),
                fontSize = 15.sp,
                color = if (message.fromMe) Color.White else Color(0xFF17211D),
            )
        }
    }
}

@androidx.compose.runtime.Composable
private fun QuoteComposerPreview(message: ChatMessage, onDismiss: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .background(Color(0xFFF3F2ED), RoundedCornerShape(10.dp))
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            modifier = Modifier
                .widthIn(max = 260.dp)
                .weight(1f),
        ) {
            Text(
                message.text,
                fontSize = 13.sp,
                color = Color(0xFF69736E),
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
        TextButton(onClick = onDismiss, modifier = Modifier.padding(start = 8.dp)) {
            Text("✕", fontSize = 14.sp, color = Color(0xFF69736E))
        }
    }
}

@androidx.compose.runtime.Composable
private fun ToolPill(label: String) {
    Box(
        modifier = Modifier
            .background(Color(0xFFE8F5EE), RoundedCornerShape(12.dp))
            .padding(horizontal = 10.dp, vertical = 4.dp),
    ) {
        Text(label, fontSize = 11.sp, color = Color(0xFF175C45))
    }
}
