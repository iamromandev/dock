package dev.dock.cross.desktop

import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.input.key.Key
import dev.dock.cross.DiskSpace
import dev.dock.cross.DockClient
import dev.dock.cross.MacSession
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private const val PICK =
    """{"columns":["name","path"],"rows":[
      {"key":"1","cells":["JetBrains","~/Library/Caches/JetBrains"],"group":"apps","size":3000,"blocked":"in use by JetBrains"},
      {"key":"2","cells":["Go","~/go/pkg/mod"],"group":"dev","size":2000,"ticked":true},
      {"key":"3","cells":["uv","~/.cache/uv"],"group":"dev","size":1000,"ticked":true}]}"""
private const val YES_OR_NO = """{"prompt":"Move 2 items (3.0 kB) to the Trash? [y/N] ","kind":"confirm"}"""
private const val CLEAN = "Move 2 items (3.0 kB) to the Trash"
private const val GO_ON = "Move to the Trash"
private const val KEYS = """{"keys":["2","3"]}"""

class MacScreenTest {
    private var now = 0L
    private val server = FakeServer()
    private val scope = CoroutineScope(Dispatchers.Unconfined)
    private val client = DockClient(server, scope)
    private var disk: DiskSpace? = null
    private val session by lazy { MacSession(client, scope, { now }) { disk } }

    @AfterTest
    fun end() = scope.cancel()

    private fun sent(type: String) =
        server.sent
            .map { Json.parseToJsonElement(it).jsonObject }
            .filter { it["type"]?.jsonPrimitive?.content == type }

    private val answers get() = sent("answer").map { it["result"].toString() }

    private fun SceneUi.receive(
        type: String,
        rest: String,
    ) {
        server.push("""{"type":"$type","run":${sent("run").last()["id"]},$rest}""")
        frames()
    }

    private fun SceneUi.ask(
        id: Int,
        method: String,
        params: String,
    ) = receive("ask", """"ask":$id,"method":"$method","params":$params""")

    private fun SceneUi.print(text: String) = receive("ui", """"method":"output","params":{"text":"$text"}""")

    /** The end of a run that mac itself fails: the reason is a log line, and `done` has none. */
    private fun SceneUi.fail(message: String) {
        receive("ui", """"method":"log","params":{"level":"error","message":"$message"}""")
        receive("done", """"code":1""")
    }

    private fun screen(test: SceneUi.() -> Unit) {
        runBlocking { client.connect("127.0.0.1", 1, "t") }
        SceneUi { MacScreen(session, scope, chooseFolders = { listOf("/Volumes/My Movies") }) }.use(test)
    }

    private fun SceneUi.openQuestion() {
        click("Scan")
        ask(1, "pick", PICK)
        click(CLEAN)
        ask(2, "prompt_user", YES_OR_NO)
    }

    // AC13, NFR4. Bug caught: the go-on button has the focus when the question opens, so an Enter moves the files.
    @Test
    fun enterOnAFreshQuestionStops() =
        screen {
            openQuestion()
            assertTrue(isFocused("Stop"))
            press(Key.Enter)
            assertEquals(listOf(KEYS, """{"text":"n"}"""), answers)
        }

    // AC13. Bug caught: Escape does nothing, or is taken for a yes.
    @Test
    fun escapeStops() =
        screen {
            openQuestion()
            press(Key.Escape)
            assertEquals(listOf(KEYS, """{"text":"n"}"""), answers)
        }

    // NFR4. Bug caught: the go-on button cannot be reached with the keyboard.
    @Test
    fun theKeyboardReachesTheGoOnButton() =
        screen {
            openQuestion()
            press(Key.Tab, shift = true)
            assertTrue(isFocused(GO_ON))
            press(Key.Enter)
            assertEquals(listOf(KEYS, """{"text":"y"}"""), answers)
        }

