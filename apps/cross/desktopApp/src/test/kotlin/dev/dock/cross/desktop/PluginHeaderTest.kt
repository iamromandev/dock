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
            assertTrue("Update" !in texts && TURN_ON in texts, "$texts")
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
            assertTrue(REMOVE in texts && TURN_ON in texts && "Remove" !in texts, "$texts")
            tabTo("Copy") { it.shows("Copy") }
            press(Key.Enter)
            assertEquals(REMOVE, clipboard.text)
        }
    }

    // R27. Bug caught: the group that was opened for one plugin is open for the next, with its Remove button in sight.
    @Test
    fun anOpenGroupIsClosedForAnotherPlugin() =
        catalogScreen(listOf(installed("img"), installed("dm")), emptyList(), allowInstall = true) {
            open("img")
            click("Manage")
            assertTrue("Manage, expanded" in descriptions, "$descriptions")
            open("dm")
            assertTrue("Manage, collapsed" in descriptions && "Remove" !in texts, "$texts")
        }

    // AC11, R13. Bug caught: a plugin in several folders gets a command that installs it by its id, or none to remove it.
    @Test
    fun anUpdateFromSeveralFoldersOffersNoCommandAndNoButton() {
        val update = ""","update":{"version":"1.1.0","adds":[],"several":true}"""
        catalogScreen(listOf(installed("img", more = update)), emptyList(), allowInstall = true) {
            open("img")
            assertTrue("It is in several catalog folders, so install it by its folder in a terminal." in texts, "$texts")
            assertTrue("It asks for nothing new." in texts, "$texts")
            assertTrue(texts.none { it == "Copy" || it == "Update" || it.startsWith("dock plugin") }, "$texts")
            click("Manage")
            assertTrue(described("Remove dev.dock.img 1.0.0").isWhole && texts.none { it.startsWith("dock plugin") }, "$texts")
            assertTrue(TURN_ON !in texts, "$texts")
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

    // R27, point 5. Bug caught: "Manage" makes a short form keep half of the window from a run also while it is closed.
    @Test
    fun aClosedGroupLeavesARunTheRoomOfAShortForm() {
        val tops =
            listOf(false, true).map { allowed ->
                var top = 0f
                catalogScreen(listOf(installed("img")), emptyList(), allowInstall = allowed) {
                    open("img")
                    click("Run")
                    top = node("Cancel run").boundsInRoot.top
                }
                top
            }
        assertTrue(tops[0] < 350f, "$tops")
        assertEquals(tops[0], tops[1])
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
            for (text in listOf("Run", "Cancel run", "it works")) assertTrue(node(text).isWhole, "$text: ${node(text).boundsInRoot}")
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

    // AC26, R29. Bug caught: with the option there is no Update button, or nothing beside it says what an update does to flows.
    @Test
    fun theUpdateButtonHasTheNoteAboutFlowsBesideIt() =
        catalogScreen(listOf(installed("img", more = UPDATE)), emptyList(), allowInstall = true) {
            open("img")
            val button = described("Update dev.dock.img to 1.1.0").boundsInRoot
            val note = node("Queued and scheduled flows that use this plugin have to be added again.").boundsInRoot
            assertTrue(note.left > button.right && note.top < button.bottom && button.top < note.bottom, "$button $note")
            assertTrue(INSTALL !in texts && TURN_ON !in texts, "$texts")
        }

    // AC17, R19, point 8. Bug caught: a program that was never allowed is not mentioned, cannot be allowed (also on the mac
    // screen), is allowed without a question or reinstalls the plugin; or a server that refuses for good is asked for ever.
    @Test
    fun aProgramWithoutApprovalIsSaidAndCanBeAllowed() {
        val said = "It is not allowed to start its own program on this Mac:"
        for ((id, name) in listOf("dev.dock.img" to "img", MAC_PLUGIN to "mac")) {
            fun plugin(approved: Boolean) =
                """{"id":"$id","version":"1.0.0","program":{"command":"serve","port":2000,"approved":$approved},
                    "commands":[{"name":"$name","summary":"s","inputs":[]}]}"""
            catalogScreen(listOf(plugin(false)), emptyList()) {
                open(name)
                assertTrue(texts.containsAll(listOf(said, "serve, port 2000", TURN_ON)) && "Allow…" !in texts, "$texts")
            }
            catalogScreen(listOf(plugin(false)), emptyList(), allowInstall = true) { server ->
                open(name)
                click(described("Allow the program of $id 1.0.0"))
                assertTrue(texts.containsAll(listOf("Allow $id 1.0.0 to start a program on this Mac?", "serve")), "$texts")
                assertEquals(emptyList(), server.messages("approve"))
                click("Allow")
                val sent = server.messages("approve").single()
                assertEquals("""{"command":"serve","port":2000}""", sent["program"].toString())
                val reason = "its command has unprintable characters; approve it in a terminal"
                server.push("""{"type":"error","id":${sent["id"]},"code":"change_failed","message":"$reason"}""")
                frames()
                assertTrue("Allowing the program of $id failed: $reason" in texts && "Allow" !in texts, "$texts")
                server.catalog(listOf(plugin(true)), emptyList())
                frames()
                assertTrue(said !in texts && "Allow…" !in texts, "$texts")
            }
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
