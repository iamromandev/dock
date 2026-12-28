package dev.dock.cross.desktop

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.platform.LocalClipboard
import dev.dock.cross.DockClient
import dev.dock.cross.MacSession
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** The plugins screen on a [FakeServer] that offers the plugin `p` with [commands]. */
internal fun formScreen(
    vararg commands: String,
    width: Int = 900,
    height: Int = 700,
    pickFiles: Boolean = false,
    allowInstall: Boolean = false,
    chooseFiles: ChooseFiles = { _, _, _ -> error("no dialog in a test") },
    // never the clipboard of the machine
    clipboard: FakeClipboard = FakeClipboard(),
    test: SceneUi.(FakeServer, DockClient) -> Unit,
) {
    val server = FakeServer(pickFiles, allowInstall)
    val scope = CoroutineScope(Dispatchers.Unconfined)
    val client = DockClient(server, scope)
    try {
        runBlocking { client.connect("127.0.0.1", 1, "t") }
        server.push("""{"type":"plugins","id":"L","plugins":[{"id":"p","commands":[${commands.joinToString()}]}]}""")
        val mac = MacSession(client, scope, { 0L }) { null }
        SceneUi(width, height) {
            val state by client.state.collectAsState()
            CompositionLocalProvider(LocalClipboard provides clipboard) {
                PluginsScreen(client, state, mac, scope, chooseFiles = chooseFiles)
            }
        }.use { it.test(server, client) }
    } finally {
        scope.cancel()
    }
}

/** Every message of this [type] that was sent. */
fun FakeServer.messages(type: String): List<JsonObject> =
    sent.map { Json.parseToJsonElement(it).jsonObject }.filter { it["type"]?.jsonPrimitive?.content == type }

/** Every `run` message that was sent. */
val FakeServer.runMessages: List<JsonObject> get() = messages("run")

/** The `inputs` of every run that was asked for. */
val FakeServer.runs: List<JsonObject>
    get() = runMessages.map { it["inputs"]!!.jsonObject }
