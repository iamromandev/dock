package dev.dock.cross.desktop

import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.semantics.SemanticsNode
import dev.dock.cross.Answer
import dev.dock.cross.ChangeKind
import dev.dock.cross.MAC_PLUGIN
import dev.dock.cross.ProgramInfo
import dev.dock.cross.Question
import dev.dock.cross.Wanted
import dev.dock.cross.wantedInstall
import dev.dock.cross.wantedRemoval
import dev.dock.cross.wantedUpdate
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private const val SCROLL_DOWN = "Scroll down to read it all"
private const val SERVE = """"program":{"command":"serve 'a b'","port":2000}"""

/** Not installed; asks for two things, needs a plugin and has its own program. */
private val BG = offered("bg", ",$SERVE", """["perm:network","env:BG_URL"]""", """["dev.dock.llm"]""")
private val PLAIN = offered("bg", grants = """["perm:network"]""")

private fun updated(
    adds: String = "[]",
    more: String = "",
) = installed("img", more = ""","update":{"version":"1.1.0","adds":$adds$more}""")

/** What asks for a change, without its id. */
private val FakeServer.changes: List<String>
    get() = asked.map { JsonObject(it - "id").toString() }

/** The requests for a change in the order they were sent. */
private val FakeServer.asked: List<JsonObject>
    get() = sent.map { Json.parseToJsonElement(it).jsonObject }.filter { it["type"]?.jsonPrimitive?.content in KINDS }

private val KINDS = setOf("install", "approve", "remove")

private fun install(
    plugin: String,
    version: String,
    grants: String,
    more: String = "",
) = """{"type":"install","plugin":"dev.dock.$plugin","version":"$version","grants":$grants$more}"""

private const val INSTALL_TITLE = "Install dev.dock.bg 0.1.0?"
private const val PROGRAM_TITLE = "Allow dev.dock.bg 0.1.0 to start a program on this Mac?"

private fun changeScreen(
    plugins: List<String>,
    available: List<String> = emptyList(),
    width: Int = 900,
    height: Int = 700,
    test: SceneUi.(FakeServer) -> Unit,
) = catalogScreen(plugins, available, width = width, height = height, allowInstall = true, test = test)

class ChangeQuestionTest {
    // AC15, AC16, AC18, R17, R18, R21. Bug caught: a grant, the needed plugin or the program is not shown before the yes,
    // something is sent before the last answer, or an answer sends another request than the one shown.
    @Test
    fun anInstallAsksForTheGrantsThenForTheProgramAndSendsWhatWasShown() {
        for ((answer, program) in listOf("Allow and install" to ",$SERVE", "Install without it" to "")) {
            changeScreen(emptyList(), listOf(BG)) { server ->
                open("bg")
                click("Install")
                val asked = listOf(INSTALL_TITLE, "internet access", "reading the variable BG_URL", "dev.dock.llm")
                assertTrue(texts.containsAll(asked), "$texts")
                click("Install")
                assertTrue(texts.containsAll(listOf(PROGRAM_TITLE, "serve 'a b'", "Port 2000")), "$texts")
                assertTrue(INSTALL_TITLE !in texts, "$texts")
                assertEquals(emptyList(), server.changes)
                click(answer)
                assertEquals(listOf(install("bg", "0.1.0", """["perm:network","env:BG_URL"]""", program)), server.changes)
            }
        }
    }

    // AC15, AC28, NFR6. Bug caught: Enter on a fresh question installs, Escape or Cancel sends or keeps the question, or the
    // form loses what was typed before the question.
    @Test
    fun cancelHasTheFocusAndCancelAndEscapeSendNothing() {
        val typed =
            installed("img", more = ""","update":{"version":"1.1.0","adds":["perm:llm"],$SERVE}""")
                .replace(""""inputs":[]""", """"inputs":[{"name":"text","type":"string","required":false,"default":null}]""")
        changeScreen(listOf(typed)) { server ->
            open("img")
            type(field("text"), "a cat")
            for (key in listOf(Key.Enter, Key.Escape)) {
                for (questions in 1..2) {
                    click("Update")
                    if (questions == 2) click("Update")
                    assertTrue(isFocused("Cancel"), "$questions")
                    press(key)
                    assertTrue("Cancel" !in texts && "Run" in texts, "$texts")
                    // the keyboard goes on where it was
                    assertTrue(isFocused("Update"))
                }
            }
            assertEquals("a cat", field("text").typed)
            assertEquals(emptyList(), server.changes)
        }
    }

    // AC15, R17. Bug caught: an update asks again for what the plugin already has, asks without news, or sends without a
    // question when there is news.
    @Test
    fun anUpdateAsksOnlyForWhatIsNew() {
        changeScreen(listOf(updated("""["perm:llm"]"""))) { server ->
            open("img")
            click("Update")
            assertTrue(texts.containsAll(listOf("Update dev.dock.img to 1.1.0?", "It adds:", "using the local model")), "$texts")
            assertEquals(emptyList(), server.changes)
            click("Update")
            assertEquals(listOf(install("img", "1.1.0", """["perm:llm"]""")), server.changes)
        }
        changeScreen(listOf(updated())) { server ->
            open("img")
            click("Update")
            assertEquals(listOf(install("img", "1.1.0", "[]")), server.changes)
        }
        changeScreen(listOf(updated(more = ",$SERVE"))) {
            open("img")
            click("Update")
            assertTrue(texts.containsAll(listOf("Allow and update", "Update without it", "Cancel", "Port 2000")), "$texts")
        }
        // the only question there is names the needed plugins too
        changeScreen(listOf(updated(more = """,$SERVE,"needs":["dev.dock.llm"]"""))) {
            open("img")
            click("Update")
            assertTrue("dev.dock.llm" in texts, "$texts")
        }
    }

