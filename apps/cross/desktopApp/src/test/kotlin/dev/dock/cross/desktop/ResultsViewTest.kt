package dev.dock.cross.desktop

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.Clipboard
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.platform.NativeClipboard
import dev.dock.cross.DockClient
import dev.dock.cross.DoneInfo
import dev.dock.cross.MacSession
import dev.dock.cross.ResultFile
import dev.dock.cross.RunState
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.jsonObject
import java.awt.datatransfer.DataFlavor
import java.awt.datatransfer.Transferable
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.io.path.ExperimentalPathApi
import kotlin.io.path.createTempDirectory
import kotlin.io.path.deleteRecursively
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private const val MORE = "Only the first 100 files are listed."
private const val REVEAL = "Show in Finder"

private class FakeActions(
    private val answer: String? = null,
) : FileActions {
    val asked = mutableListOf<String>()
    override val revealLabel = REVEAL

    override suspend fun open(path: String) = answer.also { asked += "open $path" }

    override suspend fun reveal(path: String) = answer.also { asked += "reveal $path" }
}

@OptIn(ExperimentalComposeUiApi::class)
internal class FakeClipboard : Clipboard {
    var text: String? = null

    @Suppress("OVERRIDE_DEPRECATION")
    override val nativeClipboard: NativeClipboard get() = error("not used")

    override suspend fun getClipEntry(): ClipEntry? = null

    override suspend fun setClipEntry(clipEntry: ClipEntry?) {
        text = (clipEntry?.nativeClipEntry as? Transferable)?.getTransferData(DataFlavor.stringFlavor) as? String
    }
}

@OptIn(ExperimentalPathApi::class)
class ResultsViewTest {
    private val server = FakeServer()
    private val scope = CoroutineScope(Dispatchers.Unconfined)
    private val client = DockClient(server, scope)
    private val dir = createTempDirectory("results")

    @AfterTest
    fun end() {
        scope.cancel()
        dir.deleteRecursively()
    }

    private fun view(
        vararg files: ResultFile,
        more: Boolean = false,
        actions: FileActions = FakeActions(),
        load: PreviewLoader = { Preview.None },
        test: SceneUi.() -> Unit,
    ) {
        val run = RunState("r1", "p", "c", done = DoneInfo(0, null, files.toList(), more))
        SceneUi { RunView(run, client, scope, tools = ResultTools(load = load, actions = actions)) }.use(test)
    }

    /** The plugins screen with the form of a command that takes [inputs], while its run, which gets the id, goes on. */
    private fun screen(
        inputs: String,
        load: PreviewLoader = { Preview.None },
        test: (SceneUi, JsonElement?) -> Unit,
    ) {
        runBlocking { client.connect("127.0.0.1", 1, "t") }
        server.push(
            """{"type":"plugins","id":"L","plugins":[{"id":"p","commands":[{"name":"make","summary":"","inputs":[$inputs]}]}]}""",
        )
        val mac = MacSession(client, scope, { 0L }) { null }
        SceneUi {
            val state by client.state.collectAsState()
            PluginsScreen(client, state, mac, scope, ResultTools(load = load, actions = FakeActions()))
        }.use { ui ->
            ui.click("make")
            // not through the button, which a tall form has below the window
            runBlocking { client.run("p", "make", null) }
            test(ui, Json.parseToJsonElement(server.sent.last()).jsonObject["id"])
        }
    }

    // AC3, AC5, NFR6. Bug caught: a result has no name or size, the picture has no description, or `more` is not said.
    @Test
    fun aPictureIsShownWithItsNameSizeAndDescription() {
        val picture: PreviewLoader = { Preview.Picture(ImageBitmap(6, 4)) }
        view(ResultFile("/o/a.png", 3000), more = true, load = picture) {
            assertTrue(texts.containsAll(listOf("a.png", "3.0 kB", MORE)), "$texts")
            assertEquals(listOf("a.png"), descriptions)
        }
        view(ResultFile("/o/a.png", 3000), load = picture) { assertFalse(MORE in texts) }
    }

    // AC6. Bug caught: a text result is not shown, or nothing says that it was cut.
    @Test
    fun aTextIsShownWithANoteWhenItWasCut() {
        view(ResultFile("/o/a.md", 1), load = { Preview.Words("# Title", cut = true) }) {
            assertTrue(texts.containsAll(listOf("# Title", "Only the first 256 KiB is shown.")), "$texts")
        }
    }

