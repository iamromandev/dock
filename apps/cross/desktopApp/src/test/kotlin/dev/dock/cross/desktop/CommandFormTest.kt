package dev.dock.cross.desktop

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

private const val TITLE = "Create image"

private const val IMAGE = """{"name":"image","summary":"","inputs":[
    {"name":"prompt","type":"string","required":true,"default":null},
    {"name":"width","type":"int","required":false,"default":512},
    {"name":"mode","type":"string","required":false,"default":null},
    {"name":"steps","type":"int","required":false,"default":null},
    {"name":"seed","type":"int","required":false,"default":null}],
    "ui":{"title":"$TITLE","submit":"Generate","fields":{
    "prompt":{"label":"Prompt","help":"What to draw","widget":"multiline"},
    "width":{"label":"Width","widget":"slider","min":256,"max":2048,"step":16},
    "mode":{"label":"Mode","widget":"choice","choices":["fast","fine"]},
    "steps":{"label":"Steps","group":"Advanced","min":1,"max":50},
    "seed":{"label":"Seed","group":"Advanced","min":0,"max":4294967295}}}}"""

/** A slider from 0 to [max] that starts at 0. */
private fun coarse(
    max: Int,
    step: Int,
    label: String = "n",
) = """{"name":"coarse","summary":"","inputs":[{"name":"n","type":"int","required":false,"default":0}],
    "ui":{"fields":{"n":{"label":"$label","widget":"slider","min":0,"max":$max,"step":$step}}}}"""

class CommandFormTest {
    private fun image(test: SceneUi.(FakeServer) -> Unit) =
        formScreen(IMAGE) { server, _ ->
            click(TITLE)
            test(server)
        }

    // AC13, R15, R16. Bug caught: a title, button, label or help text is not used, or a message names the input.
    @Test
    fun theSectionsTextsAreShownAndUsedInMessages() =
        image { server ->
            // the sidebar and the heading
            assertEquals(2, nodes(TITLE).size, "$texts")
            assertTrue(texts.containsAll(listOf("Prompt *", "What to draw", "Generate")), "$texts")
            assertTrue("image" !in texts && "p image" !in texts && "Run" !in texts, "$texts")
            assertTrue(node("What to draw").boundsInRoot.top >= field("Prompt *").boundsInRoot.bottom)
            click("Generate")
            assertTrue("Prompt is required" in texts, "$texts")
            assertEquals(emptyList(), server.runs)
        }

    // AC14, AC17, R17, R19. Bug caught: a group is open at first or above the other fields, a bad value in a closed
    // group stays hidden, or the run is started.
    @Test
    fun aGroupIsClosedAtFirstAndOpensForAWrongValue() =
        image { server ->
            assertTrue("Steps" !in texts && "Seed" !in texts, "$texts")
            assertTrue(node("Advanced").boundsInRoot.top > node("Mode").boundsInRoot.bottom)
            click("Advanced")
            type(field("Prompt *"), "a cat")
            type(field("Steps"), "99")
            click("Advanced")
            assertTrue("Steps" !in texts, "$texts")
            click("Generate")
            assertTrue(texts.containsAll(listOf("Steps", "Steps must be from 1 to 50")), "$texts")
            assertEquals(emptyList(), server.runs)
        }

    // AC15, R18, NFR6. Bug caught: the slider starts elsewhere or an arrow moves it by another amount, its value is sent
    // as text, or a line break is lost.
    @Test
    fun aSliderMovesOneStepByKeyAndALineBreakReachesThePlugin() =
        image { server ->
            type(field("Prompt *"), "a")
            click(field("Prompt *"))
            press(Key.MoveEnd)
            press(Key.Enter)
            val slider = sliders.single()
            assertEquals("Width: 512", slider.spoken)
            val info = slider.config[SemanticsProperties.ProgressBarRangeInfo]
            assertEquals(Pair(512f, 256f..2048f), Pair(info.current, info.range))
            tabTo("the slider") { SemanticsActions.SetProgress in it.config }
            press(Key.DirectionRight)
            assertEquals("Width: 528", sliders.single().spoken)
            assertTrue("528" in texts)
            press(Key.DirectionLeft)
            press(Key.DirectionLeft)
            assertEquals("Width: 496", sliders.single().spoken)
            press(Key.DirectionUp)
            press(Key.DirectionUp)
            click("Generate")
            assertEquals(JsonPrimitive(528), server.runs.single()["width"])
            assertEquals(JsonPrimitive("a\n"), server.runs.single()["prompt"])
        }

    // R18. Bug caught: a slider that is dragged gives a value between two steps, or cannot reach its ends.
    @Test
    fun aSliderThatIsDraggedStaysOnItsSteps() =
        image {
            slide(sliders.single(), 0.1f)
            // 256 + 11 * 16, the step next to a tenth of the way
            assertEquals("Width: 432", sliders.single().spoken)
            slide(sliders.single(), 1f)
            assertEquals("Width: 2048", sliders.single().spoken)
            slide(sliders.single(), 0f)
            assertEquals("Width: 256", sliders.single().spoken)
        }