    // Edge case "several presses", R18. Bug caught: the second click of a double click answers the question that has just
    // appeared, or sends the change a second time.
    @Test
    fun aDoubleClickAnswersOnlyOneQuestionAndSendsOneRequest() {
        val both = updated("""["perm:llm"]""", ",$SERVE")
        val verbs = listOf("Install" to "install", "Update" to "update")
        val answers = verbs.flatMap { (title, verb) -> listOf(title, "$title without it", "Allow and $verb") } + "Cancel"
        for ((row, plugins, available) in listOf(Triple("bg", emptyList<String>(), listOf(BG)), Triple("img", listOf(both), emptyList()))) {
            for (width in listOf(800, 1100)) {
                changeScreen(plugins, available, width = width, height = 600) { server ->
                    open(row)
                    repeat(2) {
                        val pressed = node(if (row == "bg") "Install" else "Update").boundsInRoot
                        click(pressed.center)
                        for (answer in texts.filter { it in answers }) {
                            assertFalse(node(answer).boundsInRoot.overlaps(pressed), "$answer is where $row was pressed")
                        }
                    }
                    val yes = node(if (row == "bg") "Allow and install" else "Allow and update").boundsInRoot.center
                    click(yes)
                    click(yes)
                    assertEquals(1, server.changes.size)
                    assertEquals(0, server.runMessages.size)
                }
            }
        }
    }

    // AC28, NFR6. Bug caught: a step of an install can only be done with the pointer, or a screen reader hears buttons that do
    // not say which plugin they are for.
    @Test
    fun theKeyboardAloneInstalls() =
        changeScreen(listOf(installed("dm")), listOf(BG, offered("cut"))) { server ->
            tabTo("the search field") { it.isSearch }
            type(search, "key-bg")
            tabTo("the bg row") { it.spoken == "bg, dev.dock.bg, version 0.1.0, not installed" }
            press(Key.Enter)
            tabTo("Install") { it.spoken == "Install dev.dock.bg 0.1.0" }
            press(Key.Enter)
            assertEquals("Cancel installing dev.dock.bg", focused?.spoken)
            press(Key.Enter)
            assertEquals("Install dev.dock.bg 0.1.0", focused?.spoken)
            press(Key.Enter)
            tabTo("the yes") { it.spoken == "Install dev.dock.bg 0.1.0" }
            press(Key.Enter)
            assertEquals("Cancel installing dev.dock.bg", focused?.spoken)
            tabTo("without the program") { it.spoken == "Install dev.dock.bg without its program" }
            tabTo("the yes") { it.spoken == "Allow the program and install dev.dock.bg" }
            assertEquals(emptyList(), server.changes)
            press(Key.Enter)
            assertEquals(1, server.changes.size)
        }

    // R16, "a yes answers what is on screen". Bug caught: a list that arrives puts other grants under the cursor, or a list
    // that says nothing new about the plugin closes the question.
    @Test
    fun aListThatChangesThePluginClosesItsQuestionAndSaysSo() =
        changeScreen(emptyList(), listOf(PLAIN)) { server ->
            open("bg")
            click("Install")
            server.catalog(listOf(installed("dm")), listOf(PLAIN, offered("cut")))
            frames()
            assertTrue(INSTALL_TITLE in texts, "$texts")
            server.catalog(emptyList(), listOf(offered("bg", grants = """["perm:network","perm:llm"]""")))
            frames()
            assertTrue(INSTALL_TITLE !in texts, "$texts")
            assertTrue("dev.dock.bg has changed while you were asked, so nothing was sent. See what it asks for now." in texts, "$texts")
            click("Install")
            assertTrue("using the local model" in texts && texts.none { "has changed" in it }, "$texts")
            server.catalog(emptyList(), emptyList())
            frames()
            assertTrue("dev.dock.bg is no longer offered." in texts && INSTALL_TITLE !in texts, "$texts")
            assertEquals(emptyList(), server.changes)
        }

    // Bug caught: another row opens its form behind the question, which then asks about a plugin that is not on screen.
    @Test
    fun openingAnotherPluginDropsTheQuestion() =
        changeScreen(listOf(installed("dm")), listOf(PLAIN)) { server ->
            open("bg")
            click("Install")
            open("dm")
            assertTrue("Run" in texts && INSTALL_TITLE !in texts, "$texts")
            assertEquals(emptyList(), server.changes)
        }