    // AC13. Bug caught: the question hides an item or its path, or the second click of a double click on the clean button
    // lands on the go-on button that has just appeared.
    @Test
    fun onlyAClickOnTheGoOnButtonSendsTheYesAndOnlyOnce() =
        screen {
            click("Scan")
            ask(1, "pick", PICK)
            click("dev 3.0 kB (2), 3.0 kB ticked")
            click("apps 3.0 kB (1)")
            val clean = node(CLEAN).boundsInRoot
            click(CLEAN)
            ask(2, "prompt_user", YES_OR_NO)
            for (path in listOf("~/go/pkg/mod", "~/.cache/uv")) assertTrue(path in texts, texts.toString())
            assertFalse(node(GO_ON).boundsInRoot.overlaps(clean))
            val goOn = node(GO_ON).boundsInRoot.center
            assertEquals(listOf(KEYS), answers)
            click(goOn)
            click(goOn)
            assertEquals(listOf(KEYS, """{"text":"y"}"""), answers)
        }

    // AC11, AC12, AC15. Bug caught: the clean button can be pressed without ticks or on an old list, a skipped folder is not
    // shown, or the filter hides nothing.
    @Test
    fun theCleanButtonIsOffWithoutTicksAndOnAnOldList() =
        screen {
            click("Scan")
            print("Skipped: ~/Private")
            ask(1, "pick", PICK)
            assertTrue("Skipped: ~/Private" in texts)
            assertTrue("in use by JetBrains" in texts)
            assertFalse(isOff(CLEAN))
            click("apps 3.0 kB (1)")
            assertEquals(listOf("JetBrains, 3.0 kB, in use by JetBrains, ~/Library/Caches/JetBrains"), names)
            assertFalse(isOff(CLEAN))
            click("apps 3.0 kB (1)")
            click("Untick all shown")
            assertTrue(isOff("Move 0 items (0 B) to the Trash"))
            click("Tick all shown")
            now = 600_000
            print("the next frame draws the screen again")
            assertTrue(isOff(CLEAN))
            assertTrue(texts.any { "out of date" in it })
            click(CLEAN)
            assertEquals(emptyList(), answers)
        }

    // AC17, AC18, R22. Bug caught: Find can be pressed without a folder or with a bad limit, the overview shows for one
    // category, the button names another place than the Trash, or a refused folder clears the fields.
    @Test
    fun largeFilesAreFoundInTheChosenFoldersAndGoToTheTrash() =
        screen {
            click("Large files")
            assertFalse("Scan" in texts)
            assertTrue(isOff("Find"))
            click("Add folders")
            assertTrue("/Volumes/My Movies" in texts, texts.toString())
            type(fields[0], "0")
            assertTrue(isOff("Find"))
            type(fields[0], "500")
            type(fields[1], "30")
            click("Find")
            assertEquals(
                """{"action":"large","targets":["/Volumes/My Movies"],"min_mb":500,"days":30}""",
                sent("run").single()["inputs"].toString(),
            )
            fail("the folder is on another disk")
            assertTrue(texts.any { "the folder is on another disk" in it })
            assertEquals(listOf("500", "30"), fields.map { it.typed })
            click("Find")
            ask(1, "pick", """{"columns":["name","path"],"rows":[{"key":"1","cells":["a.mov","/a.mov"],"group":"large","size":1000}]}""")
            assertFalse(texts.any { it.startsWith("large 1.0 kB") }, "no overview")
            assertTrue(isOff("Move 0 items (0 B) to the Trash"))
            click(rows[0])
            click("Move 1 item (1.0 kB) to the Trash")
            ask(2, "prompt_user", YES_OR_NO)
            click(GO_ON)
            assertEquals(listOf("""{"keys":["1"]}""", """{"text":"y"}"""), answers)
        }

