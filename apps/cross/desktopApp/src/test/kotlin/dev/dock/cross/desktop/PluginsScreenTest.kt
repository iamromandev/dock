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
}
