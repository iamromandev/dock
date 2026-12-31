package dev.dock.cross

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull

private fun obj(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

/** The `[app]` of the radio plugin as the server sends it, shortened. */
internal const val RADIO_APP =
    """{"title":"Radio","screen":"list","command":"radio",
    "tables":{"stations":["Id","Station","Country"],"favorites":["Name","Station"],"now":["Station"],"genres":["Name"]},
    "start":{"action":"now"},
    "search":{"label":"Search stations","run":{"action":"search","target":"{text}","tag":"{genre}"}},
    "filters":{"genre":{"label":"Genre","suggest":{"table":"genres","column":"Name","run":{"action":"channels","target":"genres"}}}},
    "tabs":[
      {"title":"Stations","table":"stations","line":"{Station}","detail":"{Country}","hint":"Search for a station to start.",
       "empty":"No stations found.","click":{"run":{"action":"play","station":"{Id}"}},
       "buttons":[{"label":"Save","run":{"action":"fav","target":"add","name":"{Station}","station":"{Id}"}}],"actions":[]},
      {"title":"Favorites","table":"favorites","line":"{Name}","open_run":{"action":"fav","target":"list"},
       "buttons":[],"actions":[{"label":"Clear","run":{"action":"fav","target":"clear"}}]}],
    "status":{"table":"now","line":"{Station}","empty":"Nothing is playing","button":{"label":"Stop","run":{"action":"stop"}}}}"""

internal val RADIO =
    CommandInfo(
        "radio",
        "",
        listOf("action", "target", "tag", "name", "station")
            .map { InputInfo(it, "string", it == "action", null) } + InputInfo("limit", "int", false, null),
    )

class AppSpecTest {
    // Bug caught: a part of the section is lost or misread, so a button or tab is missing or runs something else.
    @Test
    fun theWholeSectionIsRead() {
        val app = assertNotNull(AppSpec.parse(obj(RADIO_APP)))
        assertEquals("Radio" to "radio", app.title to app.command)
        assertEquals(listOf("Name", "Station"), app.tables["favorites"])
        assertEquals(obj("""{"action":"now"}"""), app.start)
        assertEquals("Search stations", app.search?.label)
        assertEquals(
            FilterSpec("Genre", SuggestSpec("genres", "Name", obj("""{"action":"channels","target":"genres"}"""))),
            app.filters["genre"],
        )
        val (stations, favorites) = app.tabs
        assertEquals(RowAction.Run(obj("""{"action":"play","station":"{Id}"}""")), stations.click)
        assertEquals(listOf("Save"), stations.buttons.map { it.label })
        assertEquals("Search for a station to start." to "No stations found.", stations.hint to stations.empty)
        assertEquals("{Country}", stations.detail)
        assertEquals(obj("""{"action":"fav","target":"list"}"""), favorites.openRun)
        assertEquals(listOf("Clear"), favorites.actions.map { it.label })
        assertEquals("Nothing is playing", app.status?.empty)
        assertEquals("Stop", app.status?.button?.label)
        val opening = RADIO_APP.replace(""""click":{"run":{"action":"play","station":"{Id}"}}""", """"click":{"open":"Id"}""")
        assertEquals(
            RowAction.Open("Id"),
            AppSpec
                .parse(obj(opening))
                ?.tabs
                ?.first()
                ?.click,
        )
    }

    // R3, AC3. Bug caught: a section that is only partly understood gives a screen with a part missing instead of the form.
    @Test
    fun aSectionWithAPartThatIsNotUnderstoodIsNoSection() {
        val broken =
            listOf(
                "\"screen\":\"list\"" to "\"screen\":\"grid\"",
                "\"click\":{\"run\"" to "\"click\":{\"speak\"",
                "\"table\":\"favorites\"" to "\"table\":\"other\"",
                "\"label\":\"Stop\"," to "",
                "\"start\":{\"action\":\"now\"}" to "\"start\":\"now\"",
                "\"column\":\"Name\"" to "\"column\":\"Nom\"",
            )
        for ((from, to) in broken) {
            val text = RADIO_APP.replace(from, to)
            assertEquals(false, text == RADIO_APP, from)
            assertNull(AppSpec.parse(obj(text)), to)
        }
        assertNull(AppSpec.parse(null))
    }

    // R4, NFR4. Bug caught: a value that holds a placeholder is expanded again.
    @Test
    fun aValueIsInsertedOnce() {
        val values = mapOf("Station" to "{Id} \"x\" \\1 $0", "Id" to "u1")
        assertEquals("u1: {Id} \"x\" \\1 $0", fill("{Id}: {Station}", values))
        assertNull(fill("{Other}", values))
    }

    // AC4. Bug caught: a row value changes another input or adds one.
    @Test
    fun aRowValueFillsOnlyItsOwnInput() {
        val run = obj("""{"action":"fav","name":"{Station}","station":"{Id}","limit":5}""")
        val filled = fillRun(run, mapOf("Station" to "{Id} \"x\"", "Id" to "u1"), RADIO, drop = false)
        assertEquals(Filled.Ready(obj("""{"action":"fav","name":"{Id} \"x\"","station":"u1","limit":5}""")), filled)
    }

    // R11. Bug caught: an empty search or filter text is sent as an empty input, or a required one is left out of a run.
    @Test
    fun anEmptyTextDropsItsInput() {
        val run = obj("""{"action":"search","target":"{text}","tag":"{genre}"}""")
        val filled = fillRun(run, mapOf("text" to "  ", "genre" to "jazz"), RADIO, drop = true)
        assertEquals(Filled.Ready(obj("""{"action":"search","tag":"jazz"}""")), filled)
        assertEquals(Filled.Missing, fillRun(obj("""{"action":"{text}"}"""), mapOf("text" to ""), RADIO, drop = true))
    }

    // AC4. Bug caught: a text that is no number is sent for an int input, or the input is not named.
    @Test
    fun anIntInputTakesOnlyAWholeNumber() {
        val run = obj("""{"action":"search","limit":"{text}"}""")

        fun filled(text: String) = fillRun(run, mapOf("text" to text), RADIO, drop = true)
        assertEquals(Filled.Ready(obj("""{"action":"search","limit":12}""")), filled(" 12 "))
        for (other in listOf("abc", "1.5", "+3")) assertEquals(Filled.NotANumber("limit"), filled(other))
    }
}