    // Point 7, 10. Bug caught: many or long grants push the answers or the run out of the window, or the keyboard cannot read
    // the last ones.
    @Test
    fun aLongQuestionScrollsAndLeavesItsAnswersAndTheRunInSight() {
        val grants = (1..40).joinToString(prefix = "[", postfix = "]") { "\"perm:p$it ${"long ".repeat(20)}\"" }
        val command = "serve ${"--with-an-option ".repeat(60)}--last"
        val bg = offered("bg", ""","program":{"command":"$command","port":2000}""", grants)
        changeScreen(listOf(installed("dm")), listOf(bg), width = 800, height = 600) { server ->
            open("dm")
            click("Run")
            val run = server.runMessages.single().getValue("id")
            server.push("""{"type":"ui","run":$run,"method":"output","params":{"text":"it works"}}""")
            open("bg")
            assertTrue(described("Install dev.dock.bg 0.1.0").isWhole)
            click("Install")

            fun inSight(vararg spoken: String) {
                for (it in spoken) assertTrue(described(it).isWhole, "$it: ${described(it).boundsInRoot}")
                assertTrue(described(spoken.last()).boundsInRoot.bottom <= 300f, "${described(spoken.last()).boundsInRoot}")
                assertTrue(node("it works").isWhole)
            }
            inSight("Install dev.dock.bg 0.1.0", "Cancel installing dev.dock.bg")
            val last = "perm:p40 ${"long ".repeat(20)}"
            assertFalse(node(last).isWhole)
            repeat(40) { press(Key.PageDown) }
            assertTrue(node(last).isWhole)
            click(described("Install dev.dock.bg 0.1.0"))
            assertTrue(node(PROGRAM_TITLE).isWhole)
            inSight("Allow the program and install dev.dock.bg", "Cancel installing dev.dock.bg")
        }
    }

    // AC23, R26. Bug caught: while a change is under way nothing says so, another change can be started, or the rest of the
    // app stops.
    @Test
    fun whileAChangeIsUnderWayTheRestWorksAndNoOtherChangeStarts() =
        changeScreen(listOf(updated(), installed("dm")), listOf(PLAIN)) { server ->
            open("bg")
            click("Install")
            click(described("Install dev.dock.bg 0.1.0"))
            assertTrue("Installing dev.dock.bg…" in texts && isOff("Install"), "$texts")
            open("img")
            assertTrue(isOff("Update"))
            click("Update")
            open("dm")
            click("Run")
            assertEquals(1, server.runMessages.size)
            type(search, "img")
            assertEquals(1, pluginRows.size)
            assertEquals(1, server.changes.size)
        }

    /** The server's answer to the last change. */
    private fun SceneUi.end(
        server: FakeServer,
        type: String,
        rest: String,
    ) {
        val id = server.asked.last().getValue("id")
        server.push("""{"type":"$type","id":$id,$rest}""")
        frames()
    }

    /** The answer to the list that was asked for last. */
    private fun SceneUi.relist(
        server: FakeServer,
        plugins: List<String>,
        available: List<String> = emptyList(),
        installed: List<String>? = null,
    ) {
        val list = server.messages("list").last()
        assertEquals("true", list["catalog"]?.jsonPrimitive?.content)
        server.catalog(plugins, available, installed, list.getValue("id").jsonPrimitive.content)
        frames()
    }

    private fun changed(version: String) = """"plugin":"dev.dock.x","version":"$version""""

    private fun refused(
        code: String,
        message: String = "m",
    ) = """"code":"$code","message":"$message""""

    private fun SceneUi.installPlain() {
        open("bg")
        click("Install")
        click(described("Install dev.dock.bg 0.1.0"))
    }

    // AC18, R20. Bug caught: the list is not asked for again, a second change starts before it is there, the form of another
    // command than the one that was opened comes up, or the user is taken away from what they went on to.
    @Test
    fun afterAnInstallItsFormOpensUnlessTheUserWentOn() {
        val two = """[{"name":"first","summary":"s","inputs":[]},{"name":"bg","summary":"s","inputs":[],"ui":{"submit":"Cut out"}}]"""
        val now = """{"id":"dev.dock.bg","version":"0.1.0","commands":$two}"""
        for (moves in listOf(false, true)) {
            changeScreen(listOf(installed("dm")), listOf(PLAIN)) { server ->
                installPlain()
                if (moves) open("dm")
                val lists = server.messages("list").size
                end(server, "changed", changed("0.1.0"))
                assertEquals(lists + 1, server.messages("list").size)
                assertTrue("Installing dev.dock.bg…" in texts, "$texts")
                relist(server, listOf(installed("dm"), now))
                assertTrue((if (moves) "Run" else "Cut out") in texts && "Installing dev.dock.bg…" !in texts, "$texts")
                assertTrue("bg, dev.dock.bg, version 0.1.0, installed" in pluginRows, "$pluginRows")
            }
        }
    }

    // AC18, R20, point 6. Bug caught: a plugin that is installed and has no command, or does not load, crashes the screen or is
    // said to be gone.
    @Test
    fun anInstalledPluginWithoutAFormIsSaidToBeSo() {
        val empty = """{"id":"dev.dock.bg","version":"0.1.0","commands":[]}"""
        for ((plugins, words) in listOf(
            listOf(empty) to "It has no command, so it has no form.",
            emptyList<String>() to "bg is installed, but it does not load.",
        )) {
            changeScreen(emptyList(), listOf(PLAIN)) { server ->
                installPlain()
                end(server, "changed", changed("0.1.0"))
                relist(server, plugins, installed = listOf("dev.dock.bg"))
                assertTrue(words in texts, "$texts")
            }
        }
    }

    // R5, R20. Bug caught: an update empties a form that has not changed.
    @Test
    fun anUpdateKeepsWhatWasTypedInAFormThatStaysTheSame() {
        val input = """"inputs":[{"name":"text","type":"string","required":false,"default":null}]"""

        fun img(more: String) = installed("img", if (more == "") "1.1.0" else "1.0.0", more).replace(""""inputs":[]""", input)
        changeScreen(listOf(img(""","update":{"version":"1.1.0","adds":[]}"""))) { server ->
            open("img")
            type(field("text"), "a cat")
            click("Update")
            end(server, "changed", changed("1.1.0"))
            relist(server, listOf(img("")))
            assertTrue("dev.dock.img, version 1.1.0" in texts && "Update" !in texts, "$texts")
            assertEquals("a cat", field("text").typed)
        }
    }