    // R18. Bug caught: a max between two steps is reached only at the very end of the track, or an off-grid value is given.
    @Test
    fun aMaxBetweenTwoStepsIsReachedByDraggingAndByKeyboard() =
        formScreen(coarse(max = 10, step = 4)) { _, _ ->
            click("coarse")
            slide(sliders.single(), 0.95f)
            assertEquals("n: 10", sliders.single().spoken)
            slide(sliders.single(), 0.85f)
            assertEquals("n: 8", sliders.single().spoken)
            val track = sliders.single().boundsInRoot
            drag(track.center, track.centerRight - Offset(track.width * 0.05f, 0f))
            assertEquals("n: 10", sliders.single().spoken)
            tabTo("the slider") { SemanticsActions.SetProgress in it.config }
            press(Key.DirectionLeft)
            assertEquals("n: 8", sliders.single().spoken)
            press(Key.DirectionRight)
            assertEquals("n: 10", sliders.single().spoken)
        }

    // R18, NFR6. Bug caught: a page is less than half a step, so that the slider snaps back and the key does nothing.
    @Test
    fun aPageMovesACoarseSliderByAStepAndAFineOneByATenth() {
        formScreen(coarse(max = 100, step = 40)) { _, _ ->
            click("coarse")
            tabTo("the slider") { SemanticsActions.SetProgress in it.config }
            val seen = mutableListOf<String>()
            for (key in List(4) { Key.PageDown } + List(4) { Key.PageUp }) {
                press(key)
                seen += sliders.single().spoken.orEmpty()
            }
            assertEquals(listOf(40, 80, 100, 100, 80, 40, 0, 0).map { "n: $it" }, seen)
        }
        image {
            tabTo("the slider") { SemanticsActions.SetProgress in it.config }
            press(Key.PageDown)
            // a tenth of the way is 11 whole steps
            assertEquals("Width: 688", sliders.single().spoken)
        }
    }

    // R18. Bug caught: a long label takes the whole row, and the number beside it has no room.
    @Test
    fun aLongLabelLeavesRoomForTheNumber() {
        val label = "How many of them to make in one go, all of them side by side"
        formScreen(coarse(max = 100, step = 40, label = label), width = 500) { _, _ ->
            click("coarse")
            assertTrue(node("0").isWhole, "${node("0").boundsInRoot}")
            assertTrue(node(label).isWhole && node(label).boundsInRoot.right <= node("0").boundsInRoot.left)
        }
    }

    // R17, R19. Bug caught: the group that a refusal opens pushes the message and the button out of sight.
    @Test
    fun aRefusalAndTheButtonStayInSightInASmallWindow() {
        for (withRun in listOf(false, true)) {
            formScreen(IMAGE, width = 800, height = 600) { server, client ->
                click(TITLE)
                click("Advanced")
                type(field("Prompt *"), "a cat")
                type(field("Steps"), "99")
                click("Advanced")
                if (withRun) {
                    val run = runBlocking { client.run("p", "image", null) }
                    server.push("""{"type":"done","run":"$run","code":0}""")
                    frames()
                }
                click("Generate")
                assertTrue("Steps" in texts, "$texts")
                for (text in listOf("Steps must be from 1 to 50", "Generate")) {
                    assertTrue(node(text).isWhole, "$text, with a run: $withRun: ${node(text).boundsInRoot}")
                }
            }
        }
    }

    // R19, R24. Bug caught: a limit above 32 bits is cut, so that a valid seed is refused or an invalid one sent.
    @Test
    fun aSeedOfTheWhole32BitsIsSentAndOneMoreIsRefused() =
        image { server ->
            type(field("Prompt *"), "a")
            click("Advanced")
            type(field("Seed"), "4294967296")
            click("Generate")
            assertTrue("Seed must be from 0 to 4294967295" in texts, "$texts")
            type(field("Seed"), "4294967295")
            click("Generate")
            assertEquals(JsonPrimitive(4294967295), server.runs.single()["seed"])
        }

    // R18. Bug caught: the value goes through a Float and large integers are rounded, or the whole range of a Long overflows.
    @Test
    fun aSliderKeepsLargeIntegersExact() {
        val command =
            """{"name":"big","summary":"","inputs":[{"name":"n","type":"int","required":false,"default":9007199254740993}],
                "ui":{"fields":{"n":{"widget":"slider","min":-9223372036854775808,"max":9223372036854775807}}}}"""
        formScreen(command) { server, _ ->
            click("big")
            tabTo("the slider") { SemanticsActions.SetProgress in it.config }
            press(Key.DirectionRight)
            click("Run")
            assertEquals(JsonPrimitive(9007199254740994), server.runs.single()["n"])
            slide(sliders.single(), 1f)
            assertEquals("n: 9223372036854775807", sliders.single().spoken)
        }
    }

