package dev.dock.cross.desktop

import androidx.compose.ui.input.key.Key
import dev.dock.cross.MAC_PLUGIN
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

private const val UPDATE =
    ""","update":{"version":"1.1.0","adds":["perm:llm"],"program":{"command":"serve","port":2000}}"""

private const val INSTALL = "dock plugin install dev.dock.img"
private const val REMOVE = "dock plugin remove dev.dock.img"

class PluginHeaderTest {
    // AC8, AC9, AC10, R10, R12. Bug caught: the form does not say that there is an update or what it adds, or offers to
    // do it here.
    @Test
    fun anUpdateIsSaidAboveTheFormWithWhatItAddsAndTheCommand() {
        val clipboard = FakeClipboard()
        catalogScreen(listOf(installed("img", more = UPDATE)), emptyList(), clipboard) {
            open("img")
            val shown =
                listOf(
                    "dev.dock.img, version 1.0.0",
                    "Update available: 1.1.0",
                    "It adds:",
                    "using the local model",
                    "starting a program on this Mac: serve, port 2000",
                    INSTALL,
                    "Run",
                )
            assertTrue(texts.containsAll(shown), "$texts")
            assertTrue(node("Update available: 1.1.0").boundsInRoot.top < node("Run").boundsInRoot.top)
            click("Copy")
            assertEquals(INSTALL, clipboard.text)
            assertTrue("Update" !in texts, "$texts")
            // a screen reader tells the two buttons apart
            click("Manage")
            assertTrue(descriptions.containsAll(listOf("Copy $INSTALL", "Copy $REMOVE")), "$descriptions")
        }
    }

    // AC10, R12, NFR6. Bug caught: the remove command is missing, always open, or out of the keyboard's reach.
    @Test
    fun theRemoveCommandIsInAGroupThatIsClosedAtFirst() {
        val clipboard = FakeClipboard()
        catalogScreen(listOf(installed("img")), emptyList(), clipboard) {
            open("img")
            assertTrue(texts.none { it.startsWith("dock plugin") || it.startsWith("Update") }, "$texts")
            tabTo("Manage") { it.spoken == "Manage, collapsed" }
            press(Key.Enter)
            assertTrue(REMOVE in texts, "$texts")
            tabTo("Copy") { it.shows("Copy") }
            press(Key.Enter)
            assertEquals(REMOVE, clipboard.text)
        }
    }

    // AC11, R13. Bug caught: a plugin in several folders gets a command that installs it by its id, or none to remove it.
    @Test
    fun anUpdateFromSeveralFoldersOffersNoCommand() {
        val update = ""","update":{"version":"1.1.0","adds":[],"several":true}"""
        catalogScreen(listOf(installed("img", more = update)), emptyList()) {
            open("img")
            assertTrue("It is in several catalog folders, so install it by its folder in a terminal." in texts, "$texts")
            assertTrue("It asks for nothing new." in texts, "$texts")
            assertTrue("Copy" !in texts && texts.none { it.startsWith("dock plugin") }, "$texts")
            click("Manage")
            assertTrue(REMOVE in texts && INSTALL !in texts, "$texts")
        }
    }

    // AC8, R10. Bug caught: an installed plugin that no longer loads cannot be opened, or gets a form.
    @Test
    fun aPluginThatNoLongerLoadsOpensItsUpdateWithoutAForm() =
        catalogScreen(listOf("""{"id":"dev.dock.img","version":"1.0.0","commands":[]$UPDATE}"""), emptyList()) { server ->
            open("dev.dock.img")
            assertTrue(texts.containsAll(listOf("Update available: 1.1.0", INSTALL)), "$texts")
            assertTrue("Run" !in texts, "$texts")
            server.catalog(listOf(installed("img", "1.1.0")), emptyList())
            frames()
            assertTrue("Run" in texts && texts.none { it.startsWith("Update available") }, "$texts")
        }

    // R5, R10. Bug caught: the open plugin stops loading and is said to be gone, while its row with the update is there.
    @Test
    fun aFormWhosePluginStopsLoadingShowsItsUpdateWithoutANote() =
        catalogScreen(listOf(installed("img")), emptyList()) { server ->
            open("img")
            server.catalog(listOf("""{"id":"dev.dock.img","version":"1.0.0","commands":[]$UPDATE}"""), emptyList())
            frames()
            assertTrue(texts.containsAll(listOf("Update available: 1.1.0", "It no longer loads, so it has no form.")), "$texts")
            assertTrue(texts.none { "no longer in the list" in it }, "$texts")
        }

