package dev.dock.cross.desktop

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.platform.LocalClipboard
import dev.dock.cross.DockClient
import dev.dock.cross.ListSessions
import dev.dock.cross.MacSession
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonPrimitive

internal const val RADIO_SCREEN = """{"title":"Radio","screen":"list","command":"radio","start":{"action":"now"},
  "tables":{"stations":["Id","Station","Country"],"favorites":["Name","Station"],"now":["Station"],"genres":["Name"]},
  "search":{"label":"Search stations","run":{"action":"search","target":"{text}","country":"{country}","tag":"{genre}"}},
  "filters":{"country":{"label":"Country"},
    "genre":{"label":"Genre","suggest":{"table":"genres","column":"Name","run":{"action":"channels","target":"genres"}}}},
  "tabs":[
    {"title":"Stations","table":"stations","line":"{Station}","detail":"{Country}","hint":"Search for a station to start.",
     "empty":"No stations found.","click":{"run":{"action":"play","station":"{Id}"}},
     "buttons":[{"label":"Save","run":{"action":"fav","target":"add","name":"{Station}","station":"{Id}"}}]},
    {"title":"Favorites","table":"favorites","line":"{Name}","detail":"{Station}","hint":"Loading.","empty":"No favorites yet.",
     "open_run":{"action":"fav","target":"list"},"click":{"run":{"action":"play","target":"{Name}"}}}],
  "status":{"table":"now","line":"{Station}","empty":"Nothing is playing","button":{"label":"Stop","run":{"action":"stop"}}}}"""

private const val FIND_SCREEN = """{"title":"Find","screen":"list","command":"find",
  "tables":{"passages":["Path","Place","Text"]},
  "search":{"label":"Query","run":{"query":"{text}"}},
  "tabs":[{"title":"Passages","table":"passages","line":"{Path}","detail":"{Text}","click":{"open":"Path"}}]}"""

private const val RECORD_SCREEN = """{"title":"Record","screen":"list","command":"record","start":{"action":"mics"},
  "tables":{"mics":["Id","Name"],"kept":["Started","Length"]},
  "tabs":[
    {"title":"Microphones","table":"mics","line":"{Name}","open_run":{"action":"mics"},
     "buttons":[{"label":"Record","run":{"device":"{Id}"}}]},
    {"title":"Interrupted","table":"kept","line":"{Started}","detail":"{Length}","open_run":{"action":"kept"},
     "actions":[{"label":"Save all","run":{"action":"recover"}},{"label":"Delete all","run":{"action":"discard"}}]}]}"""

internal const val STATION_ROWS =
    """{"id":"stations","columns":["Id","Station","Country"],"rows":[["u1","Smooth Jazz Lounge","UK"],["u2","Radio Swiss Jazz","CH"]]}"""

private fun inputs(vararg names: String) = names.joinToString { """{"name":"$it","type":"string","required":false,"default":null}""" }

private fun listPlugin(
    id: String,
    screen: String,
    inputs: String,
    more: String = "",
) = """{"id":"$id","version":"0.2.0","app":$screen,"commands":[{"name":"$id","summary":"","inputs":[$inputs]}]$more}"""

/** The button of the list screen; the field above the plugin list shows the same word. */
internal val SceneUi.searchButton get() = nodes("Search").single { !it.isSearch }

/** The plugins screen on a [FakeServer] with `radio`, `find` and `record`, which have list screens, and a plain `image`. */
internal class ListServer(
    allowInstall: Boolean = false,
) {
    val server = FakeServer(allowInstall = allowInstall)
    val scope = CoroutineScope(Dispatchers.Unconfined)
    val client = DockClient(server, scope)
    var now = 0L
    val sessions by lazy { ListSessions(client, scope) { now } }
    val opened = mutableListOf<Pair<String, String>>()

    /** What opening a file says, as for one that is gone. */
    var openMessage: String? = null
    private val clipboard = FakeClipboard()

    private val actions =
        object : FileActions {
            override val revealLabel = "Show in Finder"

            override suspend fun open(path: String): String? {
                opened += "open" to path
                return openMessage
            }

            override suspend fun reveal(path: String): String? {
                opened += "reveal" to path
                return null
            }
        }

    /** [radio] is more of the `radio` entry, such as its program. */
    fun plugins(
        radio: String = "",
        radioScreen: String = RADIO_SCREEN,
    ) {
        val all =
            listOf(
                listPlugin("radio", radioScreen, inputs("action", "target", "tag", "country", "name", "station"), radio),
                listPlugin("find", FIND_SCREEN, inputs("query")),
                listPlugin("record", RECORD_SCREEN, inputs("action", "device")),
                """{"id":"image","version":"1.0.0","commands":[{"name":"image","summary":"","inputs":[${inputs("prompt")}]}]}""",
            )
        server.push("""{"type":"plugins","id":"L","plugins":[${all.joinToString()}]}""".replace("\n", " "))
    }

    fun screen(
        width: Int = 900,
        height: Int = 700,
        radio: String = "",
        radioScreen: String = RADIO_SCREEN,
        test: SceneUi.() -> Unit,
    ) {
        try {
            runBlocking { client.connect("127.0.0.1", 1, "t") }
            plugins(radio, radioScreen)
            val mac = MacSession(client, scope, { 0L }) { null }
            SceneUi(width, height) {
                val state by client.state.collectAsState()
                CompositionLocalProvider(LocalClipboard provides clipboard) {
                    PluginsScreen(client, state, mac, scope, ResultTools(actions = actions), sessions = sessions)
                }
            }.use(test)
        } finally {
            scope.cancel()
        }
    }

    /** The inputs of every run so far, as JSON. */
    val runs get() = server.runs.map { it.toString() }
    val runCount get() = server.runMessages.size
    val answers get() = server.messages("answer").map { it["result"].toString() }
    val cancels get() = server.messages("cancel").size
    val last get() =
        server.runMessages
            .last()["id"]!!
            .jsonPrimitive.content

    fun SceneUi.ui(
        method: String,
        params: String,
        run: String = last,
    ) {
        server.push("""{"type":"ui","run":"$run","method":"$method","params":${params.replace("\n", " ")}}""")
        frames()
    }

    fun SceneUi.log(
        level: String,
        message: String,
    ) = ui("log", """{"level":"$level","message":${JsonPrimitive(message)}}""")

    fun SceneUi.ask(
        id: Int,
        params: String,
    ) {
        server.push("""{"type":"ask","run":"$last","ask":$id,"method":"prompt_user","params":$params}""")
        frames()
    }

    fun SceneUi.done(
        code: Int = 0,
        more: String = "",
        run: String = last,
    ) {
        server.push("""{"type":"done","run":"$run","code":$code$more}""")
        frames()
    }

    /** Radio in sight with its start run over. */
    fun SceneUi.openRadio() {
        click("Radio")
        done()
    }

    /** A search that has ended with these rows. */
    fun SceneUi.found(rows: String = STATION_ROWS) {
        type(field("Search stations"), "jazz")
        click(searchButton)
        ui("rows", rows)
        done()
    }

    /** Record on the one microphone, up to the run that was asked for. */
    fun SceneUi.pressRecord() {
        click("Record")
        ui("rows", """{"id":"mics","columns":["Id","Name"],"rows":[["m1","Studio Mic"]]}""")
        done()
        click(described("Record, Studio Mic"))
    }
}
