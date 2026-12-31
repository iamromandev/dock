package dev.dock.cross.desktop

import androidx.compose.ui.geometry.Offset
import kotlinx.coroutines.runBlocking
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

private const val PLAIN = """{"name":"make","summary":"does it","inputs":[
    {"name":"url","type":"string","required":true,"default":null},
    {"name":"retries","type":"int","required":false,"default":3}]}"""

class PluginsScreenTest {
    // AC18, R20, NFR5. Bug caught: a command without a section looks or behaves other than before.
    @Test
    fun aCommandWithoutASectionHasThePlainForm() =
        formScreen(PLAIN) { server, _ ->
            click("make")
            assertTrue(texts.containsAll(listOf("p make", "url *", "retries", "Run")), "$texts")
            assertEquals(listOf("", "3"), fields.map { it.typed })
            assertEquals(emptyList(), sliders)
            click("Run")
            assertTrue("url is required" in texts, "$texts")
            assertEquals(emptyList(), server.runs)
        }

    // AC18, R20. Bug caught: the mac plugin gets a form, with or without a section, instead of its screen.
    @Test
    fun theMacPluginKeepsItsOwnScreen() =
        formScreen { server, _ ->
            server.push(
                """{"type":"plugins","id":"L","plugins":[{"id":"dev.dock.mac","commands":[
                    {"name":"mac","summary":"","inputs":[],"ui":{"title":"Clean","submit":"Sweep"}}]}]}""",
            )
            frames()
            click("Clean")
            assertTrue("Sweep" !in texts && "dev.dock.mac mac" !in texts, "$texts")
        }

    // R17. Bug caught: with a run below, open groups push fields or the button where nothing scrolls to.
    @Test
    fun allOfATallFormIsReachedByScrollingWhileARunIsShown() {
        val names = (1..20).map { "f$it" }
        val inputs = names.joinToString { """{"name":"$it","type":"string","required":false,"default":null}""" }
        val grouped = names.joinToString { """"$it":{"group":"More"}""" }
        formScreen("""{"name":"tall","summary":"","inputs":[$inputs],"ui":{"submit":"Go","fields":{$grouped}}}""") { _, client ->
            click("tall")
            runBlocking { client.run("p", "tall", null) }
            frames()
            click("More")
            repeat(5) { scroll(Offset(600f, 200f), 100f) }
            assertTrue(node("Go").boundsInRoot.height > 0f && field("f20").boundsInRoot.height > 0f)
            assertTrue(node("Go").boundsInRoot.bottom <= node("Cancel run").boundsInRoot.top)
        }
    }

    // AC8, R9, R20. Bug caught: the list screen replaces the wrong forms, or starts anew, at its top, after a look at
    // another plugin.
    @Test
    fun aListScreenIsAsItWasAfterALookAtAnotherPlugin() =
        with(ListServer()) {
            screen {
                openRadio()
                val rows = (1..100).joinToString { """["Favorite $it","Station $it"]""" }
                type(field("Search stations"), "half typed")
                click("Favorites")
                ui("rows", """{"id":"favorites","columns":["Name","Station"],"rows":[$rows]}""")
                done()
                scroll(node("Favorite 1").boundsInRoot.center, 8f)
                val top = texts.first { it.startsWith("Favorite ") }
                assertTrue(top != "Favorite 1", "$texts")
                click("image")
                assertTrue("prompt" in texts && "Favorites" !in texts, "$texts")
                click("Radio")
                done()
                assertTrue(node("Favorites").isSelected)
                assertEquals("half typed", field("Search stations").typed)
                assertEquals(top, texts.first { it.startsWith("Favorite ") })
            }
        }

    // AC9, R10. Bug caught: the screen's run starts next to another one, or after the user has left the screen.
    @Test
    fun aRunThatWaitsIsNotStartedOnceItsScreenIsLeft() =
        with(ListServer()) {
            screen {
                runBlocking { client.run("image", "image", null) }
                frames()
                click("Radio")
                click("image")
                done()
                assertEquals(1, runCount)
                click("Radio")
                assertEquals("""{"action":"now"}""", server.runMessages.last()["inputs"].toString())
            }
        }

    // AC24, R27. Bug caught: a recording cannot be seen or stopped from another plugin, or the way back leads elsewhere.
    @Test
    fun aRunningClockShowsABannerElsewhereThatLeadsBack() =
        with(ListServer()) {
            screen {
                pressRecord()
                ask(1, """{"prompt":"p","kind":"button","label":"Stop","elapsed":0}""")
                assertTrue("Record is still running." !in texts, "$texts")
                click("image")
                // its Cancel asks first, on its own screen
                assertTrue("Record is still running." in texts && "Cancel" !in texts, "$texts")
                click("Go to Record")
                assertTrue("0:00" in texts && "Record is still running." !in texts, "$texts")
            }
        }

    // R25, NFR5. Bug caught: the start question of a screen that was left is never shown, so that the run hangs.
    @Test
    fun theStartQuestionIsShownAlsoWhenItsScreenWasLeft() =
        with(ListServer()) {
            screen {
                pressRecord()
                click("image")
                ask(1, """{"prompt":"p","kind":"button","label":"Start","message":"Record with Studio Mic?"}""")
                assertTrue("Record with Studio Mic?" in texts, "$texts")
                assertEquals(emptyList(), answers)
            }
        }

    // R27. Bug caught: a run of a screen that was left cannot be seen or cancelled from a form or another list screen,
    // and what the host says about it is lost.
    @Test
    fun aRunOfAScreenThatWasLeftCanBeFoundAndCancelled() =
        with(ListServer()) {
            screen {
                openRadio()
                found()
                click(described("Smooth Jazz Lounge"))
                ui("warn", """{"message":"Preparing radio"}""")
                for (other in listOf("image", "Find")) {
                    click(other)
                    assertTrue("Radio is still running." in texts && "Preparing radio" in texts, "$texts")
                }
                click("Cancel")
                assertEquals(1, cancels)
                click("Go to Radio")
                assertTrue("Radio is still running." !in texts, "$texts")
            }
        }

    // R26. Bug caught: a change question takes Stop away, so that a recording cannot be saved while it is open.
    @Test
    fun aChangeQuestionLeavesTheClockInSight() =
        with(ListServer(allowInstall = true)) {
            screen {
                pressRecord()
                ask(1, """{"prompt":"p","kind":"button","label":"Stop","elapsed":0}""")
                click("Manage")
                click("Remove")
                assertTrue("Remove record 0.2.0?" in texts, "$texts")
                settle()
                click("Stop")
                assertEquals(listOf("""{"text":""}"""), answers)
            }
        }
}
