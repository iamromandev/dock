package dev.dock.cross

import kotlin.test.Test
import kotlin.test.assertEquals

class GrantsTest {
    // AC9, R11. Bug caught: a grant is shown in other words, or one the app does not know is left out or reworded.
    @Test
    fun everyGrantHasItsWordsAndAnUnknownOneIsShownAsSent() {
        val sent = listOf("perm:network", "perm:fs:read:in", "perm:fs:write:cwd", "perm:llm", "env:DOCK_X", "perm:camera", "gpu")
        assertEquals(
            listOf(
                "internet access",
                "reading the files given to it",
                "writing to the results folder",
                "using the local model",
                "reading the variable DOCK_X",
                "perm:camera",
                "gpu",
            ),
            sent.map(::grantText),
        )
    }

    // AC9, R11. Bug caught: the own program is named without its command or its port.
    @Test
    fun theOwnProgramIsNamedWithItsCommandAndPort() {
        assertEquals("starting a program on this Mac: serve 'a b', port 2000", programText(ProgramInfo("serve 'a b'", 2000)))
    }
}