    // AC14, R16. Bug caught: a stale answer ends in silence, sends again without a question (for ever, for an update without
    // news), asks with the old grants, or puts the new yes where the last one was clicked.
    @Test
    fun aStaleAnswerListsAndAsksAgainWithWhatItAsksForNow() {
        val note = "The plugin has changed. This is what it asks for now."
        changeScreen(emptyList(), listOf(PLAIN)) { server ->
            open("bg")
            click("Install")
            val yes = described("Install dev.dock.bg 0.1.0").boundsInRoot
            click(yes.center)
            end(server, "error", refused("stale"))
            relist(server, emptyList(), listOf(offered("bg", grants = """["perm:llm"]""")))
            assertTrue(texts.containsAll(listOf(note, INSTALL_TITLE, "using the local model")) && "m" !in texts, "$texts")
            assertFalse(described("Install dev.dock.bg 0.1.0").boundsInRoot.overlaps(yes))
            assertEquals(1, server.changes.size)
            click(described("Install dev.dock.bg 0.1.0"))
            assertEquals(install("bg", "0.1.0", """["perm:llm"]"""), server.changes.last())
            end(server, "error", refused("stale"))
            relist(server, emptyList())
            assertTrue("dev.dock.bg is no longer offered." in texts && INSTALL_TITLE !in texts, "$texts")
        }
        changeScreen(listOf(updated())) { server ->
            open("img")
            click("Update")
            end(server, "error", refused("stale"))
            relist(server, listOf(updated()))
            assertTrue(texts.containsAll(listOf(note, "Update dev.dock.img to 1.1.0?", "It asks for nothing new.")), "$texts")
            assertEquals(1, server.changes.size)
        }
        // no question over what the user went on to
        changeScreen(listOf(installed("dm")), listOf(PLAIN)) { server ->
            installPlain()
            open("dm")
            end(server, "error", refused("stale"))
            relist(server, listOf(installed("dm")), listOf(PLAIN))
            assertTrue("Run" in texts && INSTALL_TITLE !in texts, "$texts")
            assertTrue("dev.dock.bg has changed, so it was not installed. Open it to see what it asks for now." in texts, "$texts")
        }
    }

    // AC19, R22, R24. Bug caught: a refusal is not shown or shown twice, cannot be dismissed, leaves the buttons off, or its long
    // reason pushes them out.
    @Test
    fun aRefusalShowsItsReasonUntilItIsDismissed() {
        for (code in listOf("in_use", "busy", "change_failed", "not_allowed", "internal", "unknown_plugin")) {
            changeScreen(emptyList(), listOf(PLAIN), width = 800, height = 600) { server ->
                installPlain()
                val reason = "because ".repeat(200).trim()
                end(server, "error", refused(code, reason))
                val said = "Installing dev.dock.bg failed: $reason"
                assertEquals(1, texts.count { "because" in it }, code)
                assertTrue(described("Install dev.dock.bg 0.1.0").isWhole && !isOff("Install"))
                assertTrue(described("Dismiss: $said").isWhole)
                click("Dismiss")
                assertTrue(texts.none { "because" in it }, "$texts")
            }
        }
    }

    // Edge case "the connection drops during a change". Bug caught: after connecting again nothing says that the result is not
    // known, or that cannot be dismissed.
    @Test
    fun aChangeWhoseEndIsNotKnownIsSaidAfterConnectingAgain() =
        formScreen(allowInstall = true) { _, client ->
            runBlocking {
                client.install("dev.dock.bg", "0.1.0", emptyList(), null)
                client.connect("127.0.0.1", 1, "t")
            }
            frames()
            assertTrue(texts.any { it.startsWith("The connection was lost while dev.dock.bg was being changed.") }, "$texts")
            click("Dismiss")
            assertTrue(texts.none { "connection was lost" in it }, "$texts")
        }

    /** A plugin in the state it is in before a change and after it, and every way to click through its questions. */
    private class Way(
        val row: String,
        val plugins: List<String>,
        val available: List<String>,
        /** Null when it is gone. */
        val after: String?,
        val paths: List<List<String>>,
        val sends: List<String>,
    )

    private fun way(
        verb: String,
        count: Int,
        program: Boolean,
    ): Way {
        val grants = (1..count).joinToString(prefix = "[", postfix = "]") { "\"perm:p$it\"" }
        val more = if (program) ",$SERVE" else ""
        val first = if (verb == "Install" || count > 0) listOf(verb) else emptyList()
        val all = listOf(verb) + first
        val answers = listOf("Allow and ${verb.lowercase()}", "$verb without it", "Cancel").filter { program }
        val paths = listOf(listOf(verb), all) + first.map { listOf(verb, "Cancel") } + answers.map { all + it }
        val sends = all + answers.drop(1).take(1)
        return if (verb == "Install") {
            Way("bg", emptyList(), listOf(offered("bg", more, grants)), installed("bg"), paths.distinct(), sends)
        } else {
            Way("img", listOf(updated(grants, more)), emptyList(), installed("img", "1.1.0"), paths.distinct(), sends)
        }
    }

    /** The button, which the keyboard scrolls into sight if it must. */
    private fun SceneUi.reached(button: String): SemanticsNode {
        if (!node(button).isWhole) tabTo(button) { it.shows(button) }
        return node(button)
    }

    /** Clicks it, but for a group that is open already. */
    private fun SceneUi.step(button: String) {
        if ("$button, expanded" !in descriptions) click(reached(button))
    }

