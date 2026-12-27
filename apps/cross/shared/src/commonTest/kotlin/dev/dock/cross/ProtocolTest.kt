package dev.dock.cross

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs

class ProtocolTest {
    // Bug caught: a field renamed or misread (e.g. `ask` as string, `default` dropped) in any server frame.
    @Test
    fun decodesEveryServerFrameShapeFromTheDoc() {
        assertEquals(ServerFrame.Welcome(2, "0.1.0"), Protocol.decode("""{"type":"welcome","version":2,"server":"0.1.0"}"""))

        val plugins =
            Protocol.decode(
                """{"type":"plugins","id":"L1","plugins":[{"id":"dev.dock.probe","commands":[
                |{"name":"code","summary":"s","inputs":null},
                |{"name":"exitcode","summary":"e","inputs":[{"name":"code","type":"int","required":true,"default":null}]},
                |{"name":"fetch","summary":"f","inputs":[{"name":"retries","type":"int","required":false,"default":3}]}]}]}
                """.trimMargin(),
            )
        assertIs<ServerFrame.Plugins>(plugins)
        val cmds = plugins.plugins.single().commands
        assertEquals(null, cmds[0].inputs)
        assertEquals(InputInfo("code", "int", true, null), cmds[1].inputs!!.single())
        assertEquals(
            3,
            cmds[2]
                .inputs!!
                .single()
                .default!!
                .jsonPrimitive.int,
        )

        assertEquals(
            ServerFrame.Ui("r1", "output", buildJsonObject { put("text", "hi") }),
            Protocol.decode("""{"type":"ui","run":"r1","method":"output","params":{"text":"hi"}}"""),
        )
        assertEquals(
            ServerFrame.Ask("r1", 7, "prompt_user", buildJsonObject { put("prompt", "Name?") }),
            Protocol.decode("""{"type":"ask","run":"r1","ask":7,"method":"prompt_user","params":{"prompt":"Name?"}}"""),
        )
        assertEquals(ServerFrame.Done("r1", 130, null), Protocol.decode("""{"type":"done","run":"r1","code":130}"""))
        assertEquals(ServerFrame.Done("r1", 1, "boom"), Protocol.decode("""{"type":"done","run":"r1","code":1,"error":"boom"}"""))
        assertEquals(
            ServerFrame.Error("r2", "busy", "m"),
            Protocol.decode("""{"type":"error","id":"r2","code":"busy","message":"m"}"""),
        )
        assertEquals(ServerFrame.Error(null, "auth", "m"), Protocol.decode("""{"type":"error","code":"auth","message":"m"}"""))
    }