    // AC16, R18, NFR6. Bug caught: "Default" is missing, not first or sent, or a choice cannot be made by keyboard.
    @Test
    fun anOptionalChoiceStartsOnDefaultAndIsThenNotSent() =
        image { server ->
            type(field("Prompt *"), "a")
            assertTrue(node("Default").isSelected)
            assertEquals(Role.RadioButton, node("Default").config.getOrNull(SemanticsProperties.Role))
            assertTrue(node("Default").boundsInRoot.top < node("fast").boundsInRoot.top)
            click("Generate")
            assertTrue("mode" !in server.runs.single())
        }

    // R18, NFR6. Bug caught: a choice cannot be reached or made by keyboard.
    @Test
    fun aChoiceIsMadeByKeyboard() =
        image { server ->
            type(field("Prompt *"), "a")
            tabTo("fine") { it.shows("fine") }
            press(Key.Spacebar)
            assertTrue(node("fine").isSelected && !node("Default").isSelected)
            click("Generate")
            assertEquals(JsonPrimitive("fine"), server.runs.single()["mode"])
        }

    // R18. Bug caught: a plugin's own "Default" looks the same as leaving the input unset, or is not sent.
    @Test
    fun aChoiceNamedDefaultIsToldFromLeavingItUnset() {
        for (more in listOf("", ""","c1","c2","c3","c4","c5","c6"""")) {
            val command =
                """{"name":"named","summary":"","inputs":[{"name":"mode","type":"string","required":false,"default":null}],
                    "ui":{"fields":{"mode":{"widget":"choice","choices":["Default"$more]}}}}"""
            formScreen(command) { server, _ ->
                click("named")
                click("Default (not set)")
                click(nodes("Default").single())
                click("Run")
                assertEquals(JsonPrimitive("Default"), server.runs.single()["mode"])
            }
        }
    }

    // R18, NFR6. Bug caught: a long list of choices fills the form, hides its label or value, or cannot be used by keyboard.
    @Test
    fun manyChoicesAreAMenuThatTheKeyboardUses() {
        val command =
            """{"name":"many","summary":"","inputs":[{"name":"size","type":"string","required":true,"default":null}],
                "ui":{"fields":{"size":{"label":"Size","widget":"choice","choices":["a1","a2","a3","a4","a5","a6","a7"]}}}}"""
        formScreen(command) { server, _ ->
            click("many")
            assertTrue("a2" !in texts && "Default" !in texts, "$texts")
            click("Run")
            assertTrue("Size is required" in texts, "$texts")
            tabTo("the menu") { it.spoken == "Size *: Choose" }
            press(Key.Enter)
            tabTo("a2") { it.shows("a2") }
            press(Key.Enter)
            assertTrue("a3" !in texts, "$texts")
            assertEquals("Size *: a2", nodes("a2").single().spoken)
            click("Run")
            assertEquals(JsonPrimitive("a2"), server.runs.single()["size"])
        }
    }

    // NFR6. Bug caught: Tab types a tab into a box of several lines, and the keyboard is stuck in it.
    @Test
    fun tabAndShiftTabLeaveABoxOfSeveralLines() {
        val list = """{"name":"join","summary":"","inputs":[{"name":"files","type":"list","required":false,"default":null}]}"""
        for ((command, title, box) in listOf(Triple(IMAGE, TITLE, "Prompt *"), Triple(list, "join", "files (one per line)"))) {
            formScreen(command) { _, _ ->
                click(title)
                click(field(box))
                press(Key.Tab)
                assertEquals("", field(box).typed)
                assertTrue(focused?.shows(box) != true, "still in $box")
                press(Key.Tab, shift = true)
                assertTrue(focused?.shows(box) == true, "not back in $box")
                press(Key.Tab, shift = true)
                assertTrue(focused?.shows(box) != true, "Shift+Tab stayed in $box")
                assertEquals("", field(box).typed)
            }
        }
    }

    // NFR6. Bug caught: a group can only be opened with the pointer, or does not say whether it is open.
    @Test
    fun aGroupIsOpenedByKeyboardAndSaysItsState() =
        image {
            assertTrue(SemanticsActions.Expand in node("Advanced").config)
            assertEquals("Advanced, collapsed", node("Advanced").spoken)
            tabTo("Advanced") { it.shows("Advanced") }
            press(Key.Enter)
            assertTrue("Seed" in texts, "$texts")
            assertTrue(SemanticsActions.Collapse in node("Advanced").config)
            assertEquals("Advanced, expanded", node("Advanced").spoken)
        }
}
