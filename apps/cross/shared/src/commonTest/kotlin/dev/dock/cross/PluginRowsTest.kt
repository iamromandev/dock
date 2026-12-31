package dev.dock.cross

import kotlinx.serialization.json.JsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlin.time.Duration.Companion.milliseconds
import kotlin.time.measureTime

private fun command(
    name: String,
    summary: String = "",
    title: String? = null,
    keywords: List<String> = emptyList(),
    inputs: List<InputInfo>? = emptyList(),
) = CommandInfo(name, summary, inputs, title?.let { CommandUi(title = it) }, keywords)

class PluginRowsTest {
    private val plugins =
        listOf(
            PluginInfo("dev.dock.dm", listOf(command("dm", "chat")), "0.8.0"),
            PluginInfo("dev.dock.image", listOf(command("image", "draws", title = "Create image")), "0.2.4"),
            PluginInfo(
                "dev.dock.convert",
                listOf(command("convert", "changes formats", keywords = listOf("MP3")), command("probe", "reads a file")),
            ),
        )

    private fun names(query: String) = installedRows(plugins).matching(query).map { it.name }

    // AC1, R2. Bug caught: the command's name is shown where there is a title, the order heeds case or is the server's,
    // or two commands of one plugin share a row.
    @Test
    fun oneRowPerCommandSortedByNameIgnoringCase() {
        val rows = installedRows(plugins)
        assertEquals(listOf("convert", "Create image", "dm", "probe"), rows.map { it.name })
        assertEquals(listOf("0.2.4", "0.8.0"), rows.slice(1..2).map { it.version })
        val twins = installedRows(listOf("b", "a").map { PluginInfo(it, listOf(command("x"))) })
        assertEquals(listOf("a", "b"), twins.map { it.key.plugin })
    }

    // AC2, R3. Bug caught: the search heeds case, takes the words as one text, is content with any one word, or leaves out
    // the title, command name, summary, keyword or id.
    @Test
    fun everyWordOfTheSearchMustOccurSomewhere() {
        assertEquals(listOf("convert"), names("mp3"))
        assertEquals(listOf("convert"), names("  Mp3 \t FORMATS "))
        assertEquals(emptyList(), names("mp3 zebra"))
        assertEquals(listOf("Create image"), names("create"))
        assertEquals(listOf("Create image"), names("image draws"))
        assertEquals(listOf("convert", "probe"), names("dock.convert"))
        assertEquals(4, names("   ").size)
    }

    // AC27, NFR4. Bug caught: a search that lowers or joins every text for each word is too slow for a long list.
    @Test
    fun twoHundredRowsAreFilteredWithinATenthOfASecond() {
        val many = (1..200).map { PluginInfo("dev.dock.p$it", listOf(command("c$it", "word ".repeat(50)))) }
        val rows = installedRows(many)
        var found = 0
        val took = measureTime { found = rows.matching("word dock c1").size }
        assertEquals(111, found)
        assertTrue(took < 100.milliseconds, "$took")
    }

    // AC8, R9. Bug caught: a plugin that is not installed reads as installed, has no title, is unsorted or is not found
    // by the search.
    @Test
    fun notInstalledPluginsAreRowsSortedAndSearchedLikeTheOthers() {
        fun offered(
            id: String,
            vararg commands: CommandInfo,
        ) = AvailablePlugin(id, "1.0.0", "", emptyList(), emptyList(), null, false, commands.toList())
        val cut = command("cut", title = "Background", keywords = listOf("MP4"))
        val rows = availableRows(listOf(offered("z", command("zip")), offered("b", cut)))
        assertEquals(listOf("Background", "zip"), rows.map { it.name })
        assertEquals(RowState.NotInstalled, rows[0].state)
        assertEquals(listOf("Background"), rows.matching("mp4").map { it.name })
    }

    // AC8, R10. Bug caught: an update is not marked, or a broken plugin that has one gets no row to open.
    @Test
    fun anInstalledRowWithAnUpdateSaysSoAlsoWhenThePluginNoLongerLoads() {
        val update = UpdateInfo("2.0.0", emptyList(), null, false)
        val rows =
            installedRows(
                listOf(
                    PluginInfo("p", listOf(command("c")), "1.0.0", update = update),
                    PluginInfo("q.broken", emptyList(), "1.0.0", update = update),
                    PluginInfo("r.empty", emptyList(), "1.0.0"),
                ),
            )
        assertEquals(listOf("c", "q.broken"), rows.map { it.name })
        assertEquals(listOf(RowState.UpdateAvailable, RowState.UpdateAvailable), rows.map { it.state })
        assertEquals(listOf("2.0.0", "2.0.0"), rows.map { it.update })
        assertEquals(null, rows[1].command)
    }

    // AC4, R5. Bug caught: a new summary or keyword resets the form, a changed input or section keeps it, or a missing
    // command is kept.
    @Test
    fun aCommandIsKeptWhileItsInputsAndSectionAreTheSame() {
        val input = InputInfo("n", "int", false, JsonPrimitive(1))
        val old = command("c", "old", title = "T", inputs = listOf(input))

        fun kept(vararg now: CommandInfo) = keep("p", old, listOf(PluginInfo("p", now.toList(), "2")))
        val reworded = old.copy(summary = "new", keywords = listOf("k"))
        assertEquals(Kept.Same(reworded), kept(reworded))
        val wider = old.copy(inputs = listOf(input.copy(default = JsonPrimitive(2))))
        assertEquals(Kept.Changed(wider), kept(wider))
        val retitled = old.copy(ui = CommandUi(title = "U"))
        assertEquals(Kept.Changed(retitled), kept(retitled))
        assertEquals(Kept.Gone, kept(command("other")))
        assertEquals(Kept.Gone, keep("p", old, listOf(PluginInfo("q", listOf(old)))))
    }

    // R9. Bug caught: the plugin's list screen is named after its command, or another command takes the title too.
    @Test
    fun theRowOfTheListScreenHasItsTitle() {
        val app = AppSpec("Stations", "radio", emptyMap(), null, null, emptyMap(), emptyList(), null)
        val commands = listOf(command("radio", title = "Play radio"), command("other"))
        val rows = installedRows(listOf(PluginInfo("dev.dock.radio", commands, app = app)))
        assertEquals(listOf("other", "Stations"), rows.map { it.name })
    }
}