    // R5, R10. Bug caught: the note still says that a plugin is gone once a list has brought its row back, with an update only.
    @Test
    fun theNoteOfAGonePluginGoesWhenItsRowIsBackWithoutAForm() =
        catalogScreen(listOf(installed("img")), emptyList()) { server ->
            open("img")
            server.catalog(emptyList(), emptyList())
            frames()
            assertTrue("img is no longer in the list." in texts, "$texts")
            server.catalog(listOf("""{"id":"dev.dock.img","version":"1.0.0","commands":[]$UPDATE}"""), emptyList())
            frames()
            assertTrue(texts.none { "no longer in the list" in it }, "$texts")
        }

    // R10, R21. Bug caught: the update does not say that it needs a plugin which is not there, or names one that is.
    @Test
    fun anUpdateSaysWhichNeededPluginsAreNotInstalled() {
        val update = ""","update":{"version":"1.1.0","adds":[],"needs":["dev.dock.llm","dev.dock.old"]}"""
        val img = listOf(installed("img", more = update))
        catalogScreen(img, emptyList(), installed = listOf("dev.dock.img", "dev.dock.old")) { server ->
            open("img")
            assertTrue(texts.containsAll(listOf("It needs:", "dev.dock.llm, not installed")), "$texts")
            assertTrue(texts.none { it.startsWith("dev.dock.old") }, "$texts")
            server.catalog(img, emptyList(), listOf("dev.dock.img", "dev.dock.old", "dev.dock.llm"))
            frames()
            assertTrue("It needs:" !in texts, "$texts")
        }
    }

    // R10. Bug caught: the notice of one plugin opens scrolled to where that of another was left.
    @Test
    fun theNoticeOfAnotherPluginStartsAtItsTop() {
        val adds = (1..30).joinToString { "\"perm:p$it\"" }

        fun broken(name: String) = """{"id":"dev.dock.$name","version":"1.0.0","commands":[],"update":{"version":"1.1.0","adds":[$adds]}}"""
        catalogScreen(listOf(broken("img"), broken("dm")), emptyList()) {
            open("dev.dock.img")
            scroll(node("It adds:").boundsInRoot.center, 20f)
            open("dev.dock.dm")
            assertTrue(node("dev.dock.dm, version 1.0.0").isWhole, "${node("dev.dock.dm, version 1.0.0").boundsInRoot}")
        }
    }

    // R10. Bug caught: the update and the commands above a form push the output of a run, or its buttons, out of the window.
    @Test
    fun anUpdateLeavesARunItsHalfOfTheWindow() {
        val inputs = (1..6).joinToString { """{"name":"i$it","type":"string","required":false,"default":null}""" }
        val img =
            """{"id":"dev.dock.img","version":"1.0.0"$UPDATE,"commands":[{"name":"img","summary":"s","inputs":[$inputs]}]}"""
        catalogScreen(listOf(img), emptyList(), width = 800, height = 600) { server ->
            open("img")
            click("Manage")
            click("Run")
            val run = server.runMessages.single().getValue("id")
            server.push("""{"type":"ui","run":$run,"method":"output","params":{"text":"it works"}}""")
            frames()
            for (text in listOf("Run", "Cancel", "it works")) assertTrue(node(text).isWhole, "$text: ${node(text).boundsInRoot}")
            assertTrue(node("Run").boundsInRoot.bottom <= 300f, "${node("Run").boundsInRoot}")
        }
    }

    // R10. Bug caught: a form opened after another that was scrolled down starts further down, with the update out of sight.
    @Test
    fun anotherFormStartsAtItsTop() {
        fun long(name: String) =
            """{"id":"dev.dock.$name","version":"1.0.0"$UPDATE,"commands":[{"name":"$name","summary":"s","inputs":[
                ${(1..20).joinToString { """{"name":"i$it","type":"string","required":false,"default":null}""" }}]}]}"""
        catalogScreen(listOf(long("img"), long("dm")), emptyList(), width = 800, height = 600) {
            open("img")
            scroll(fields.first().boundsInRoot.center, 20f)
            open("dm")
            assertTrue(node("dev.dock.dm, version 1.0.0").isWhole, "${node("dev.dock.dm, version 1.0.0").boundsInRoot}")
        }
    }

    // R10. Bug caught: the mac screen, which is not a form, does not say that there is an update.
    @Test
    fun theMacScreenSaysItsUpdateToo() {
        val mac =
            """{"id":"$MAC_PLUGIN","version":"1.0.0"$UPDATE,"commands":[{"name":"mac","summary":"s","inputs":[]}]}"""
        catalogScreen(listOf(mac), emptyList()) {
            open("mac")
            assertTrue(texts.containsAll(listOf("Update available: 1.1.0", "Clean this Mac")), "$texts")
        }
    }
}
