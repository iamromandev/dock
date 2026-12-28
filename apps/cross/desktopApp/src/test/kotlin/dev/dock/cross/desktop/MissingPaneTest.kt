package dev.dock.cross.desktop

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** An installed plugin `dev.dock.[name]` with one command [name]; [more] are further fields of the plugin. */
internal fun installed(
    name: String,
    version: String = "1.0.0",
    more: String = "",
) = """{"id":"dev.dock.$name","version":"$version"$more,"commands":[{"name":"$name","summary":"does $name","inputs":[]}]}"""

/** A catalog plugin `dev.dock.[name]` that is not installed, with one command [name]. */
internal fun offered(
    name: String,
    more: String = "",
    grants: String = "[]",
    needs: String = "[]",
) = """{"id":"dev.dock.$name","version":"0.1.0","description":"About $name","grants":$grants,"needs":$needs$more,
    "commands":[{"name":"$name","summary":"does $name","keywords":["key-$name"],"title":"$name"}]}"""

internal fun FakeServer.catalog(
    plugins: List<String>,
    available: List<String>,
    installed: List<String>? = null,
    id: String = "L",
) {
    val ids = installed?.let { all -> ""","installed":[${all.joinToString { "\"$it\"" }}]""" }.orEmpty()
    push("""{"type":"plugins","id":"$id","plugins":[${plugins.joinToString()}],"available":[${available.joinToString()}]$ids}""")
}

/** The plugins screen after the server sent these plugins. */
internal fun catalogScreen(
    plugins: List<String>,
    available: List<String>,
    clipboard: FakeClipboard = FakeClipboard(),
    width: Int = 900,
    height: Int = 700,
    installed: List<String>? = null,
    allowInstall: Boolean = false,
    test: SceneUi.(FakeServer) -> Unit,
) = formScreen(clipboard = clipboard, width = width, height = height, allowInstall = allowInstall) { server, _ ->
    server.catalog(plugins, available, installed)
    frames()
    test(server)
}

internal fun SceneUi.open(row: String) = click(pluginRows.single { it.startsWith("$row, ") }.let(::described))

private val BG =
    offered(
        "bg",
        ""","program":{"command":"serve 'a b'","port":2000}""",
        grants = """["perm:network","perm:llm","env:DOCK_BG_URL","perm:camera"]""",
        needs = """["dev.dock.llm","dev.dock.dm","dev.dock.broken"]""",
    )

class MissingPaneTest {
    // AC8, AC9, R9. Bug caught: opening a plugin that is not installed starts something, or leaves out what it is, asks
    // for or needs.
    @Test
    fun openingAPluginThatIsNotInstalledShowsWhatItIsAndSendsNothing() =
        catalogScreen(listOf(installed("dm")), listOf(BG), installed = listOf("dev.dock.dm", "dev.dock.broken")) { server ->
            val before = server.sent.size
            open("bg")
            val shown =
                listOf(
                    "dev.dock.bg, version 0.1.0",
                    "About bg",
                    "It asks for:",
                    "internet access",
                    "using the local model",
                    "reading the variable DOCK_BG_URL",
                    "perm:camera",
                    "starting a program on this Mac: serve 'a b', port 2000",
                    "It needs:",
                    "dev.dock.llm, not installed",
                    "dev.dock.dm, installed",
                    "dev.dock.broken, installed",
                )
            assertTrue(texts.containsAll(shown), "$texts")
            assertTrue("Run" !in texts, "$texts")
            assertEquals(before, server.sent.size)
        }

    // AC8, R9. Bug caught: the pane is titled after another command of the plugin than the row that was clicked.
    @Test
    fun thePaneIsTitledAsTheRowThatWasClicked() {
        val two =
            """{"id":"dev.dock.two","version":"1","grants":[],"commands":[{"name":"first","summary":"s"},
                {"name":"second","summary":"s"}]}"""
        catalogScreen(emptyList(), listOf(two)) {
            open("second")
            assertEquals(listOf(2, 1), listOf("second", "first").map { nodes(it).size }, "$texts")
        }
    }

    // AC10, R12. Bug caught: Copy puts another text on the clipboard than the one shown, there is a button that installs, or
    // nothing says how to get one.
    @Test
    fun theInstallCommandIsShownAndCopiedAndThereIsNoInstallButton() {
        val clipboard = FakeClipboard()
        catalogScreen(emptyList(), listOf(offered("bg")), clipboard) {
            open("bg")
            assertTrue("dock plugin install dev.dock.bg" in texts && "It asks for nothing." in texts, "$texts")
            click("Copy")
            assertEquals("dock plugin install dev.dock.bg", clipboard.text)
            assertTrue(TURN_ON in texts && "Install" !in texts, "$texts")
        }
    }

    // AC11, R13. Bug caught: a command or a button that the server refuses is offered for a plugin in several folders.
    @Test
    fun aPluginInSeveralFoldersOffersNoCommandAndNoButton() =
        catalogScreen(emptyList(), listOf(offered("bg", ""","several":true""")), allowInstall = true) {
            open("bg")
            assertTrue("It is in several catalog folders, so install it by its folder in a terminal." in texts, "$texts")
            assertTrue(texts.none { it == "Copy" || it == "Install" || it.startsWith("dock plugin") }, "$texts")
        }

    // R4, R9. Bug caught: after the command was run in a terminal, Refresh leaves the pane of a plugin that is now
    // installed, or of one that is no longer offered.
    @Test
    fun aRefreshOpensTheFormOfWhatWasInstalledAndClosesWhatIsNoLongerOffered() =
        catalogScreen(emptyList(), listOf(offered("bg"), offered("cut"))) { server ->
            open("bg")
            server.catalog(listOf(installed("bg")), listOf(offered("cut")))
            frames()
            assertTrue("Run" in texts, "$texts")
            open("cut")
            server.catalog(listOf(installed("bg")), emptyList())
            frames()
            assertTrue("cut is no longer in the list." in texts && "About cut" !in texts, "$texts")
        }

    // R5. Bug caught: a plugin that was removed in a terminal, and is still in the list as not installed, is said to be
    // gone from the list.
    @Test
    fun aRemovedPluginOfTheCatalogIsSaidToBeNoLongerInstalled() =
        catalogScreen(listOf(installed("bg")), emptyList()) { server ->
            open("bg")
            server.catalog(emptyList(), listOf(offered("bg")))
            frames()
            assertTrue("bg is no longer installed." in texts, "$texts")
        }
}