    // Bug caught: a run moves up when a question opens, closes, gives way to a form or takes a message with it, and the second
    // click of a double click cancels it.
    @Test
    fun aDoubleClickNeverReachesTheRunBelow() {
        val dm = installed("dm")
        val own = installed("own", more = ",$SERVE")
        val allow = listOf(listOf("Allow…"), listOf("Allow…", "Cancel"), listOf("Allow…", "Allow"))
        val asks = listOf("Manage", "Remove")
        val remove = listOf(asks, asks + "Cancel", asks + "Remove")
        val ways =
            listOf(0, 5).flatMap { count ->
                listOf("Install", "Update").flatMap { listOf(way(it, count, false), way(it, count, true)) }
            } +
                Way("own", listOf(own), emptyList(), installed("own"), allow, allow.last()) +
                Way("img", listOf(installed("img")), listOf(offered("cut")), null, remove, remove.last())
        for (height in listOf(520, 640)) {
            for (way in ways) {
                changeScreen(way.plugins + dm, way.available, width = 800, height = height) { server ->
                    open("dm")
                    click("Run")
                    var ended = 0
                    for (path in way.paths) {
                        for (refusedBefore in listOf(false, true)) {
                            open(way.row)
                            if (refusedBefore) {
                                way.sends.forEach { step(it) }
                                end(server, "error", refused("busy", "because ".repeat(100)))
                                ended++
                            }
                            path.dropLast(1).forEach { step(it) }
                            val at = reached(path.last()).boundsInRoot.center
                            val run = node("Cancel run").boundsInRoot
                            click(at)
                            // a server that is done before the second click
                            if (server.changes.size > ended) {
                                end(server, "changed", changed("1.1.0"))
                                ended++
                                relist(server, listOfNotNull(way.after, dm))
                            }
                            click(at)
                            assertEquals(0, server.messages("cancel").size, "$path of ${way.row} at $height, $refusedBefore: $texts")
                            assertEquals(run, node("Cancel run").boundsInRoot, "$path of ${way.row} at $height, $refusedBefore")
                            assertTrue(node("Cancel run").isWhole)
                            open("dm")
                            if (server.changes.size > ended) {
                                end(server, "error", refused("busy"))
                                ended++
                            }
                            if ("Dismiss" in texts) click("Dismiss")
                            server.catalog(way.plugins + dm, way.available)
                            frames()
                        }
                    }
                }
            }
        }
    }

    // Bug caught: on the mac screen, whose run is where its own content puts it, the second click cancels a run; or its buttons
    // stay dead.
    @Test
    fun onTheMacScreenARunTakesNoClickRightAfterOneOnAQuestion() {
        val mac = """{"id":"$MAC_PLUGIN","version":"1.0.0",$SERVE,"commands":[{"name":"mac","summary":"s","inputs":[]}]}"""
        changeScreen(listOf(mac, installed("dm"))) { server ->
            open("dm")
            click("Run")
            open("mac")
            for (button in listOf("Allow…", "Cancel", "Manage", "Remove", "Cancel")) {
                click(reached(button))
                if (button == "Manage") continue
                click("Cancel run")
                assertEquals(0, server.messages("cancel").size, button)
            }
            clickUntil("Cancel run") { server.messages("cancel").size == 1 }
        }
        changeScreen(listOf(mac)) { server ->
            open("mac")
            click("Scan")
            click("Allow…")
            click("Cancel")
            click("Cancel")
            assertEquals(0, server.messages("cancel").size)
            clickUntil("Cancel") { server.messages("cancel").size == 1 }
        }
    }

    private fun SceneUi.clickUntil(
        text: String,
        done: () -> Boolean,
    ) {
        val end = System.nanoTime() + 5_000_000_000
        while (!done()) {
            check(System.nanoTime() < end) { "$text did nothing" }
            Thread.sleep(20)
            click(text)
        }
    }

    // R16. Bug caught: only the grants are compared, so that a yes goes to another version or program than the one shown, or the
    // question stays open over a needed plugin that has gone.
    @Test
    fun anythingElseThatChangesClosesTheQuestionToo() {
        fun bg(
            version: String = "0.1.0",
            command: String = "serve",
            port: Int = 2000,
        ) = offered("bg", program(command, port), """["perm:llm"]""").replace("0.1.0", version)

        fun img(
            version: String = "1.1.0",
            command: String = "serve",
            port: Int = 2000,
        ) = installed("img", more = ""","update":{"version":"$version","adds":["perm:llm"]${program(command, port)}}""")

        fun own(
            version: String = "1.0.0",
            command: String = "serve",
            port: Int = 2000,
        ) = installed("own", version, program(command, port))
        val installs = Triple("bg", "Install", listOf(bg(), bg(version = "0.1.1"), bg(command = "rm"), bg(port = 2001)))
        val updates = Triple("img", "Update", listOf(img(), img(version = "1.1.1"), img(command = "rm"), img(port = 2001)))
        val approvals = Triple("own", "Allow…", listOf(own(), own(version = "1.0.1"), own(command = "rm"), own(port = 2001)))
        for ((row, button, lists) in listOf(installs, updates, approvals)) {
            fun FakeServer.now(plugin: String) {
                val (offered, installed) = listOf(plugin).partition { row == "bg" }
                catalog(installed, offered)
            }
            for (new in lists.drop(1)) {
                changeScreen(emptyList()) { server ->
                    server.now(lists.first())
                    frames()
                    open(row)
                    click(button)
                    server.now(lists.first())
                    frames()
                    assertTrue(isFocused("Cancel"))
                    server.now(new)
                    frames()
                    assertTrue("Cancel" !in texts && texts.any { "has changed while you were asked" in it }, "$new: $texts")
                    assertEquals(emptyList(), server.changes)
                }
            }
        }
    }

