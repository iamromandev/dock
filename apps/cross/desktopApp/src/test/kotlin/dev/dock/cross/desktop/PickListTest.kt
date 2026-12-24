package dev.dock.cross.desktop

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.input.key.Key
import dev.dock.cross.AskState
import dev.dock.cross.Checklist
import dev.dock.cross.DockClient
import dev.dock.cross.PickRow
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class PickListTest {
    private val rows =
        listOf(
            PickRow("1", listOf("Go", "~/go"), "dev", 1_100_000_000, true, null),
            PickRow("2", listOf("uv", "~/uv"), "dev", 3_200_000_000, false, "in use by uv"),
            PickRow("3", listOf("Homebrew\nfake row", "~/brew"), "brew", 400_000_000, false, null),
        )

    @Composable
    private fun Ticking() {
        var list by remember { mutableStateOf(Checklist(listOf("name", "path"), rows, setOf("1"), null)) }
        PickList(list, { key, on -> list = list.tick(key, on) })
    }

    // Bug caught: the rows do not show mac's ticks, a row has no name for a screen reader, or a blocked row can be ticked.
    @Test
    fun rowsShowTheirTicksAndABlockedRowCannotBeTicked() {
        SceneUi { Ticking() }.use { screen ->
            assertEquals(listOf(true, false, false), screen.ticks)
            assertEquals("uv, 3.2 GB, in use by uv, ~/uv", screen.names[1])
            assertEquals(true, "in use by uv" in screen.texts)
            screen.click(screen.rows[1])
            screen.click(screen.rows[2])
            assertEquals(listOf(true, false, true), screen.ticks)
            screen.press(Key.Tab)
            screen.press(Key.Tab)
            assertTrue("path: ~/uv" in screen.texts, "the keyboard reaches the full text of a blocked row too")
        }
    }

    // Bug caught: a line break in a name makes a second line, which can look like another row.
    @Test
    fun aNameWithALineBreakTakesOneRow() {
        SceneUi { Ticking() }.use { screen ->
            assertEquals(screen.rows[0].boundsInRoot.height, screen.rows[2].boundsInRoot.height)
        }
    }

    // NFR4. Bug caught: two files whose long paths differ only in the middle look the same and the full path is nowhere,
    // or the note mac adds after the path is cut off.
    @Test
    fun aLongPathKeepsItsEndAndIsShownInFullForMouseKeyboardAndScreenReader() {
        val folder = "~/Movies/" + "a long folder name/".repeat(8)
        val paths = listOf("one", "two").map { "$folder$it/${"deeper/".repeat(12)}clip.mov (linked)" }
        val long = paths.map { PickRow(it, listOf("clip.mov", it), null, 1, false, null) }
        val list = Checklist(listOf("name", "path"), long, emptySet(), null)
        SceneUi { PickList(list, { _, _ -> }) }.use { screen ->
            val cut = screen.texts.filter { it.startsWith("~/Movies/") && "…" in it && it.endsWith("clip.mov (linked)") }
            assertEquals(2, cut.size, screen.texts.toString())
            assertEquals(paths.map { "clip.mov, 1 B, $it" }, screen.names)
            screen.press(Key.Tab)
            assertEquals(1, screen.texts.count { it == "path: ${paths[0]}" }, "the row with the focus")
            screen.hover(screen.rows[1])
            screen.waitFor("path: ${paths[1]}")
        }
    }

    // Bug caught: the dialog keeps the narrow width of a message, which leaves no room for a path.
    @Test
    fun theDialogWithAListIsWide() {
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val params = Json.parseToJsonElement("""{"columns":["name"],"rows":[{"key":"1","cells":["Go"]}]}""").jsonObject
        val ask = AskState(7, "pick", params)
        SceneUi { AskDialog(ask, DockClient(FakeServer(), scope), scope) }.use { screen ->
            assertTrue(screen.rows[0].boundsInRoot.width > 600, "${screen.rows[0].boundsInRoot}")
        }
        scope.cancel()
    }

    // Bug caught: the count does not follow the ticks, or OK sends other keys than the ticked ones.
    @Test
    fun theDialogCountsTheTicksAndOkSendsThem() {
        val server = FakeServer()
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val client = DockClient(server, scope)
        runBlocking { client.connect("127.0.0.1", 1, "t") }
        val ask =
            AskState(
                7,
                "pick",
                Json
                    .parseToJsonElement(
                        """{"title":"What to clean","columns":["name"],"rows":[
                          {"key":"1","cells":["Go"],"size":1000,"ticked":true},
                          {"key":"2","cells":["uv"],"size":2000}]}""",
                    ).jsonObject,
            )
        SceneUi { AskDialog(ask, client, scope) }.use { screen ->
            assertEquals(true, "1 item, 1.0 kB" in screen.texts, screen.texts.toString())
            screen.click(screen.rows[1])
            assertEquals(true, "2 items, 3.0 kB" in screen.texts, screen.texts.toString())
            screen.click(screen.rows[0])
            screen.click("OK")
        }
        assertEquals("""{"type":"answer","ask":7,"result":{"keys":["2"]}}""", server.sent.last())
        scope.cancel()
    }
}
