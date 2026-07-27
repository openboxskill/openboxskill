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
    val path: String,
    val kind: String,
)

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
    var projectRelativePath by mutableStateOf(".")
    val projects = mutableStateListOf<ProjectOption>()
    val projectEntries = mutableStateListOf<ProjectTreeEntry>()
    val selectedProjectFiles = mutableStateListOf<String>()
    val messages = mutableStateListOf<ChatMessage>()

    private val store = PairingStore(application)
    private val inbox = InboxStore(application)
    private var config: PairingConfig? = store.load()
    private val receivedIds = mutableSetOf<String>()
    private var inboxPollingStarted = false

    init {
        paired = config != null
        if (paired) {
            status = "正在连接电脑…"
            startInboxPolling()
            startPushService()
            requestHistory()
            requestProjects()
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
                    val request = EnvelopeCrypto.encrypt(
                        current.encryptionKey,
                        JSONObject()
                            .put("type", "project_tree_request")
                            .put("project_path", project.path)
                            .put("relative_path", relativePath),
                    )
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
                        .put("type", messageType)
                        .put("text", outboundText)
                    selectedProject?.let { project ->
                        payload.put(
                            "project_context",
                            JSONObject()
                                .put("project_name", project.name)
                                .put("project_path", project.path)
                                .put("relative_path", projectRelativePath)
                                .put("selected_files", org.json.JSONArray(selectedProjectFiles.toList())),
                        )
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
                                        val path = item.optString("path").trim()
                                        if (path.isBlank()) continue
                                        add(
                                            ProjectOption(
                                                name = item.optString("name", path),
                                                path = path,
                                                kind = item.optString("kind", "Project"),
                                            )
                                        )
                                    }
                                }
                            }
                            projects.clear()
                            projects.addAll(restored)
                            val previousPath = selectedProject?.path
                            selectedProject = projects.firstOrNull { it.path == previousPath }
                                ?: projects.firstOrNull { it.name == "Bigbox-AI-Agent" }
                            status = "项目列表已同步"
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