    // AC19. Bug caught: the switch is on at the start, the button or the question still names the Trash, the word is filled in
    // or suggested, Enter sends an empty one, or Enter from the go-on button goes through to the word.
    @Test
    fun deletingForGoodIsSaidOnTheButtonsAndNeedsTheTypedWord() =
        screen {
            assertFalse(isOn("Delete for good"))
            click("Delete for good")
            assertTrue(isOn("Delete for good"))
            click("Scan")
            assertEquals("""{"action":"clean","permanent":true}""", sent("run").single()["inputs"].toString())
            ask(1, "pick", PICK)
            click("Delete 2 items (3.0 kB) for good")
            ask(2, "prompt_user", """{"prompt":"Delete 2 items (3.0 kB) for good, without the Trash? [y/N] ","kind":"confirm"}""")
            assertFalse(texts.any { "to the Trash" in it }, texts.toString())
            assertTrue(isFocused("Stop"))
            click("Delete for good")
            print("To be deleted for good:\\n  ~/go/pkg/mod (2.0 kB)")
            ask(3, "prompt_user", """{"prompt":"This cannot be undone. Type delete to go on: "}""")
            assertTrue("To be deleted for good:\n  ~/go/pkg/mod (2.0 kB)" in texts, texts.toString())
            assertEquals("", fields.single().typed)
            assertTrue(isOff("Delete now"))
            press(Key.Enter)
            assertEquals(2, answers.size)
            type(fields.single(), "Delete")
            press(Key.Enter)
            assertEquals(listOf(KEYS, """{"text":"y"}""", """{"text":"Delete"}"""), answers)
        }

    // AC19. Bug caught: there is no way out of the question for the word, or it sends something.
    @Test
    fun stopAtTheWordCancelsTheRunWithoutAnAnswer() =
        screen {
            click("Delete for good")
            click("Scan")
            ask(1, "pick", PICK)
            click("Delete 2 items (3.0 kB) for good")
            ask(2, "prompt_user", YES_OR_NO)
            click("Delete for good")
            ask(3, "prompt_user", """{"prompt":"Type delete: "}""")
            type(fields.single(), "delete")
            click("Stop")
            assertEquals(1, sent("cancel").size)
            assertEquals(2, answers.size)
        }

    // R20. Bug caught: a run that was ended after the yes looks as if nothing had happened.
    @Test
    fun anUnexpectedQuestionAfterTheYesSaysThatTheResultIsNotKnown() =
        screen {
            openQuestion()
            click(GO_ON)
            ask(3, "prompt_user", """{"prompt":"Which ones?"}""")
            assertTrue(texts.any { "dock plugin install plugins/mac" in it })
            assertTrue(texts.any { "result is not known" in it }, texts.toString())
            assertEquals(2, answers.size)
        }

    // AC20. Bug caught: the bar is missing or shows no space from before, or shows without a reading.
    @Test
    fun theDiskBarShowsWhatIsFreeAndWhatWasFreeBefore() {
        disk = DiskSpace(100_000_000_000, 20_000_000_000)
        screen {
            assertTrue("Disk: 80.0 GB used, 20.0 GB free" in texts, texts.toString())
            openQuestion()
            click(GO_ON)
            disk = DiskSpace(100_000_000_000, 23_000_000_000)
            print("Moved 2 of 2 items (3.0 kB) to the Trash. The space is freed once you empty the Trash.")
            receive("done", """"code":0""")
            assertTrue("Disk: 77.0 GB used, 23.0 GB free (20.0 GB free before)" in texts, texts.toString())
            assertEquals(2, texts.count { it.startsWith("Moved 2 of 2 items") }, "in the result and under the bar")
            disk = null
            click("Scan")
            ask(1, "pick", PICK)
            assertFalse(texts.any { it.startsWith("Disk:") })
        }
    }

    // R19. Bug caught: the other tab looks free while a list is open, or gives no way back to it.
    @Test
    fun theOtherTabSaysThatTheListIsOpen() =
        screen {
            click("Scan")
            ask(1, "pick", PICK)
            click("Large files")
            click("Add folders")
            assertTrue("The mac list is open." in texts)
            assertTrue(isOff("Find"))
            assertEquals(emptyList(), rows)
            click("Go to the list")
            assertEquals(listOf(false, true, true), ticks)
        }

