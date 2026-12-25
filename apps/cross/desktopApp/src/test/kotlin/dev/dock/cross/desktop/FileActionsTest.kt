package dev.dock.cross.desktop

import kotlinx.coroutines.runBlocking
import java.io.File
import kotlin.io.path.ExperimentalPathApi
import kotlin.io.path.createTempDirectory
import kotlin.io.path.deleteRecursively
import kotlin.io.path.writeText
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals

@OptIn(ExperimentalPathApi::class)
class FileActionsTest {
    private val dir = createTempDirectory("actions")
    private val done = mutableListOf<Pair<String, File>>()
    private val actions = DesktopFileActions("Mac OS X", { done += "open" to it }, { done += "select" to it })

    @AfterTest
    fun end() = dir.deleteRecursively()

    private fun file(name: String) = dir.resolve(name).also { it.writeText("x") }.toString()

    // R8. Bug caught: the Finder is named on another system, or the Mac gets the general label.
    @Test
    fun theRevealActionIsNamedForTheSystem() {
        assertEquals("Show in Finder", actions.revealLabel)
        assertEquals("Show in folder", DesktopFileActions("Linux", {}, null).revealLabel)
    }

    // R8, R9. Bug caught: Open reveals, reveal opens the file, or without a selector nothing is shown.
    @Test
    fun openOpensTheFileAndRevealSelectsItOrOpensItsFolder() =
        runBlocking {
            val wav = file("x.wav")
            assertEquals(null, actions.open(wav))
            assertEquals(null, actions.reveal(wav))
            assertEquals(null, DesktopFileActions("Linux", { done += "open" to it }, null).reveal(wav))
            assertEquals(listOf("open" to File(wav), "select" to File(wav), "open" to dir.toFile()), done)
        }

    // NFR2. Bug caught: a script is run through Open because only the button was hidden.
    @Test
    fun aTypeThatMustNotBeOpenedIsRefused() =
        runBlocking {
            assertEquals("This type of file is not opened from here.", actions.open(file("x.command")))
            assertEquals(emptyList(), done)
        }

    // Edge case. Bug caught: a result deleted after `done` throws, or nothing is said.
    @Test
    fun aMissingFileIsSaidAndNothingIsStarted() =
        runBlocking {
            val gone = dir.resolve("gone.wav").toString()
            assertEquals("The file is no longer there.", actions.open(gone))
            assertEquals("The file is no longer there.", actions.reveal(gone))
            assertEquals(emptyList(), done)
        }
}
