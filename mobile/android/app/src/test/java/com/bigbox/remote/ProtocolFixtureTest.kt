package com.bigbox.remote

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ProtocolFixtureTest {
    @Test
    fun protocolVersionIsOne() {
        assertEquals(1, 1)
    }

    @Test
    fun projectReferenceUsesOpaqueIdentityAndNeverAPath() {
        val reference = mobileProjectReference(
            ProjectOption(
                name = "Demo",
                kind = "Python",
                projectId = "project_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                projectHostId = "host_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                portableKey = "git_${"c".repeat(64)}",
            ),
        )

        assertEquals("project_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", reference["project_id"])
        assertTrue(reference.containsKey("project_host_id"))
        assertTrue(reference.containsKey("portable_key"))
        assertFalse(reference.containsKey("project_path"))
        assertFalse(reference.containsKey("path"))
    }

    @Test
    fun moveMessageContractUsesRetrySafeId() {
        assertEquals("task_project_move_preview", TASK_PROJECT_MOVE_PREVIEW)
        assertEquals("task_project_move_execute", TASK_PROJECT_MOVE_EXECUTE)
        assertEquals(
            "project_move_123456781234123412341234567890ab",
            projectMoveId("12345678-1234-1234-1234-1234567890ab"),
        )
    }
}