    private fun program(
        command: String,
        port: Int,
    ) = ""","program":{"command":"$command","port":$port}"""

    // R16. Bug caught: a yes that comes before the question could close takes its version, grants or program from the new list.
    @Test
    fun aYesSendsWhatWasShownNotWhatTheListHoldsNow() =
        formScreen(allowInstall = true) { server, client ->
            val flow = ChangeFlow(client, CoroutineScope(Dispatchers.Unconfined)) { "dev.dock.bg" }
            server.catalog(emptyList(), listOf(BG))
            val state = client.state.value
            flow.start(state.available.single().wantedInstall(state.installed)!!)
            server.catalog(emptyList(), listOf(offered("bg", program("rm", 1), """["perm:llm"]""").replace("0.1.0", "0.2.0")))
            repeat(2) { flow.answer(flow.asked!!, Answer.Yes) }
            assertEquals(listOf(install("bg", "0.1.0", """["perm:network","env:BG_URL"]""", ",$SERVE")), server.changes)
        }

    // R18, NFR2. Bug caught: the end of a long command is cut off, skipped by Page Down or out of sight without a word, the port
    // is behind it, or the answers move when that word goes.
    @Test
    fun aLongCommandIsShownWholeAndSaysThatItGoesOn() {
        val command = "serve ${"--with-an-option ".repeat(200)}--last"
        val wanted = Wanted(ChangeKind.Approve, "p", "1", emptyList(), ProgramInfo(command, 2000), emptyList())
        // only with the sizes of the theme is the layout that is asked for the one that is drawn
        SceneUi(480, 600) { MaterialTheme { ChangeQuestion(Asked(wanted, Question.Program, atStart = false), {}) } }.use {
            with(it) { assertFalse(node(command).layout.hasVisualOverflow, "${node(command).layout.size}") }
        }
        changeScreen(listOf(installed("own", more = program(command, 2000))), width = 800, height = 600) {
            open("own")
            click(reached("Allow…"))
            assertTrue(node("Port 2000").boundsInRoot.bottom <= node(command).boundsInRoot.top)
            assertTrue(node("Port 2000").isWhole && node(SCROLL_DOWN).isWhole)
            val answers = listOf("Cancel", "Allow").map { node(it).boundsInRoot }
            assertTrue(node(SCROLL_DOWN).boundsInRoot.bottom <= answers[0].top)
            var read = 0f
            while (true) {
                val text = node(command)
                val top = text.boundsInRoot.top - text.positionInRoot.y
                assertTrue(top <= read, "$read to $top was skipped")
                val before = read
                read = text.boundsInRoot.bottom - text.positionInRoot.y
                if (read == before) break
                assertFalse(isOff("Allow"))
                press(Key.PageDown)
            }
            assertEquals(node(command).size.height.toFloat(), read, 0.5f)
            assertTrue(SCROLL_DOWN !in texts, "$texts")
            assertEquals(answers, listOf("Cancel", "Allow").map { node(it).boundsInRoot })
        }
        changeScreen(listOf(installed("own", more = ",$SERVE"))) {
            open("own")
            click("Allow…")
            assertTrue(SCROLL_DOWN !in texts, "$texts")
        }
    }

    // R21. Bug caught: a needed plugin that is removed while the question is open is not named, or one that was installed
    // meanwhile closes the question.
    @Test
    fun aNeededPluginThatGoesClosesTheQuestionAndIsNamed() {
        val bg = offered("bg", needs = """["dev.dock.llm","dev.dock.dm"]""")
        changeScreen(listOf(installed("dm")), listOf(bg)) { server ->
            open("bg")
            click("Install")
            server.catalog(listOf(installed("dm"), installed("llm")), listOf(bg))
            frames()
            assertTrue(INSTALL_TITLE in texts, "$texts")
            // the one that is back is said to be missing in the question that is still open
            server.catalog(listOf(installed("llm")), listOf(bg))
            frames()
            assertTrue(INSTALL_TITLE !in texts, "$texts")
            assertTrue("dev.dock.bg also needs dev.dock.dm, which is not installed now, so nothing was sent." in texts, "$texts")
            assertEquals(emptyList(), server.changes)
        }
    }

    // Bug caught: a plugin that was removed is said to need no approval any more, or to have no update.
    @Test
    fun aRemovedPluginIsSaidToBeGoneWhenItsQuestionCloses() {
        for ((plugin, button) in listOf(installed("own", more = ",$SERVE") to "Allow…", updated("""["perm:llm"]""") to "Update")) {
            changeScreen(listOf(plugin)) { server ->
                val name = if (button == "Update") "img" else "own"
                open(name)
                click(button)
                server.catalog(emptyList(), emptyList())
                frames()
                assertTrue("dev.dock.$name is no longer installed." in texts && "Cancel" !in texts, "$texts")
            }
        }
    }

    private fun FakeServer.failList(id: String?) =
        push("""{"type":"error",${id?.let { "\"id\":$it," }.orEmpty()}"code":"internal","message":"no list"}""")

    private val FakeServer.lastList: String get() = messages("list").last().getValue("id").toString()

