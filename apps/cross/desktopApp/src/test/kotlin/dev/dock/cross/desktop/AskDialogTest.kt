package dev.dock.cross.desktop

import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import dev.dock.cross.DockClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

private const val START = """{"prompt":"Press Enter","kind":"button","label":"Start","message":"Record with Studio Mic?"}"""
private const val DELETE = """{"prompt":"Delete 2 recordings? [y/N] ","kind":"confirm"}"""

class AskDialogTest {
    private val server = FakeServer()
    private val scope = CoroutineScope(Dispatchers.Unconfined)
    private val client = DockClient(server, scope)

    @AfterTest
    fun end() = scope.cancel()

    private val answers get() = server.messages("answer").map { it["result"].toString() }

    private fun SceneUi.ask(
        id: Int,
        params: String,
    ) {
        val run = server.runMessages.last()["id"]
        server.push("""{"type":"ask","run":$run,"ask":$id,"method":"prompt_user","params":$params}""")
        frames()
    }

    private fun dialog(test: SceneUi.() -> Unit) {
        runBlocking {
            client.connect("127.0.0.1", 1, "t")
            client.run("p", "c", null)
        }
        SceneUi {
            val state by client.state.collectAsState()
            val run = state.run
            run?.ask?.let { AskDialog(it, client, scope, run.id) }
        }.use(test)
    }

    // R25, NFR5. Bug caught: a text box in place of the button, or the second click of a double click on what started the
    // run lands on the button that has just appeared under it and starts the microphone.
    @Test
    fun aButtonQuestionIsAnsweredOnlyByAClickThatComesAfterIt() =
        dialog {
            ask(1, START)
            assertTrue("Record with Studio Mic?" in texts && "Press Enter" !in texts, "$texts")
            assertEquals(emptyList(), fields)
            click("Start")
            assertEquals(emptyList(), answers)
            settle()
            click("Start")
            assertEquals(listOf("""{"text":""}"""), answers)
        }

    // NFR5. Bug caught: Start has the focus, or an Enter that was held from before the dialog presses it.
    @Test
    fun enterOnAFreshButtonQuestionCancelsAndAHeldOneDoesNothing() =
        dialog {
            key(Key.Enter, KeyEventType.KeyDown)
            ask(1, START)
            assertTrue(isFocused("Cancel"), "$texts")
            key(Key.Enter, KeyEventType.KeyUp)
            assertEquals(emptyList(), server.messages("cancel"))
            press(Key.Enter)
            assertEquals(1, server.messages("cancel").size)
            assertEquals(emptyList(), answers)
        }

    // AC26 app side. Bug caught: a yes or no question shows a text box, Yes and No are swapped, or a double click on Yes
    // also answers the next question.
    @Test
    fun aConfirmQuestionHasYesAndNo() =
        dialog {
            ask(1, DELETE)
            assertEquals(emptyList(), fields)
            assertTrue(isFocused("No"), "$texts")
            settle()
            val yes = node("Yes").boundsInRoot.center
            click(yes)
            ask(2, DELETE)
            click(yes)
            settle()
            click("No")
            assertEquals(listOf("""{"text":"y"}""", """{"text":"n"}"""), answers)
        }
}
