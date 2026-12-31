package dev.dock.cross

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlin.system.measureTimeMillis
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ClientStateTest {
    private fun text(s: String): JsonObject = buildJsonObject { put("text", s) }

    private fun running(): ClientState = runStarted(ClientState(conn = ConnState.Connected("0.1.0")), "r1", "p", "c")

    // AC4. Bug caught: the plugins reply is not stored, or its commands lose their summary/inputs.
    @Test
    fun pluginsFrameIsListed() {
        val info = PluginInfo("dev.dock.probe", listOf(CommandInfo("code", "s", null)))
        assertEquals(listOf(info), reduce(ClientState(), ServerFrame.Plugins("L1", listOf(info))).plugins)
    }

    // R7. Bug caught: the catalog is not stored, or a list without it keeps plugins that are no longer offered.
    @Test
    fun theCatalogOfTheLastListIsKept() {
        val offered = AvailablePlugin("b", "1", "", emptyList(), emptyList(), null, false, emptyList())
        val listed = reduce(ClientState(), ServerFrame.Plugins("L1", emptyList(), listOf(offered)))
        assertEquals(listOf(offered), listed.available)
        assertEquals(emptyList(), reduce(listed, ServerFrame.Plugins("L2", emptyList())).available)
    }

    // AC8. Bug caught: a plugin that is installed but left out of `plugins` counts as not installed.
    @Test
    fun theInstalledIdsAreThoseSentElseThoseOfThePlugins() {
        val plugins = listOf(PluginInfo("a", emptyList()))
        assertEquals(setOf("a", "b"), reduce(ClientState(), ServerFrame.Plugins("L1", plugins, installed = setOf("a", "b"))).installed)
        assertEquals(setOf("a"), reduce(ClientState(), ServerFrame.Plugins("L1", plugins)).installed)
    }

    // R20. Bug caught: a failed or lost list request counts as answered, or one whose failure had no id is waited for after a
    // later list with the catalog has come.
    @Test
    fun onlyAListAnswersItsRequestAndThoseBeforeIt() {
        val open = ClientState(listing = setOf("1", "2", "3"))

        fun ids(s: ClientState) = s.listing to s.listed
        assertEquals(setOf("3") to setOf("1", "2"), ids(reduce(open, ServerFrame.Plugins("2", emptyList(), installed = emptySet()))))
        assertEquals(setOf("1", "3") to setOf("2"), ids(reduce(open, ServerFrame.Plugins("2", emptyList()))))
        assertEquals(open.listing to emptySet(), ids(reduce(open, ServerFrame.Plugins("other", emptyList(), installed = emptySet()))))
        assertEquals(setOf("1", "3") to emptySet(), ids(reduce(open, ServerFrame.Error("2", "internal", "m"))))
        assertEquals(emptySet<String>() to emptySet<String>(), ids(connectionLost(open)))
    }

    // AC9. Bug caught: an error is dropped, or attached to the wrong request.
    @Test
    fun everyErrorCodeIsAttachedToItsRequest() {
        var s = running()
        for (code in listOf("unknown_plugin", "bad_inputs", "busy", "capacity", "bad_message", "internal")) {
            s = reduce(s, ServerFrame.Error("req-$code", code, "msg $code"))
        }
        assertEquals(6, s.errors.size)
        assertEquals("msg busy", s.errors["req-busy"])
        s = reduce(s, ServerFrame.Error(null, "internal", "no id"))
        assertEquals("no id", s.errors[ClientState.GENERAL_ERROR])
        assertEquals(ConnState.Connected("0.1.0"), s.conn)
        val failedRun = reduce(running(), ServerFrame.Error("r1", "busy", "m"))
        assertNull(failedRun.run, "a run the server refused is not running")
        assertEquals("m", failedRun.errors["r1"])
    }

    // file-picker R14. Bug caught: the welcome's option does not reach the state that the form is drawn from.
    @Test
    fun theWelcomeSaysWhetherFilesCanBePicked() {
        assertEquals(ConnState.Connected("s", true), reduce(ClientState(), ServerFrame.Welcome(2, "s", true)).conn)
    }

    // R14, R22. Bug caught: the end of a change is taken from another request, its reason also shows among the errors, or
    // a change stays under way for good after the connection dropped.
    @Test
    fun aChangeEndsWithItsAnswerOrWithTheConnection() {
        val open = changeStarted(running(), "i1", "p", ChangeKind.Update)
        assertEquals(open, reduce(open, ServerFrame.Changed("other", "p", "2")))
        assertNull(reduce(open, ServerFrame.Error("other", "stale", "m")).change!!.end)

        val done = reduce(open, ServerFrame.Changed("i1", "p", "2"))
        assertEquals(ChangeState("i1", "p", ChangeKind.Update, ChangeEnd.Done("2")), done.change)
        val refused = reduce(open, ServerFrame.Error("i1", "in_use", "a run uses p"))
        assertEquals(ChangeEnd.Refused("in_use", "a run uses p"), refused.change!!.end)
        assertEquals(emptyMap(), refused.errors)
        assertEquals("r1", refused.run!!.id)

        assertEquals(ChangeEnd.Lost, connectionLost(open).change!!.end)
        assertEquals(done.change, connectionLost(done).change)
    }

    // AC2. Bug caught: an auth or version rejection leaves the client looking connected.
    @Test
    fun authAndVersionErrorsDisconnect() {
        val connecting = ClientState(conn = ConnState.Connecting)
        assertEquals(
            ConnState.Disconnected("authentication failed"),
            reduce(connecting, ServerFrame.Error(null, "auth", "wrong or missing token")).conn,
        )
        val v = reduce(connecting, ServerFrame.Error(null, "version", "unsupported version; supported: [2]")).conn
        assertIs<ConnState.Disconnected>(v)
        assertTrue("[2]" in v.reason!!)
    }

    // AC10. Bug caught: a dropped socket leaves a run that looks live.
    @Test
    fun connectionLostDisconnectsAndEndsTheRun() {
        val s = connectionLost(reduce(running(), ServerFrame.Ask("r1", 1, "prompt_user", JsonObject(emptyMap()))))
        assertIs<ConnState.Disconnected>(s.conn)
        assertNotNull(s.run!!.done)
        assertNull(s.run.ask)
    }

    private fun clearOf(
        id: String,
        kind: String,
    ) = ServerFrame.Ui(
        "r1",
        "clear",
        buildJsonObject {
            put("id", id)
            put("kind", kind)
        },
    )

    private fun barOf(id: String) = ServerFrame.Ui("r1", "bar", buildJsonObject { put("id", id) })

    // AC11. Bug caught: clear wipes every item (output text, other bars) instead of only the live item named by id and kind.
    @Test
    fun clearRemovesOnlyTheNamedLiveItem() {
        var s = reduce(running(), ServerFrame.Ui("r1", "output", text("a")))
        s = reduce(reduce(s, barOf("x")), barOf("y"))
        s = reduce(s, clearOf("x", "bar"))
        assertEquals(listOf("output", "y"), s.run!!.items.map { (it as? RunItem.Bar)?.id ?: "output" })
        assertEquals(s, reduce(s, clearOf("nope", "bar")), "an unknown id is a no-op")
        assertEquals(s, reduce(s, clearOf("y", "table")), "same id of another kind is untouched")
    }

    // Bug caught: an error for an older request id cancels the active run (a refused second run kills the first).
    @Test
    fun errorForAnotherRequestKeepsTheActiveRun() {
        val s = reduce(running(), ServerFrame.Error("r2", "busy", "m"))
        assertEquals("r1", s.run!!.id)
        assertEquals("m", s.errors["r2"])
    }

    // Bug caught: errors pile up forever, or a repeated error for one id is not replaced.
    @Test
    fun errorsAreReplacedPerIdAndCanBeCleared() {
        var s = reduce(running(), ServerFrame.Error("q", "internal", "one"))
        s = reduce(s, ServerFrame.Error("q", "internal", "two"))
        assertEquals(mapOf("q" to "two"), s.errors)
        assertTrue(clearError(s, "q").errors.isEmpty())
    }

    // Bug caught: a live bar/table update appends a new row each time instead of replacing the old one.
    @Test
    fun barWithSameIdIsReplaced() {
        fun bar(p: Int) =
            ServerFrame.Ui(
                "r1",
                "bar",
                buildJsonObject {
                    put("id", "a")
                    put("percent", p)
                },
            )
        val s = reduce(reduce(running(), bar(1)), bar(2))
        assertEquals(1, s.run!!.items.size)
        assertEquals(2, (s.run.items.single() as RunItem.Bar).params["percent"].toString().toInt())
    }

    // Bug caught: a frame of another run is shown; done does not close the ask.
    @Test
    fun framesOfOtherRunsAreIgnoredAndDoneEndsRun() {
        var s = reduce(running(), ServerFrame.Ui("other", "output", text("x")))
        assertTrue(s.run!!.items.isEmpty())
        s = reduce(s, ServerFrame.Ask("r1", 4, "prompt_user", JsonObject(emptyMap())))
        assertEquals(4, s.run!!.ask!!.ask)
        s = reduce(s, ServerFrame.Done("r1", 3, null))
        assertEquals(DoneInfo(3, null), s.run!!.done)
        assertNull(s.run.ask)
    }

    // R5. Bug caught: the files of `done` are decoded and then dropped, so the app has nothing to list.
    @Test
    fun doneKeepsTheResultFiles() {
        val files = listOf(ResultFile("/o/a.png", 3))
        val s = reduce(running(), ServerFrame.Done("r1", 0, null, files, true))
        assertEquals(DoneInfo(0, null, files, true), s.run!!.done)
    }

    // AC13. Bug caught: frames are lost or reduction is quadratic-slow under a burst.
    @Test
    fun thousandUiFramesAreReducedFastWithNoneLost() {
        var s = running()
        val ms = measureTimeMillis { repeat(1000) { s = reduce(s, ServerFrame.Ui("r1", "output", text("line $it"))) } }
        assertEquals(1000, s.run!!.items.size)
        assertEquals(RunItem.Text("output", "line 999"), s.run.items.last())
        assertTrue(ms < 2000, "took $ms ms")
    }

    // R6, R8. Bug caught: rows pile up instead of replacing those of their table, a confirmed path is lost or moves to
    // another row, or a frame that does not fit becomes a table.
    @Test
    fun rowsAreKeptByTableId() {
        fun rows(
            s: ClientState,
            params: String,
        ) = reduce(s, ServerFrame.Ui("r1", "rows", Json.parseToJsonElement(params).jsonObject))
        var s = rows(running(), """{"id":"a","columns":["P"],"rows":[["x"]]}""")
        s = rows(s, """{"id":"b","columns":["N"],"rows":[]}""")
        s = rows(s, """{"id":"a","columns":["P"],"rows":[["y"],["z"]],"files":{"P":["/in/y",null]}}""")
        val expected =
            listOf(
                RunItem.Rows("a", listOf("P"), listOf(listOf("y"), listOf("z")), mapOf("P" to listOf("/in/y", null))),
                RunItem.Rows("b", listOf("N"), emptyList()),
            )
        assertEquals(expected, s.run?.items)
        for (bad in listOf("""{"id":"a","columns":["P"],"rows":[["x","y"]]}""", """{"id":"a","columns":"P","rows":[]}""")) {
            assertEquals(expected, rows(s, bad).run?.items)
        }
        val short = rows(s, """{"id":"a","columns":["P"],"rows":[["y"],["z"]],"files":{"P":["/in/y"]}}""")
        assertEquals(emptyMap(), assertIs<RunItem.Rows>(short.run?.items?.first()).files)
    }
}