    // R16, R20, R22. Bug caught: a list that failed is taken for the new one, so that the old grants are asked about as the new
    // ones, or it goes unsaid or is said twice.
    @Test
    fun aListThatCannotBeReadAfterAChangeIsSaidAndAsksNothing() {
        val lost =
            "dev.dock.bg has changed, so it was not installed. " +
                "The list could not be read. Press Refresh to see what it asks for now."
        for ((type, rest, said) in listOf(
            Triple("error", refused("stale"), lost),
            Triple("changed", changed("0.1.0"), "Installing dev.dock.bg worked, but the list could not be read. Press Refresh."),
        )) {
            for (drops in listOf(false, true)) {
                changeScreen(emptyList(), listOf(PLAIN)) { server ->
                    installPlain()
                    end(server, type, rest)
                    if (drops) server.close() else server.failList(server.lastList)
                    frames()
                    assertTrue(said in texts && "no list" !in texts, "$texts")
                    assertTrue(INSTALL_TITLE !in texts && "Installing dev.dock.bg…" !in texts, "$texts")
                    if (!drops) assertFalse(isOff("Install"))
                }
            }
        }
    }

    // Bug caught: with a server that names no request in its error, the change stays under way for good.
    @Test
    fun aRefreshEndsAChangeWhoseListWasNeverAnswered() =
        changeScreen(emptyList(), listOf(PLAIN)) { server ->
            installPlain()
            end(server, "changed", changed("0.1.0"))
            server.failList(null)
            frames()
            click("Refresh")
            relist(server, listOf(installed("bg")), installed = listOf("dev.dock.bg"))
            assertTrue("Run" in texts && "Installing dev.dock.bg…" !in texts, "$texts")
            assertTrue(texts.none { "could not be read" in it }, "$texts")
        }

    private val typing = """"inputs":[{"name":"text","type":"string","required":false,"default":null}]"""

    private fun img(more: String = "") = installed("img", more = more).replace(""""inputs":[]""", typing)

    private fun SceneUi.askToRemove(row: String = "img") {
        open(row)
        if ("Manage, collapsed" in descriptions) click("Manage")
        click("Remove")
    }

    private val removal = """{"type":"remove","plugin":"dev.dock.img"}"""

    // AC24, R27. Bug caught: one of the four facts is missing or wrong, the plugin is removed without a yes, the focus is on the
    // yes, or a Cancel closes the group that the button is in.
    @Test
    fun aRemovalSaysWhatGoesAndWhatStaysAndSendsNothingBeforeTheYes() {
        val again = "It can be installed again from the catalog."
        val lost = "The catalog does not have it, so it cannot be installed again from there."
        for ((more, said, not) in listOf(Triple(""","in_catalog":true""", again, lost), Triple("", lost, again))) {
            changeScreen(listOf(img(more))) { server ->
                open("img")
                type(field("text"), "a cat")
                click("Manage")
                for (key in listOf(Key.Enter, Key.Escape)) {
                    val pressed = node("Remove").boundsInRoot
                    click("Remove")
                    assertFalse(node("Remove").boundsInRoot.overlaps(pressed))
                    assertFalse(node("Cancel").boundsInRoot.overlaps(pressed))
                    val facts =
                        listOf(
                            "Remove dev.dock.img 1.0.0?",
                            "Queued and scheduled flows that use it will fail.",
                            "The files it made and its downloaded models stay.",
                            said,
                        )
                    assertTrue(texts.containsAll(facts) && not !in texts, "$texts")
                    assertTrue(isFocused("Cancel"))
                    press(key)
                    assertTrue(isFocused("Remove") && "Cancel" !in texts, "$texts")
                }
                assertEquals("a cat", field("text").typed)
                assertEquals(emptyList(), server.changes)
                click("Remove")
                click("Remove")
                assertEquals(listOf(removal), server.changes)
                assertTrue("Removing dev.dock.img…" in texts && isOff("Run") && isOff("Remove"), "$texts")
            }
        }
    }

    // AC28, NFR6. Bug caught: a step of a removal can only be done with the pointer, or its buttons do not say which plugin
    // they are for.
    @Test
    fun theKeyboardAloneRemoves() =
        changeScreen(listOf(img(), installed("dm"))) { server ->
            tabTo("the row") { it.spoken == "img, dev.dock.img, version 1.0.0, installed" }
            press(Key.Enter)
            tabTo("Manage") { it.spoken == "Manage, collapsed" }
            press(Key.Enter)
            tabTo("Remove") { it.spoken == "Remove dev.dock.img 1.0.0" }
            press(Key.Enter)
            assertEquals("Cancel removing dev.dock.img", focused?.spoken)
            tabTo("the yes") { it.spoken == "Remove dev.dock.img 1.0.0" }
            assertEquals(emptyList(), server.changes)
            press(Key.Enter)
            assertEquals(listOf(removal), server.changes)
        }