    // AC7, NFR2. Bug caught: Open is offered for a page or a script, or a file cannot be shown in its folder.
    @Test
    fun everyFileCanBeShownInItsFolderAndOnlyAKnownTypeOpened() {
        val actions = FakeActions()
        view(ResultFile("/o/x.html", 1), ResultFile("/o/x.wav", 1), ResultFile("/o/x.command", 1), actions = actions) {
            assertEquals(3, texts.count { it == REVEAL })
            click("Open")
            assertEquals(listOf("open /o/x.wav"), actions.asked)
        }
    }

    // AC8. Bug caught: one preview that fails hides the others.
    @Test
    fun aPreviewThatFailsSaysWhyBesideAGoodOne() {
        val good = picture(dir, "good.png")
        view(ResultFile("$dir/gone.png", 1), ResultFile("$good", 1), load = ::loadPreview) {
            assertTrue("The file is no longer there." in texts, "$texts")
            assertEquals(listOf("good.png"), descriptions)
        }
    }

    // Edge case. Bug caught: the message of an action that failed is dropped.
    @Test
    fun theMessageOfAnActionThatFailedIsShown() {
        val actions = FakeActions("The file is no longer there.")
        view(ResultFile("/o/a.wav", 1), actions = actions) {
            click(REVEAL)
            assertEquals(listOf("reveal /o/a.wav"), actions.asked)
            assertTrue("The file is no longer there." in texts)
        }
    }

    // AC9, NFR4. Bug caught: the screen waits for a preview, or the form pushes the results out of the window.
    @Test
    fun theFormTakesTextWhileAPreviewIsStillLoading() {
        val held = CompletableDeferred<Preview>()
        val inputs = (1..12).joinToString { """{"name":"field$it","type":"string","required":false,"default":null}""" }
        screen(inputs, { held.await() }) { ui, id ->
            server.push("""{"type":"done","run":$id,"code":0,"files":[{"path":"/o/a.png","size":1}]}""")
            ui.frames()
            assertTrue("a.png" in ui.texts, "${ui.texts}")
            assertTrue(ui.node("a.png").boundsInRoot.height > 0f, "the results have no room below the form")
            assertEquals(emptyList(), ui.descriptions)
            ui.type(ui.fields.first(), "typed")
            assertEquals("typed", with(ui) { fields.first().typed })
            held.complete(Preview.Picture(ImageBitmap(6, 4)))
            ui.frames()
            assertEquals(listOf("a.png"), ui.descriptions)
        }
    }

    // AC9. Bug caught: a short form keeps half of the window, and the run stops partway down.
    @Test
    fun aRunBelowAShortFormReachesTheBottom() =
        screen("""{"name":"field","type":"string","required":false,"default":null}""") { ui, id ->
            val text = "line\\n".repeat(200)
            server.push("""{"type":"ui","run":$id,"method":"output","params":{"text":"$text"}}""")
            ui.frames()
            // the window is 700 high, with a margin of 12 for the screen and 4 for the button
            assertEquals(684f, ui.node("Cancel run").boundsInRoot.bottom, 1f)
        }

    private val many = (1..20).map { ResultFile("/o/$it.png", 1) }.toTypedArray()

    private fun SceneUi.wheel(by: Float) = scroll(Offset(450f, 350f), by)

    // R10, NFR4. Bug caught: a result that comes back into view is loaded again, or has lost its message; or all are loaded at once.
    @Test
    fun aResultThatComesBackIsAsItWasLeft() {
        val loaded = mutableListOf<String>()
        val load: PreviewLoader = {
            loaded += it.name
            Preview.Picture(ImageBitmap(600, 100))
        }
        view(*many, actions = FakeActions("It failed."), load = load) {
            assertTrue(loaded.size < many.size, "$loaded")
            click(nodes(REVEAL).first())
            // the item with the focus is never dropped, so it moves on to the next
            click(nodes(REVEAL)[1])
            assertEquals(2, nodes("It failed.").size)
            wheel(1000f)
            assertFalse("1.png" in texts, "$texts")
            wheel(-1000f)
            assertTrue("1.png" in texts && nodes("It failed.").size == 2, "$texts")
            assertEquals(1, loaded.count { it == "1.png" }, "$loaded")
        }
    }