    // AC3, AC4, NFR5. Bug caught: files are not read, or a bad entry turns `done` into Unknown and the run never ends.
    @Test
    fun doneKeepsItsResultFilesAndDropsWhatIsMalformed() {
        fun done(rest: String) = Protocol.decode("""{"type":"done","run":"r1","code":0$rest}""")
        val good = """{"path":"/o/a.png","size":5000000000}"""
        val file = ResultFile("/o/a.png", 5_000_000_000)
        assertEquals(ServerFrame.Done("r1", 0, null, listOf(file), true), done(""","files":[$good],"more":true"""))
        assertEquals(
            ServerFrame.Done("r1", 0, null, listOf(file)),
            done(""","files":[1,null,{"path":7,"size":1},{"path":"/o/b"},{"path":"/o/b","size":"1"},{"size":1},$good]"""),
        )
        for (rest in listOf("", ""","files":{}""", ""","files":"x","more":"yes"""", ""","files":null,"more":{}""")) {
            assertEquals(ServerFrame.Done("r1", 0, null), done(rest), rest)
        }
    }

    // Bug caught: the whole path is shown as the name, or a Windows path is not split.
    @Test
    fun aResultFileIsNamedByTheLastPartOfItsPath() {
        for (path in listOf("/o/sub/a.png", """C:\o\a.png""", "a.png")) assertEquals("a.png", ResultFile(path, 1).name, path)
    }

    // AC5, R1, R6. Bug caught: a new field is not read, an old server's list shows "null", or a field of a wrong type costs
    // the whole list.
    @Test
    fun versionDescriptionAndKeywordsAreReadWhereTheyAreWellFormed() {
        fun plugin(
            plugin: String,
            command: String,
        ): PluginInfo {
            val frame =
                Protocol.decode(
                    """{"type":"plugins","plugins":[{"id":"p"$plugin,"commands":[{"name":"c","inputs":null$command}]}]}""",
                )
            return assertIs<ServerFrame.Plugins>(frame).plugins.single()
        }
        val full = plugin(""","version":"0.2.4","description":"d"""", ""","keywords":["mp3","wav"]""")
        assertEquals(Triple("0.2.4", "d", listOf("mp3", "wav")), Triple(full.version, full.description, full.commands[0].keywords))
        for ((of, command) in listOf(
            "" to "",
            ""","version":null,"description":null""" to ""","keywords":null""",
            ""","version":3,"description":["d"]""" to ""","keywords":"mp3"""",
            ""","version":{},"description":{}""" to ""","keywords":{}""",
        )) {
            val bare = plugin(of, command)
            assertEquals(Triple(null, "", emptyList<String>()), Triple(bare.version, bare.description, bare.commands[0].keywords), of)
        }
        assertEquals(listOf("a"), plugin("", ""","keywords":[1,"a",null,{}]""").commands[0].keywords)
    }

    // AC10, R15, R18. Bug caught: a key of the `ui` section is misread or dropped, or a large number is rounded.
    @Test
    fun aCommandsUiSectionIsDecoded() {
        val width =
            """{"label":"W","help":"h","group":"G","widget":"slider",""" +
                """"min":-9223372036854775808,"max":9223372036854775807,"step":16}"""
        val ui =
            commandsOf("""{"name":"c","inputs":[],"ui":{"title":"T","submit":"S","fields":{"width":$width,"m":{"choices":["a","b"]}}}}""")
        assertEquals(
            CommandUi(
                "T",
                "S",
                mapOf(
                    "width" to FieldUi("W", "h", "G", "slider", Long.MIN_VALUE, Long.MAX_VALUE, 16),
                    "m" to FieldUi(choices = listOf("a", "b")),
                ),
            ),
            ui.single().ui,
        )
        assertEquals(null, commandsOf("""{"name":"c","inputs":null}""").single().ui)
    }

    // NFR5. Bug caught: one wrong part of a `ui` section costs the whole plugin list.
    @Test
    fun aWrongPartOfAUiSectionIsDroppedAndTheRestKept() {
        for (wrong in listOf("\"x\"", "[]", "null", "3")) assertEquals(null, commandsOf("""{"name":"c","ui":$wrong}""").single().ui, wrong)
        assertEquals(CommandUi(null, null, emptyMap()), commandsOf("""{"name":"c","ui":{"title":3,"submit":{},"fields":[]}}""").single().ui)
        val bad = """{"label":["x"],"help":1,"group":"","widget":{},"min":"1","max":1.5,"step":99999999999999999999,"choices":["a",2]}"""
        val blank = """{"label":"C","help":"  ","choices":["a"," "]}"""
        assertEquals(
            mapOf("a" to FieldUi(), "c" to FieldUi(label = "C")),
            commandsOf("""{"name":"c","ui":{"fields":{"a":$bad,"b":7,"c":$blank}}}""").single().ui!!.fields,
        )
    }

    private fun commandsOf(command: String): List<CommandInfo> {
        val frame = Protocol.decode("""{"type":"plugins","plugins":[{"id":"p","commands":[$command]}]}""")
        return assertIs<ServerFrame.Plugins>(frame).plugins.single().commands
    }

    // Bug caught: a malformed or future frame throws and kills the receive loop.
    @Test
    fun badOrUnknownInputIsUnknownAndNeverThrows() {
        for (text in listOf("not json", "[]", """{"type":"nope"}""", """{"type":"done"}""", """{"type":"ui","run":"r"}""", "")) {
            assertEquals(ServerFrame.Unknown(text), Protocol.decode(text), text)
        }
    }

    // Bug caught: a client frame with a wrong field name or version is rejected by the server.
    @Test
    fun clientFramesCarryTheDocumentedFields() {
        fun obj(s: String): JsonObject =
            kotlinx.serialization.json.Json
                .parseToJsonElement(s)
                .jsonObject

        assertEquals(obj("""{"type":"hello","version":2,"token":"t"}"""), obj(ClientFrame.hello("t")))
        assertEquals(obj("""{"type":"list","id":"L1"}"""), obj(ClientFrame.list("L1")))
        assertEquals(
            obj("""{"type":"run","id":"r1","plugin":"p","command":"c","inputs":{"code":3}}"""),
            obj(ClientFrame.run("r1", "p", "c", buildJsonObject { put("code", 3) })),
        )
        assertEquals(obj("""{"type":"run","id":"r1","plugin":"p","command":"c"}"""), obj(ClientFrame.run("r1", "p", "c", null)))
        assertEquals(
            obj("""{"type":"answer","ask":7,"result":{"value":"x"}}"""),
            obj(ClientFrame.answer(7, buildJsonObject { put("value", JsonPrimitive("x")) })),
        )
        assertEquals(obj("""{"type":"cancel","run":"r1"}"""), obj(ClientFrame.cancel("r1")))
    }

    // file-picker AC18, NFR5. Bug caught: the option is not read, or a text or a number counts as `true`.
    @Test
    fun welcomeSaysThatFilesCanBePickedOnlyWithTrue() {
        fun welcome(rest: String) = Protocol.decode("""{"type":"welcome","version":2,"server":"s"$rest}""")
        assertEquals(ServerFrame.Welcome(2, "s", true), welcome(""","pick_files":true"""))
        for (rest in listOf("", ""","pick_files":false""", ""","pick_files":"true"""", ""","pick_files":1""", ""","pick_files":{}""")) {
            assertEquals(ServerFrame.Welcome(2, "s"), welcome(rest), rest)
        }
    }

    // file-picker AC3, NFR5. Bug caught: `accept` is not read, or a malformed one costs the field or the plugin.
    @Test
    fun aMalformedAcceptIsDroppedAndTheFieldStays() {
        fun field(accept: String): FieldUi {
            val command = """{"name":"c","ui":{"fields":{"f":{"widget":"file","accept":$accept}}}}"""
            val frame = Protocol.decode("""{"type":"plugins","id":"L","plugins":[{"id":"p","commands":[$command]}]}""")
            return assertIs<ServerFrame.Plugins>(frame)
                .plugins
                .single()
                .commands
                .single()
                .ui!!
                .fields
                .getValue("f")
        }
        assertEquals(FieldUi(widget = "file", accept = listOf("srt", "mp4")), field("""["srt","mp4"]"""))
        for (wrong in listOf("\"srt\"", "{}", "null", "[]", "[1]", """["srt",null]""", """[".srt"]""", """[""]""")) {
            assertEquals(FieldUi(widget = "file"), field(wrong), wrong)
        }
    }
}