    // AC24, R28. Bug caught: the form of a removed plugin stays, is said to be "no longer in the list", keeps what was typed for
    // the next install, or what the user went on to is closed.
    @Test
    fun afterARemovalItsFormClosesUnlessTheUserWentOn() {
        for (early in listOf(false, true)) {
            changeScreen(listOf(img(), installed("dm"))) { server ->
                open("img")
                type(field("text"), "a cat")
                askToRemove()
                click("Remove")
                // a list that was made between the removal and its answer
                if (early) server.catalog(listOf(installed("dm")), listOf(offered("img")))
                end(server, "changed", """"plugin":"dev.dock.img"""")
                relist(server, listOf(installed("dm")), listOf(offered("img")))
                assertTrue("img was removed." in texts && "Run" !in texts, "$texts")
                assertTrue(texts.none { "no longer" in it || it.startsWith("Removing") }, "$texts")
                open("img")
                server.catalog(listOf(installed("dm")), listOf(offered("img")))
                frames()
                assertTrue("About img" in texts && "img was removed." !in texts, "$texts")
                server.catalog(listOf(img(), installed("dm")), emptyList())
                frames()
                assertEquals("", field("text").typed)
            }
        }
        changeScreen(listOf(img(), installed("dm"))) { server ->
            askToRemove()
            click("Remove")
            open("dm")
            end(server, "changed", """"plugin":"dev.dock.img"""")
            relist(server, listOf(installed("dm")), listOf(offered("img")))
            assertTrue("Run" in texts && "img was removed." !in texts, "$texts")
            // the removal is over: opened later, it is not closed
            open("img")
            server.catalog(listOf(installed("dm")), listOf(offered("img")))
            frames()
            assertTrue("About img" in texts, "$texts")
        }
    }

    // R27, R28, edge case "no longer loads". Bug caught: such a plugin cannot be removed here, or its pane turns into the offer to
    // install it instead of saying that it was removed.
    @Test
    fun aPluginThatNoLongerLoadsCanBeRemoved() {
        val broken = """{"id":"dev.dock.img","version":"1.0.0","commands":[],"in_catalog":true,"update":{"version":"1.1.0","adds":[]}}"""
        changeScreen(listOf(broken)) { server ->
            askToRemove("dev.dock.img")
            click("Remove")
            assertEquals(listOf(removal), server.changes)
            end(server, "changed", """"plugin":"dev.dock.img"""")
            relist(server, emptyList(), listOf(offered("img")))
            assertTrue("dev.dock.img was removed." in texts && "Install" !in texts, "$texts")
            server.catalog(emptyList(), listOf(offered("img")))
            frames()
            assertTrue("dev.dock.img was removed." in texts, "$texts")
            server.catalog(listOf(img()), emptyList())
            frames()
            assertTrue("dev.dock.img was removed." !in texts, "$texts")
        }
    }

    // R5, R28. Bug caught: an update, or a removal that failed, drops what the user entered on the mac screen, too.
    @Test
    fun onlyARemovalForgetsWhatWasEntered() =
        formScreen(allowInstall = true) { server, client ->
            val forgotten = mutableListOf<String>()
            val flow = ChangeFlow(client, CoroutineScope(Dispatchers.Unconfined), { forgotten += it }) { "dev.dock.img" }
            server.catalog(listOf(updated()), emptyList())
            val state = client.state.value
            flow.start(state.plugins.single().wantedUpdate(state.installed)!!)
            end(server, "changed", changed("1.1.0"))
            relist(server, listOf(img()))
            assertEquals(emptyList(), forgotten)
            for ((type, rest) in listOf("error" to refused("change_failed"), "changed" to """"plugin":"dev.dock.img"""")) {
                assertEquals(emptyList(), forgotten)
                val now = client.state.value
                val plugin = now.plugins.single()
                flow.start(plugin.wantedRemoval())
                flow.answer(flow.asked!!, Answer.Yes)
                end(server, type, rest)
            }
            assertEquals(listOf("dev.dock.img"), forgotten)
        }

    // AC25, R28. Bug caught: a removal that failed closes the form or empties it, or later passes for one that worked; or a list
    // that could not be read after one that worked goes unsaid.
    @Test
    fun aRemovalThatFailsSaysWhyAndLeavesTheForm() =
        changeScreen(listOf(img())) { server ->
            open("img")
            type(field("text"), "a cat")
            askToRemove()
            click("Remove")
            end(server, "error", refused("change_failed", "cannot remove it"))
            assertTrue("Removing dev.dock.img failed: cannot remove it" in texts && !isOff("Remove"), "$texts")
            assertEquals("a cat", field("text").typed)
            server.catalog(emptyList(), emptyList())
            frames()
            assertTrue("img is no longer in the list." in texts, "$texts")
            server.catalog(listOf(img()), emptyList())
            frames()
            askToRemove()
            click("Remove")
            end(server, "changed", """"plugin":"dev.dock.img"""")
            server.failList(server.lastList)
            frames()
            assertTrue("Removing dev.dock.img worked, but the list could not be read. Press Refresh." in texts, "$texts")
            click("Refresh")
            relist(server, emptyList())
            assertTrue("img was removed." in texts, "$texts")
        }

    // R16, R27. Bug caught: the question goes on saying that the plugin can be installed again when that is no longer so, or
    // asks about one that is gone or does not load.
    @Test
    fun aQuestionAboutARemovalThatIsNoLongerTrueCloses() {
        val broken = "dev.dock.img no longer loads. Remove it in a terminal: dock plugin remove dev.dock.img"
        for ((plugins, installed, said) in listOf(
            Triple(listOf(img()), null, "dev.dock.img has changed while you were asked, so nothing was sent."),
            Triple(emptyList(), null, "dev.dock.img is no longer installed."),
            Triple(emptyList(), listOf("dev.dock.img"), broken),
        )) {
            val known = img(""","in_catalog":true""")
            changeScreen(listOf(known)) { server ->
                askToRemove()
                server.catalog(listOf(known, installed("dm")), emptyList())
                frames()
                assertTrue(isFocused("Cancel"))
                server.catalog(plugins, emptyList(), installed)
                frames()
                assertTrue(said in texts && "Cancel" !in texts, "$texts")
                assertEquals(emptyList(), server.changes)
            }
        }
    }
}