    // NFR3. Bug caught: every picture that was seen is kept, or one that was given up comes back with no height and then grows.
    @Test
    fun aPictureThatWasGivenUpKeepsItsPlaceWhileItLoadsAgain() {
        var again: CompletableDeferred<Preview>? = null
        val load: PreviewLoader = { file -> again?.takeIf { file.name == "1.png" }?.await() ?: Preview.Picture(ImageBitmap(600, 400)) }
        val run = RunState("r1", "p", "c", done = DoneInfo(0, null, many.toList()))
        val tools = ResultTools(load = load, actions = FakeActions(), keep = 2L * 600 * 400 * 4)
        SceneUi { RunView(run, client, scope, tools = tools) }.use { ui ->
            fun place() = ui.node("1.png").boundsInRoot to ui.nodes(REVEAL).first().boundsInRoot
            val before = place()
            again = CompletableDeferred()
            ui.wheel(1000f)
            ui.wheel(-1000f)
            assertFalse("1.png" in ui.descriptions, "the picture was kept")
            assertEquals(before, place())
            again.complete(Preview.Picture(ImageBitmap(600, 400)))
            ui.frames()
            assertTrue("1.png" in ui.descriptions)
            assertEquals(before, place())
        }
    }

    // Edge case. Bug caught: a new run that makes a file of the same name shows the picture or the message of the run before.
    @Test
    fun anotherRunStartsAfresh() {
        var loads = 0
        var id by mutableStateOf("r1")
        val load: PreviewLoader = { Preview.Words("text ${++loads}", cut = false) }
        val tools = ResultTools(load = load, actions = FakeActions("It failed."))
        val done = DoneInfo(0, null, listOf(ResultFile("/o/a.md", 1)))
        SceneUi { RunView(RunState(id, "p", "c", done = done), client, scope, tools = tools) }.use { ui ->
            ui.click(REVEAL)
            assertTrue(ui.texts.containsAll(listOf("text 1", "It failed.")))
            id = "r2"
            ui.frames()
            assertTrue("text 2" in ui.texts && "It failed." !in ui.texts, "${ui.texts}")
        }
    }

    // NFR3, NFR4. Bug caught: a file is read on the thread that asks, or all pictures are decoded at once.
    @Test
    fun filesAreReadOffTheCallingThreadAndPicturesOneAtATime() {
        val threads = ConcurrentLinkedQueue<Thread>()
        val two = CountDownLatch(2)
        val tools =
            ResultTools(
                read = {
                    threads += Thread.currentThread()
                    two.countDown()
                    // a second one that is let in ends the wait of the first
                    Preview.Failed("${two.await(300, TimeUnit.MILLISECONDS)}")
                },
                actions = FakeActions(),
            )
        val shown = runBlocking { listOf("a.png", "b.png").map { async { tools.load(ResultFile(it, 1)) } }.awaitAll() }
        assertFalse(Thread.currentThread() in threads)
        assertEquals(Preview.Failed("false"), shown.first())
    }

    // NFR6. Bug caught: the buttons of a result can only be used with the pointer.
    @Test
    fun theKeyboardReachesTheButtonsOfAResult() {
        val actions = FakeActions()
        view(ResultFile("/o/a.wav", 1), actions = actions) {
            for (button in listOf("Open", REVEAL)) {
                press(Key.Tab)
                assertTrue(isFocused(button), button)
                press(Key.Enter)
            }
            assertEquals(listOf("open /o/a.wav", "reveal /o/a.wav"), actions.asked)
        }
    }

    // AC6. Bug caught: the text of a result cannot be selected and copied.
    @Test
    fun theTextOfAResultCanBeSelected() {
        val clipboard = FakeClipboard()
        val run = RunState("r1", "p", "c", done = DoneInfo(0, null, listOf(ResultFile("/o/a.md", 1))))
        val tools = ResultTools(load = { Preview.Words("some text", cut = false) }, actions = FakeActions())
        SceneUi { CompositionLocalProvider(LocalClipboard provides clipboard) { RunView(run, client, scope, tools = tools) } }.use { ui ->
            val text = ui.node("some text").boundsInRoot
            ui.drag(text.centerLeft + Offset(1f, 0f), text.centerRight - Offset(1f, 0f))
            ui.press(Key.Copy)
            assertEquals("some text", clipboard.text)
        }
    }

    // R7. Bug caught: nothing says that what is shown is not the whole line.
    @Test
    fun aTextWithShortenedLinesSaysSo() {
        view(ResultFile("/o/a.json", 1), load = { Preview.Words("x…", cut = false, shortened = true) }) {
            assertTrue("Very long lines are shortened." in texts, "$texts")
            assertFalse("Only the first 256 KiB is shown." in texts)
        }
    }
}
