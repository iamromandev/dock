package dev.dock.cross

import kotlinx.serialization.json.Json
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
        assertEquals(
            ServerFrame.Changed("i1", "dev.dock.bg", "0.1.0"),
            Protocol.decode("""{"type":"changed","id":"i1","plugin":"dev.dock.bg","version":"0.1.0"}"""),
        )
        assertEquals(ServerFrame.Changed("i1", "p", null), Protocol.decode("""{"type":"changed","id":"i1","plugin":"p"}"""))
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

private fun plugins(text: String): ServerFrame.Plugins = assertIs<ServerFrame.Plugins>(Protocol.decode(text))

class CatalogProtocolTest {
    // AC6, AC7, R7. Bug caught: a field of the catalog is not read or is read under another name.
    @Test
    fun theCatalogAndTheUpdateOfAnInstalledPluginAreRead() {
        val frame =
            plugins(
                """{"type":"plugins","id":"L","plugins":[{"id":"a","version":"1.0.0","commands":[],"needs":["n"],
                "program":{"command":"serve","port":2000,"approved":true},
                "update":{"version":"1.1.0","adds":["perm:llm"],"program":{"command":"serve -x","port":2001},"several":true,"needs":["m"]},
                "in_catalog":true}],"installed":["a","z"],
                "available":[{"id":"b","version":"0.1.0","description":"d","grants":["env:X"],"needs":["a"],
                "program":{"command":"run","port":3000},"several":true,
                "commands":[{"name":"c","summary":"s","keywords":["k"],"title":"T"}]}]}""",
            )
        assertEquals(
            PluginInfo(
                "a",
                emptyList(),
                "1.0.0",
                needs = listOf("n"),
                program = ProgramInfo("serve", 2000, true),
                update = UpdateInfo("1.1.0", listOf("perm:llm"), ProgramInfo("serve -x", 2001), true, listOf("m")),
                inCatalog = true,
            ),
            frame.plugins.single(),
        )
        val command = CommandInfo("c", "s", null, CommandUi(title = "T"), listOf("k"))
        assertEquals(
            listOf(AvailablePlugin("b", "0.1.0", "d", listOf("env:X"), listOf("a"), ProgramInfo("run", 3000), true, listOf(command))),
            frame.available,
        )
        assertEquals(setOf("a", "z"), frame.installed)
        assertEquals(emptyList(), plugins("""{"type":"plugins","plugins":[]}""").available)
    }

    // R11, NFR5. Bug caught: the user is shown less than is asked for, or one wrong entry costs the whole list.
    @Test
    fun aMalformedGrantAddsOrProgramDropsItsEntryWholeAndKeepsTheRest() {
        val good = """"id":"g","version":"1","grants":[],"commands":[]"""
        val wrongGrants = listOf("\"perm:network\"", "[\"a\",1]", "null").map { """{"id":"x","version":"1","grants":$it,"commands":[]}""" }
        val wrongPrograms =
            listOf("[]", """{"command":1,"port":2}""", """{"command":"c","port":"2"}""", """{"command":"c"}""")
                .map { """{"id":"x","version":"1","grants":[],"program":$it,"commands":[]}""" }
        val others = listOf("""{"version":"1","grants":[],"commands":[]}""", "3")
        val entries = wrongGrants + wrongPrograms + others + "{$good}"
        val available = plugins("""{"type":"plugins","plugins":[],"available":[${entries.joinToString()}]}""").available
        assertEquals(listOf("g"), available.map { it.id })

        for (update in listOf(
            """{"version":"2"}""",
            """{"version":"2","adds":[1]}""",
            """{"adds":[]}""",
            """{"version":"2","adds":[],"program":{"port":1}}""",
            "\"2\"",
        )) {
            val frame = plugins("""{"type":"plugins","plugins":[{"id":"p","commands":[],"needs":"n","in_catalog":1,"update":$update}]}""")
            assertEquals(PluginInfo("p", emptyList()), frame.plugins.single(), update)
        }

        // wrong `needs` of an update or a wrong `installed` costs only itself
        val frame =
            plugins(
                """{"type":"plugins","installed":[1],
                "plugins":[{"id":"p","commands":[],"update":{"version":"2","adds":[],"needs":[1]}}]}""",
            )
        assertEquals(UpdateInfo("2", emptyList(), null, false), frame.plugins.single().update)
        assertEquals(null, frame.installed)
    }

    // R7, NFR7. Bug caught: a plain list asks for the catalog, or the request for it is not understood by the server.
    @Test
    fun aListAsksForTheCatalogOnlyWhenToldTo() {
        fun obj(text: String) = Json.parseToJsonElement(text)
        assertEquals(obj("""{"type":"list","id":"L1","catalog":true}"""), obj(ClientFrame.list("L1", catalog = true)))
        assertEquals(obj("""{"type":"list","id":"L1"}"""), obj(ClientFrame.list("L1", catalog = false)))
    }

    // R5, R9. Bug caught: the list screen of a plugin is not read, or one for a command the plugin does not have is taken.
    @Test
    fun aPluginCarriesItsListScreen() {
        fun app(
            section: String?,
            command: String = "radio",
        ): AppSpec? {
            val more = section?.let { ""","app":$it""" }.orEmpty()
            val frame = """{"type":"plugins","plugins":[{"id":"r","commands":[{"name":"$command","summary":""}]$more}]}"""
            return assertIs<ServerFrame.Plugins>(Protocol.decode(frame)).plugins.single().app
        }
        assertEquals("Radio", app(RADIO_APP)?.title)
        assertEquals(null, app(null))
        assertEquals(null, app("7"))
        assertEquals(null, app(RADIO_APP, command = "other"))
    }
}
