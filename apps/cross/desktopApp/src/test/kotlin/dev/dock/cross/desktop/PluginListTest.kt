package dev.dock.cross.desktop

import androidx.compose.ui.input.key.Key
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import dev.dock.cross.MAC_PLUGIN
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

private const val IMAGE_ROW = "Create image, dev.dock.image, version 0.2.4, installed"
private const val DM_ROW = "dm, dev.dock.dm, version 0.8.0, installed"
private const val CONVERT_ROW = "convert, dev.dock.convert, version 1.0.0, installed"

private fun plugin(
    name: String,
    version: String?,
    command: String,
): String {
    val versioned = version?.let { ""","version":"$it"""" }.orEmpty()
    return """{"id":"dev.dock.$name"$versioned,"commands":[$command]}"""
}

private fun command(
    name: String,
    more: String = "",
    inputs: String = "[]",
) = """{"name":"$name","summary":"does $name","inputs":$inputs$more}"""

private val IMAGE = plugin("image", "0.2.4", command("image", ""","ui":{"title":"Create image"}"""))
private val DM = plugin("dm", "0.8.0", command("dm"))
private val CONVERT = plugin("convert", "1.0.0", command("convert", ""","keywords":["mp3"]"""))

private fun FakeServer.list(vararg plugins: String) = push("""{"type":"plugins","id":"L","plugins":[${plugins.joinToString()}]}""")

private val FakeServer.listRequests: Int
    get() = sent.map { Json.parseToJsonElement(it).jsonObject }.count { it["type"]?.jsonPrimitive?.content == "list" }

/** The plugins screen after the server sent these [plugins]. */
private fun listScreen(
    vararg plugins: String,
    test: SceneUi.(FakeServer) -> Unit,
) = formScreen { server, _ ->
    server.list(*plugins)
    frames()
    test(server)
}

/** Forty rows, `item00` to `item39`, far more than fit. */
private fun many(version: String = "1.0.0") = (10..49).map { plugin("p$it", version, command("item" + "${it - 10}".padStart(2, '0'))) }

private fun item(
    n: String,
    plugin: Int,
    version: String = "1.0.0",
) = "item$n, dev.dock.p$plugin, version $version, installed"

/** The first row that is in sight as a whole. */
private val SceneUi.topRow: String get() = pluginRows.first { described(it).isWhole }

private fun SceneUi.scrollDown() = scroll(described(topRow).boundsInRoot.center, 10f)

private const val PROMPT = """{"name":"prompt","type":"string","required":false,"default":null}"""
private const val SIZE = """{"name":"size","type":"string","required":false,"default":null}"""
private const val CLIP = """{"name":"clip","type":"string","required":false,"default":null}"""

private const val CHANGED_NOTE = "The form of this command has changed, so it starts anew."

/** A command `make` titled "Make it": a text box, a file field and a text box in a closed group. */
private fun make(
    summary: String = "s",
    version: String = "1.0.0",
    inputs: String = "$PROMPT,$CLIP,$SIZE",
    submit: String = "Go",
) = plugin(
    "make",
    version,
    """{"name":"make","summary":"$summary","keywords":["$summary"],"inputs":[$inputs],"ui":{"title":"Make it",
        "submit":"$submit","fields":{"prompt":{"label":"Prompt"},"clip":{"label":"Clip","widget":"file"},
        "size":{"label":"Size","group":"Advanced"}}}}""",
)

class PluginListTest {
    // AC1, R2, NFR6. Bug caught: a row lacks the title, id or version, the order is the server's, or a screen reader
    // does not hear name, version and state.
    @Test
    fun aRowShowsNameIdAndVersionSortedByName() =
        listScreen(DM, IMAGE) {
            assertEquals(listOf(IMAGE_ROW, DM_ROW), pluginRows)
            assertTrue(texts.containsAll(listOf("Create image", "dev.dock.image", "0.2.4", "does image", "0.8.0")), "$texts")
        }

    // R2. Bug caught: a summary that holds the whole usage of a command leaves room for a few rows only.
    @Test
    fun aLongSummaryTakesNoMoreRoomThanTwoLines() =
        listScreen(
            plugin("a", "1.0.0", """{"name":"a","summary":"${"word ".repeat(100)}","inputs":[]}"""),
            plugin("b", "1.0.0", """{"name":"b","summary":"${"word ".repeat(12)}","inputs":[]}"""),
        ) {
            val (long, two) = pluginRows.map { described(it).boundsInRoot.height }
            assertEquals(two, long)
        }

    // AC5, R6. Bug caught: an old server's row reads "null", or its command no longer opens and runs.
    @Test
    fun withAnOldServerARowHasNoVersionAndRuns() =
        listScreen(plugin("dm", null, command("dm"))) { server ->
            assertEquals(listOf("dm, dev.dock.dm, installed"), pluginRows)
            assertTrue(texts.none { "null" in it || it == "" }, "$texts")
            click("dm")
            click("Run")
            assertEquals(1, server.runMessages.size)
        }

    // AC8, R9, R10, NFR6. Bug caught: plugins that are not installed are mixed with the others or miss their heading,
    // the search leaves one section out, or a row does not say its state or its update.
    @Test
    fun notInstalledPluginsAreASecondSectionThatTheSearchCoversToo() {
        val update = ""","update":{"version":"1.1.0","adds":[]}"""
        catalogScreen(listOf(installed("zip", more = update)), listOf(offered("bg"), offered("apt"))) {
            val zip = "zip, dev.dock.zip, version 1.0.0, update available"
            val apt = "apt, dev.dock.apt, version 0.1.0, not installed"
            val bg = "bg, dev.dock.bg, version 0.1.0, not installed"
            assertEquals(listOf(zip, apt, bg), pluginRows)
            assertTrue("1.0.0, update to 1.1.0" in texts, "$texts")
            val heading = node("Not installed").boundsInRoot.top
            assertTrue(described(zip).boundsInRoot.top < heading && heading < described(apt).boundsInRoot.top)
            type(search, "key-bg")
            assertEquals(listOf(bg), pluginRows)
            assertTrue("Not installed" in texts && texts.none { it.startsWith("Nothing matches") }, "$texts")
            type(search, "zip")
            assertEquals(listOf(zip), pluginRows)
            assertTrue("Not installed" !in texts, "$texts")
        }
    }

    // R3, R4. Bug caught: with two sections the list no longer stays at its top, or a search leaves matches above it.
    @Test
    fun theListKeepsItsTopWithBothSections() =
        catalogScreen(emptyList(), (10..49).map { offered("p$it") }) { server ->
            server.catalog(listOf(installed("dm")), (10..49).map { offered("p$it") })
            frames()
            assertEquals("dm, dev.dock.dm, version 1.0.0, installed", topRow)
            scrollDown()
            type(search, "p")
            assertEquals("p10, dev.dock.p10, version 0.1.0, not installed", topRow)
        }

    // AC2, R3. Bug caught: the box does not filter, no match shows an empty list without a word, or clearing it keeps
    // the filter.
    @Test
    fun theSearchNarrowsTheListUntilItIsCleared() =
        listScreen(CONVERT, DM) {
            type(search, "MP3")
            assertEquals(listOf(CONVERT_ROW), pluginRows)
            type(search, "mp3 zebra")
            assertEquals(emptyList(), pluginRows)
            assertTrue("Nothing matches \"mp3 zebra\"." in texts, "$texts")
            click("Clear")
            assertEquals("", search.typed)
            assertEquals(listOf(CONVERT_ROW, DM_ROW), pluginRows)
            assertTrue(texts.none { it.startsWith("Nothing matches") }, "$texts")
        }

    // AC3, R4. Bug caught: Refresh asks nothing, or the new list is not shown.
    @Test
    fun refreshAsksForTheListAgain() =
        listScreen(DM) { server ->
            val before = server.listRequests
            click("Refresh")
            assertEquals(before + 1, server.listRequests)
            assertTrue(server.sent.last().endsWith(""""catalog":true}"""), server.sent.last())
            server.list(DM, IMAGE)
            frames()
            assertEquals(listOf(IMAGE_ROW, DM_ROW), pluginRows)
        }

    // NFR6. Bug caught: the search, a button or a row can only be used with the pointer.
    @Test
    fun theKeyboardReachesTheSearchTheButtonsAndARow() =
        listScreen(DM, IMAGE) { server ->
            tabTo("the search field") { it.isSearch }
            type(search, "image")
            tabTo("Clear") { it.shows("Clear") }
            press(Key.Enter)
            assertEquals("", search.typed)
            val before = server.listRequests
            tabTo("Refresh") { it.shows("Refresh") }
            press(Key.Enter)
            assertEquals(before + 1, server.listRequests)
            tabTo("the image row") { it.spoken == IMAGE_ROW }
            press(Key.Enter)
            assertTrue("Run" in texts, "$texts")
        }

    // AC4, R5. Bug caught: a refresh that only rewords the command empties the form, forgets the file, closes the group or
    // loses the run.
    @Test
    fun aRefreshWithOtherWordsKeepsTheFormAndTheRun() =
        formScreen(pickFiles = true, chooseFiles = { _, _, _ -> listOf("/x/a.mp4") }) { server, _ ->
            server.list(make())
            frames()
            click(described("Make it, dev.dock.make, version 1.0.0, installed"))
            type(field("Prompt"), "a cat")
            click("Choose file…")
            click("Advanced")
            type(field("Size"), "big")
            click("Go")
            val id = server.runMessages.single().getValue("id")
            val run = id.jsonPrimitive.content
            server.push("""{"type":"ui","run":"$run","method":"output","params":{"text":"working"}}""")
            server.list(make(summary = "new words", version = "1.0.1"))
            frames()
            assertEquals(listOf("a cat", "big"), fields.map { it.typed })
            assertTrue(texts.containsAll(listOf("a.mp4", "working", "Cancel run", "new words", "1.0.1")), "$texts")
            assertTrue(CHANGED_NOTE !in texts, "$texts")
        }

    // AC4, R5. Bug caught: a form with other inputs or another section keeps values that no longer fit, or starts anew
    // without a word.
    @Test
    fun changedInputsOrSectionStartTheFormAnewAndSaySo() =
        listScreen(make(), DM) { server ->
            click("Make it")
            type(field("Prompt"), "a cat")
            server.list(make(inputs = "$PROMPT,$CLIP"), DM)
            frames()
            assertEquals(listOf("", ""), fields.map { it.typed })
            assertTrue(CHANGED_NOTE in texts, "$texts")
            click("dm")
            assertTrue(CHANGED_NOTE !in texts, "$texts")
            click("Make it")
            type(field("Prompt"), "a dog")
            server.list(make(inputs = "$PROMPT,$CLIP", submit = "Start"), DM)
            frames()
            assertEquals(listOf("", ""), fields.map { it.typed })
            assertTrue(CHANGED_NOTE in texts && "Start" in texts, "$texts")
        }

    // AC4, R5. Bug caught: the form of a removed command stays and can still be run, or closes without saying which.
    @Test
    fun aCommandThatIsGoneClosesItsFormAndNamesIt() =
        listScreen(make(), DM) { server ->
            click("Make it")
            server.list(DM)
            frames()
            assertTrue("Make it is no longer in the list." in texts, "$texts")
            assertTrue("Go" !in texts && fields.isEmpty(), "$texts")
            click("dm")
            assertTrue(texts.none { "no longer in the list" in it }, "$texts")
        }

    // R3. Bug caught: a search typed or cleared further down leaves its first matches above the view.
    @Test
    fun aNewSearchShowsTheListFromItsFirstRow() =
        listScreen(*many().toTypedArray()) {
            scrollDown()
            assertTrue(topRow != item("00", 10), topRow)
            type(search, "item")
            assertEquals(item("00", 10), topRow)
            scrollDown()
            click("Clear")
            assertEquals(item("00", 10), topRow)
        }

    // R4. Bug caught: every new list throws the reader back to the top.
    @Test
    fun aRefreshKeepsThePlaceInTheList() =
        listScreen(*many().toTypedArray()) { server ->
            type(search, "item")
            scrollDown()
            val before = topRow
            server.list(*many("2.0.0").toTypedArray())
            frames()
            assertEquals(before.replace("1.0.0", "2.0.0"), topRow)
        }

    // R4. Bug caught: at the very top, the list holds on to its first row and leaves a new one above the view.
    @Test
    fun atTheTopARefreshShowsARowAddedFirst() =
        listScreen(*many().toTypedArray()) { server ->
            server.list(*many().toTypedArray(), IMAGE)
            frames()
            assertEquals(IMAGE_ROW, topRow)
        }

    // R4. Bug caught: rows are known by position, so a new row above moves the focus and Enter opens another plugin.
    @Test
    fun aRowAddedAboveLeavesTheFocusOnItsPlugin() =
        listScreen(DM) { server ->
            tabTo("the dm row") { it.spoken == DM_ROW }
            server.list(DM, IMAGE)
            frames()
            assertEquals(DM_ROW, focused?.spoken)
            assertEquals(listOf(IMAGE_ROW, DM_ROW), pluginRows.filter { described(it).isWhole })
            press(Key.Enter)
            click("Run")
            val ran = server.runMessages.single().getValue("plugin")
            assertEquals("dev.dock.dm", ran.jsonPrimitive.content)
        }

    // Bug caught: two commands of one name in one plugin give the list the same key twice, which crashes it.
    @Test
    fun twoCommandsOfOneNameEachHaveARow() =
        listScreen(
            plugin(
                "a",
                "1.0.0",
                command("x", ""","ui":{"title":"One"}""") + "," + command("x", ""","ui":{"title":"Two"}"""),
            ),
        ) {
            assertEquals(listOf("One, dev.dock.a, version 1.0.0, installed", "Two, dev.dock.a, version 1.0.0, installed"), pluginRows)
        }

    // Bug caught: Clear disables itself and takes the keyboard's place with it.
    @Test
    fun clearingTheSearchGivesTheKeyboardBackToIt() =
        listScreen(DM) {
            type(search, "dm")
            tabTo("Clear") { it.shows("Clear") }
            press(Key.Enter)
            assertEquals(true, focused?.isSearch)
        }

    // NFR6. Bug caught: a screen reader hears a row as plain text and not as something to press.
    @Test
    fun aRowIsAnnouncedAsAButton() =
        listScreen(DM) {
            assertEquals(Role.Button, described(DM_ROW).config.getOrNull(SemanticsProperties.Role))
        }

    // R5. Bug caught: the note that the form started anew stays although a later list brought no change.
    @Test
    fun theChangedNoteGoesWithTheNextListThatKeepsTheCommand() =
        listScreen(make()) { server ->
            click("Make it")
            server.list(make(inputs = "$PROMPT,$CLIP"))
            frames()
            assertTrue(CHANGED_NOTE in texts, "$texts")
            server.list(make(inputs = "$PROMPT,$CLIP"))
            frames()
            assertTrue(CHANGED_NOTE !in texts, "$texts")
        }

    // R5. Bug caught: the list has the command again and the screen still says that it is not in it.
    @Test
    fun theGoneNoteGoesWhenTheCommandIsBack() =
        listScreen(make(), DM) { server ->
            click("Make it")
            server.list(DM)
            frames()
            server.list(DM, IMAGE)
            frames()
            assertTrue("Make it is no longer in the list." in texts, "$texts")
            server.list(DM, make())
            frames()
            assertTrue(texts.none { "no longer in the list" in it }, "$texts")
            assertTrue("Pick a command." in texts, "$texts")
        }

    // R5. Bug caught: the mac screen, which is not a form, says that its form started anew.
    @Test
    fun theMacScreenNeverSaysThatItsFormChanged() {
        fun mac(inputs: String) =
            """{"id":"$MAC_PLUGIN","version":"1.0.0","commands":[${command("mac", ""","ui":{"title":"Clean up"}""", inputs)}]}"""
        listScreen(mac("[]")) { server ->
            click("Clean up")
            server.list(mac("[$PROMPT]"))
            frames()
            assertTrue(CHANGED_NOTE !in texts, "$texts")
        }
    }
}
