package com.bigbox.remote

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class TtsChunkingTest {
    @Test
    fun longReplyIsSplitWithoutLosingText() {
        val text = "第一句话。".repeat(1_000)
        val chunks = splitForTts(text, 300)

        assertTrue(chunks.size > 1)
        assertTrue(chunks.all { it.length <= 300 })
        assertEquals(text, chunks.joinToString(""))
    }

    @Test
    fun sentenceBoundaryIsPreferred() {
        val text = "第一句话。第二句话很长。第三句话。"
        val chunks = splitForTts(text, 10)

        assertEquals(text, chunks.joinToString(""))
        assertTrue(chunks.all { it.length <= 10 })
        assertTrue(chunks.dropLast(1).all { it.last() in "。！？；.!?;\n" })
    }

    @Test
    fun blankReplyProducesNoSpeechChunks() {
        assertTrue(splitForTts("   ").isEmpty())
    }

    @Test
    fun conservativeEngineChunkSizeStillPreservesCompleteReply() {
        val text = "手机端需要完整播报这一段回复。".repeat(400)
        val chunks = splitForTts(text, 800)

        assertTrue(chunks.size > 1)
        assertTrue(chunks.all { it.length <= 800 })
        assertEquals(text, chunks.joinToString(""))
    }
}