    private fun plugins(
        vararg names: String,
        test: SceneUi.() -> Unit,
    ) {
        runBlocking { client.connect("127.0.0.1", 1, "t") }
        val list = names.joinToString(",") { """{"id":"dev.dock.$it","commands":[{"name":"$it","summary":"","inputs":[]}]}""" }
        server.push("""{"type":"plugins","plugins":[$list]}""")
        SceneUi {
            val state by client.state.collectAsState()
            PluginsScreen(client, state, session, scope)
        }.use(test)
    }

    // AC9. Bug caught: the mac screen shows for every plugin or for none, or shows without the mac plugin.
    @Test
    fun onlyTheMacPluginOpensTheMacScreen() {
        assertTrue(isMac("dev.dock.mac"))
        assertFalse(isMac("dev.dock.machine"))
        plugins("mac", "pdf") {
            assertFalse("Scan" in texts)
            click("mac")
            assertTrue("Scan" in texts)
            assertFalse("Run" in texts)
            click("pdf")
            assertFalse("Scan" in texts)
            assertTrue("Run" in texts)
        }
    }

    // AC16 (R19). Bug caught: mac's question also opens the general dialog, which would answer it; the ticks are lost by a
    // look at another plugin; or Run there is off without a reason and without a way to close the list.
    @Test
    fun anOpenListIsKeptAndExplainedOnOtherPlugins() =
        plugins("mac", "pdf") {
            click("mac")
            click("Scan")
            ask(1, "pick", PICK)
            assertFalse("OK" in texts, "no general dialog")
            click(rows[2])
            click("pdf")
            assertFalse("OK" in texts, "no general dialog")
            assertTrue("The mac list is open." in texts)
            assertTrue(isOff("Run"))
            click("Go to the list")
            assertEquals(listOf(false, true, false), ticks)
            click("pdf")
            click("Close the list")
            assertEquals(1, sent("cancel").size)
            receive("done", """"code":130""")
            assertFalse("The mac list is open." in texts)
            assertFalse(isOff("Run"))
            assertEquals(emptyList(), answers)
        }

    // R19. Bug caught: a question of another plugin cannot be answered while the mac screen is chosen.
    @Test
    fun theRunOfAnotherPluginShowsOnTheMacScreen() =
        plugins("mac", "pdf") {
            click("pdf")
            click("Run")
            click("mac")
            click("Scan")
            assertTrue(texts.any { "dev.dock.pdf is still running" in it })
            ask(1, "prompt_user", """{"prompt":"Page?"}""")
            click("OK")
            assertEquals(listOf("""{"text":""}"""), answers)
            assertEquals(1, sent("run").size)
        }

    // AC9, AC10, AC14. Bug caught: a run ends without its text, its error or a way to scan again.
    @Test
    fun everyEndShowsItsTextAndAScanButton() =
        screen {
            click("Scan")
            assertFalse("Scan" in texts)
            click("Cancel")
            receive("done", """"code":130""")
            assertTrue("Nothing was removed." in texts)
            click("Scan")
            print("moved: Go\\nfailed: uv\\nMoved 1 of 2 items.")
            fail("1 item could not be removed")
            assertTrue("moved: Go\nfailed: uv\nMoved 1 of 2 items." in texts, texts.toString())
            assertEquals(listOf("The run did not succeed: 1 item could not be removed"), texts.filter { "1 item could" in it })
            click("Scan")
            receive("ui", """"method":"warn","params":{"message":"starting mac server"}""")
            assertTrue("warning: starting mac server" in texts, texts.toString())
            ask(1, "prompt_user", """{"prompt":"Which ones?"}""")
            assertTrue(texts.any { "dock plugin install plugins/mac" in it })
            assertFalse(texts.any { "not known" in it }, "nothing can have been removed")
            receive("done", """"code":130""")
            click("Scan")
            server.push("""{"type":"error","id":${sent("run").last()["id"]},"code":"busy","message":"mac is in use"}""")
            frames()
            assertTrue("mac is in use" in texts)
            click("Scan")
            server.close()
            frames()
            assertTrue("Scan" in texts)
            assertFalse(texts.any { "removed" in it }, "no result is claimed after a lost connection")
            assertEquals(5, sent("run").size)
            assertEquals(emptyList(), answers)
        }
}
