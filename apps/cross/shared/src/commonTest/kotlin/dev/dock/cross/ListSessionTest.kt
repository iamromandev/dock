package dev.dock.cross

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertNotNull
import kotlin.test.assertNotSame
import kotlin.test.assertNull
import kotlin.test.assertSame
import kotlin.test.assertTrue

private const val PLUGIN = "dev.dock.radio"

private const val STATIONS = """{"id":"stations","columns":["Id","Station","Country"],"rows":[["u1","Smooth","UK"]]}"""
private const val GENRES = """{"id":"genres","columns":["Name"],"rows":[["jazz"],["smooth jazz"],["Smooth Lounge"]]}"""
private const val ASK_STOP =
    """{"prompt":"Press Enter to stop","kind":"button","label":"Stop","message":"Recording","elapsed":2.5,"cancel":"Kept."}"""

private fun json(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

private val APP = AppSpec.parse(json(RADIO_APP))!!

private fun plugin(app: AppSpec? = APP) = PluginInfo(PLUGIN, listOf(RADIO), app = app)

/** A session on a fake connection; [deferred] keeps the session's own coroutines back until [runCurrent]. */
@OptIn(ExperimentalCoroutinesApi::class)
private class Radio(
    test: TestScope,
    deferred: Boolean = false,
) {
    var now = 1_000L
    private val transport = FakeTransport { if (json(it).text("type") == "hello") push("""{"type":"welcome","version":2,"server":"0"}""") }
    val scope = CoroutineScope(test.backgroundScope.coroutineContext + UnconfinedTestDispatcher(test.testScheduler))
    private val own =
        if (deferred) CoroutineScope(test.backgroundScope.coroutineContext + StandardTestDispatcher(test.testScheduler)) else scope
    val client = DockClient(transport, scope)
    val session = ListSession(PLUGIN, APP, client, own) { now }
    val connection get() = transport.connection!!
    val ui get() = session.state.value

    private fun JsonObject.text(key: String) = getValue(key).jsonPrimitive.content

    private fun sent(type: String) = connection.sent.map(::json).filter { it.text("type") == type }

    /** The inputs of every run sent for the plugin, as JSON. */
    val runs get() = sent("run").filter { it.text("plugin") == PLUGIN }.map { it.getValue("inputs").toString() }
    val answers get() = sent("answer").map { it.getValue("result").toString() }
    val cancels get() = sent("cancel").map { it.text("run") }
    val last get() = sent("run").last().text("id")

    suspend fun connect() {
        client.connect("h", 1, "t")
        list()
    }

    /** The screen in sight, with its start run over. */
    suspend fun open() {
        connect()
        session.show(true)
        done()
    }

    fun list() {
        connection.push(
            """{"type":"plugins","plugins":[{"id":"$PLUGIN","app":$RADIO_APP,"commands":[{"name":"radio","summary":"","inputs":[
            {"name":"action","type":"string","required":true},{"name":"target","type":"string"},{"name":"tag","type":"string"},
            {"name":"name","type":"string"},{"name":"station","type":"string"},{"name":"limit","type":"int"}]}]}]}""",
        )
    }

    fun ui(
        method: String,
        params: String,
        run: String = last,
    ) = connection.push("""{"type":"ui","run":"$run","method":"$method","params":$params}""")

    fun log(
        level: String,
        message: String,
    ) = ui("log", """{"level":"$level","message":${JsonPrimitive(message)}}""")

    fun ask(
        id: Int,
        params: String,
        run: String = last,
    ) = connection.push("""{"type":"ask","run":"$run","ask":$id,"method":"prompt_user","params":$params}""")

    fun done(
        code: Int = 0,
        more: String = "",
        run: String = last,
    ) = connection.push("""{"type":"done","run":"$run","code":$code$more}""")

    /** A run of another plugin, as a form would start it. */
    suspend fun other(): String = assertNotNull(client.run("dev.dock.image", "image", null))

    /** A search that has ended with these rows. */
    fun found(rows: String = STATIONS) {
        session.type("jazz")
        session.search()
        ui("rows", rows)
        done()
    }
}

private val NOW = """{"action":"now"}"""
private val LIST = """{"action":"fav","target":"list"}"""
private val GENRE_LIST = """{"action":"channels","target":"genres"}"""
private val STOP = RowAction.Run(json("""{"action":"stop"}"""))

@OptIn(ExperimentalCoroutinesApi::class)
class ListSessionTest {
    // R10. Bug caught: the start run is missing, runs again each time the screen is shown, or a tab's run does not.
    @Test
    fun theStartRunsOnceAndATabsRunEachTimeItIsChosen() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.show(true)
            radio.done()
            radio.session.show(false)
            radio.session.show(true)
            assertEquals(listOf(NOW), radio.runs)
            repeat(2) {
                radio.session.choose(1)
                radio.done()
                radio.session.choose(0)
            }
            assertEquals(listOf(NOW, LIST, LIST), radio.runs)
            assertEquals(0, radio.ui.tab)
        }

    // AC9, R10. Bug caught: choosing a tab drops the start run that waits, or a waiting run starts next to another one.
    @Test
    fun choosingATabKeepsTheStartThatWaits() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            val other = radio.other()
            radio.session.show(true)
            radio.session.choose(1)
            assertEquals(emptyList(), radio.runs)
            assertTrue(radio.ui.busy)
            radio.done(run = other)
            assertEquals(listOf(NOW), radio.runs)
            radio.done()
            assertEquals(listOf(NOW, LIST), radio.runs)
        }

    // AC9, R10. Bug caught: leaving the screen drops the tab's run for good.
    @Test
    fun aTabsRunThatWaitsSurvivesALookElsewhere() =
        runTest {
            val radio = Radio(this)
            radio.open()
            val other = radio.other()
            radio.session.choose(1)
            radio.session.show(false)
            radio.session.show(true)
            radio.done(run = other)
            assertEquals(listOf(NOW, LIST), radio.runs)
        }

    // AC9, R10. Bug caught: a run starts for a screen that is not in sight, or a suggestion load is kept for later.
    @Test
    fun nothingStartsWhileTheScreenIsOutOfSight() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            var other = radio.other()
            radio.session.show(true)
            radio.session.useFilter("genre")
            radio.session.show(false)
            radio.done(run = other)
            radio.session.choose(1)
            assertEquals(emptyList(), radio.runs)
            radio.session.show(true)
            radio.done()
            radio.done()
            assertEquals(listOf(NOW, LIST), radio.runs)
        }

    // R10. Bug caught: a run that waits for the socket still goes out after the screen or tab was left.
    @Test
    fun aRunThatWaitsForTheSocketIsNotSentOnceUnwanted() =
        runTest {
            val radio = Radio(this)
            radio.open()

            fun slowly(leave: () -> Unit) {
                radio.connection.sendDelayMs = 100
                radio.scope.launch { radio.client.list() }
                radio.session.choose(1)
                leave()
                advanceTimeBy(500)
                radio.connection.sendDelayMs = 0
            }
            slowly { radio.session.show(false) }
            assertEquals(listOf(NOW), radio.runs)
            radio.session.choose(0)
            radio.session.show(true)
            slowly { radio.session.choose(0) }
            assertEquals(listOf(NOW), radio.runs)
        }

    // Bug caught: a press that loses the race for the run is dropped without a word.
    @Test
    fun aPressThatAnotherRunOvertakesSaysSo() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.connection.sendDelayMs = 100
            radio.scope.launch { radio.client.list() }
            radio.scope.launch { radio.other() }
            radio.session.run(STOP, emptyMap())
            advanceTimeBy(500)
            assertEquals(emptyList(), radio.runs)
            assertTrue("dev.dock.image" in radio.ui.notice.orEmpty(), radio.ui.notice)
        }

    // R11. Bug caught: the results of a search land in a tab that is not in sight, its open_run runs over them, or a search
    // that is refused moves away from the tab.
    @Test
    fun aStartedSearchShowsTheFirstTab() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.type("jazz")
            radio.session.choose(1)
            val other = radio.other()
            radio.session.search()
            assertEquals(1, radio.ui.tab)
            radio.done(run = other)
            radio.session.search()
            assertEquals(0, radio.ui.tab)
            radio.done()
            radio.session.show(true)
            radio.done()
            assertEquals(listOf("""{"action":"search","target":"jazz"}""", NOW), radio.runs)
        }

    // R19, R22. Bug caught: the host's warning that a plugin is prepared is shown in place of why the run failed.
    @Test
    fun theErrorOfARunIsShownOverAWarningOfTheHost() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.run(STOP, emptyMap())
            radio.ui("warn", """{"message":"Preparing radio"}""")
            radio.done(1, ""","error":"the build failed"""")
            assertEquals(ListPhase.Failed("the build failed"), radio.ui.phase)
            assertEquals(listOf("Preparing radio"), radio.ui.warnings)
        }

    // R19. Bug caught: an error line that is not the reason of the failure is never shown, or the reason is shown twice.
    @Test
    fun errorLinesThatAreNotTheFailureAreShownAsWarnings() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.run(STOP, emptyMap())
            radio.log("error", "one station failed")
            radio.done()
            assertEquals(listOf("one station failed"), radio.ui.warnings)
            radio.session.run(STOP, emptyMap())
            radio.log("error", "first")
            radio.log("error", " last ")
            radio.done(1)
            assertEquals(ListPhase.Failed("last"), radio.ui.phase)
            assertEquals(listOf("first"), radio.ui.warnings)
        }

    // Bug caught: a text field bound to the state loses characters, since the state follows on another dispatcher.
    @Test
    fun whatIsTypedIsInTheStateAtOnce() =
        runTest {
            val radio = Radio(this, deferred = true)
            radio.connect()
            radio.session.type("jazz")
            radio.session.filter("genre", "smo")
            assertEquals("jazz", radio.ui.text)
            assertEquals("smo", radio.ui.filters["genre"])
        }

    // AC7, R8. Bug caught: a later run clears the rows, a table with other columns replaces them, or an undeclared one shows.
    @Test
    fun theLatestRowsOfEachDeclaredTableAreKept() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.found()
            val rows = mapOf("stations" to listOf(ListRow(mapOf("Id" to "u1", "Station" to "Smooth", "Country" to "UK"))))
            radio.session.run(STOP, emptyMap())
            radio.ui("rows", """{"id":"else","columns":["A"],"rows":[["a"]]}""")
            radio.done()
            assertEquals(rows, radio.ui.tables)
            assertEquals(false, radio.ui.unexpected)
            radio.session.search()
            radio.ui("rows", """{"id":"stations","columns":["Id","Name"],"rows":[["u2","x"]]}""")
            radio.done()
            assertEquals(rows, radio.ui.tables)
            assertTrue(radio.ui.unexpected)
            radio.session.search()
            radio.ui("rows", """{"id":"stations","columns":["Id","Station","Country"],"rows":[],"files":{}}""")
            assertEquals(mapOf("stations" to emptyList<ListRow>()), radio.ui.tables)
            assertEquals(false, radio.ui.unexpected)
        }

    // R14, R17. Bug caught: a confirmed file is given to the wrong row, or a row without one keeps an action.
    @Test
    fun aRowCarriesItsConfirmedFiles() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.found("""{"id":"now","columns":["Station"],"rows":[["a"],["b"]],"files":{"Station":["/in/a",null]}}""")
            assertEquals(
                listOf(mapOf("Station" to "/in/a"), emptyMap()),
                radio.ui.tables
                    .getValue("now")
                    .map { it.files },
            )
        }

    // R8. Bug caught: the rows, warnings, error or files of another plugin's run show on this screen.
    @Test
    fun onlyItsOwnRunsAreHeard() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.found()
            val before = radio.ui
            val other = radio.other()
            radio.ui("rows", """{"id":"stations","columns":["Id","Station","Country"],"rows":[]}""", run = other)
            radio.ui("warn", """{"message":"careful"}""", run = other)
            radio.done(1, ""","error":"boom","files":[{"path":"/o/x","size":1}]""", run = other)
            assertEquals(before, radio.ui)
            assertEquals(false, radio.session.owns(other))
        }

    // Bug caught: what a run sent is read from the client later, when another run has already taken its place.
    @Test
    fun aRunIsHeardAlsoWhenAnotherFollowsAtOnce() =
        runTest {
            val radio = Radio(this, deferred = true)
            radio.connect()
            radio.session.type("jazz")
            radio.session.search()
            runCurrent()
            val mine = radio.last
            radio.ui("rows", STATIONS)
            radio.done(1, ""","error":"boom"""")
            radio.other()
            runCurrent()
            assertEquals(1, radio.ui.tables["stations"]?.size)
            assertEquals(ListPhase.Failed("boom"), radio.ui.phase)
            assertTrue(radio.session.owns(mine))
        }

    // AC10, R11. Bug caught: an empty box is sent as an empty input, or Search is on with nothing typed.
    @Test
    fun aSearchHoldsOnlyWhatWasTyped() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            assertEquals(false, radio.ui.canSearch)
            radio.session.search()
            radio.session.filter("genre", "jazz")
            assertTrue(radio.ui.canSearch)
            radio.session.search()
            assertEquals(listOf("""{"action":"search","tag":"jazz"}"""), radio.runs)
            assertEquals("jazz", radio.ui.filters["genre"])
        }

    // AC11, R12. Bug caught: suggestions load before the box is used or each time, are not narrowed, or a failed load
    // shows an error or is never tried again.
    @Test
    fun suggestionsLoadOnUseAndAgainAfterAFailure() =
        runTest {
            val radio = Radio(this)
            radio.open()
            radio.session.useFilter("genre")
            radio.session.useFilter("genre")
            assertEquals(listOf(NOW, GENRE_LIST), radio.runs)
            radio.log("error", "cannot reach the directory")
            radio.done(1)
            assertEquals(ListPhase.Idle, radio.ui.phase)
            radio.session.useFilter("genre")
            radio.ui("rows", GENRES)
            radio.done()
            radio.session.useFilter("genre")
            assertEquals(listOf(NOW, GENRE_LIST, GENRE_LIST), radio.runs)
            radio.session.filter("genre", "smo")
            assertEquals(listOf("smooth jazz", "Smooth Lounge"), radio.ui.suggestions["genre"])
        }

    // AC4, R4. Bug caught: a row value fills another input, or a text that is no number is sent without saying so.
    @Test
    fun anActionIsFilledFromItsRow() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            val save = assertIs<RowAction.Run>(APP.tabs[0].buttons[0].action)
            radio.session.run(save, mapOf("Station" to """{Id} "x"""", "Id" to "u1"))
            assertEquals(listOf("""{"action":"fav","target":"add","name":"{Id} \"x\"","station":"u1"}"""), radio.runs)
            radio.done()
            radio.session.run(RowAction.Run(json("""{"action":"search","limit":"{Station}"}""")), mapOf("Station" to "abc"))
            assertEquals(1, radio.runs.size)
            assertTrue("limit" in radio.ui.notice.orEmpty(), radio.ui.notice)
        }

    // AC13, R16. Bug caught: a second run is sent while one is active, typing is lost meanwhile, the progress bar is not
    // shown, or a cancelled run shows as an error.
    @Test
    fun whileARunIsActiveActionsAreRefusedAndCancelEndsIt() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.type("jazz")
            radio.session.search()
            radio.ui("bar", """{"id":"b","percent":50}""")
            assertIs<RunItem.Bar>(assertIs<ListPhase.Running>(radio.ui.phase).bar)
            assertTrue(radio.ui.busy)
            radio.session.run(STOP, emptyMap())
            radio.session.search()
            radio.session.type("rock")
            assertEquals("rock", radio.ui.text)
            assertEquals(1, radio.runs.size)
            radio.session.cancel()
            assertEquals(listOf(radio.last), radio.cancels)
            radio.done(130)
            assertEquals(ListPhase.Idle, radio.ui.phase)
            assertEquals(false, radio.ui.busy)
        }

    // Bug caught: a press is swallowed without a word while another plugin runs.
    @Test
    fun anActionSaysWhyItIsRefusedForAnotherPluginsRun() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            val other = radio.other()
            radio.session.run(STOP, emptyMap())
            assertTrue("dev.dock.image" in radio.ui.notice.orEmpty(), radio.ui.notice)
            radio.done(run = other)
            assertNull(radio.ui.notice)
            assertEquals(emptyList(), radio.runs)
        }

    // AC16, R19. Bug caught: a warning is not shown, or other output is.
    @Test
    fun theWarningsOfTheLatestRunAreShown() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.run(STOP, emptyMap())
            radio.log("warn", "skipped x")
            radio.log("info", "1 file of another type not searched")
            radio.ui("output", """{"text":"text"}""")
            radio.ui("warn", """{"message":"is being prepared"}""")
            radio.done()
            assertEquals(listOf("skipped x", "is being prepared"), radio.ui.warnings)
            radio.session.run(STOP, emptyMap())
            assertEquals(emptyList(), radio.ui.warnings)
        }

    // AC19, R22. Bug caught: the plugin's reason is not the one shown, or Try again sends other inputs or keeps the error.
    @Test
    fun aFailureShowsItsReasonAndCanBeTriedAgain() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.type("jazz")
            radio.session.search()
            radio.ui("warn", """{"message":"slow"}""")
            radio.log("error", "the player is down")
            radio.done(1, ""","error":"internal"""")
            assertEquals(ListPhase.Failed("the player is down"), radio.ui.phase)
            radio.session.type("rock")
            radio.session.retry()
            assertEquals(List(2) { """{"action":"search","target":"jazz"}""" }, radio.runs)
            assertIs<ListPhase.Running>(radio.ui.phase)
            radio.connection.push("""{"type":"error","id":"${radio.last}","code":"busy","message":"too busy"}""")
            assertEquals(ListPhase.Failed("too busy"), radio.ui.phase)
        }

    // R18, R22. Bug caught: the files of a run are not listed, or a background run clears them or the error.
    @Test
    fun aBackgroundRunKeepsTheFilesAndTheError() =
        runTest {
            val radio = Radio(this)
            radio.open()
            radio.session.type("jazz")
            radio.session.search()
            radio.done(1, ""","error":"boom","files":[{"path":"/o/x","size":1}]""")
            radio.session.choose(1)
            radio.done()
            assertEquals(ListPhase.Failed("boom"), radio.ui.phase)
            assertEquals(listOf(ResultFile("/o/x", 1)), radio.ui.results)
            radio.session.run(STOP, emptyMap())
            assertEquals(emptyList(), radio.ui.results)
        }

    // R10. Bug caught: a run starts against a plugin that is being replaced, or waits for one that is only being allowed.
    @Test
    fun noBackgroundRunStartsWhileThePluginIsBeingChanged() =
        runTest {
            val radio = Radio(this)
            radio.open()
            val update = assertNotNull(radio.client.install(PLUGIN, "0.3.0", emptyList(), null, ChangeKind.Update))
            radio.session.choose(1)
            assertEquals(listOf(NOW), radio.runs)
            radio.connection.push("""{"type":"changed","id":"$update","plugin":"$PLUGIN","version":"0.3.0"}""")
            assertEquals(listOf(NOW, LIST), radio.runs)
            radio.done()
            assertNotNull(radio.client.approve(PLUGIN, ProgramInfo("serve", 1, approved = false)))
            radio.session.choose(1)
            assertEquals(listOf(NOW, LIST, LIST), radio.runs)
        }

    // R16. Bug caught: a load of suggestions turns the actions off, shows as work, or hides the last error.
    @Test
    fun aSuggestionRunDoesNotCountAsBusy() =
        runTest {
            val radio = Radio(this)
            radio.open()
            radio.session.run(STOP, emptyMap())
            radio.done(1, ""","error":"boom"""")
            radio.session.useFilter("genre")
            assertEquals(false, radio.ui.busy)
            assertEquals(ListPhase.Failed("boom"), radio.ui.phase)
        }

    // R16. Bug caught: an action during a load is refused, is sent next to the load, is sent more than once, or an
    // earlier one is sent too.
    @Test
    fun anActionDuringASuggestionRunStartsOnceThatHasEnded() =
        runTest {
            val radio = Radio(this)
            radio.open()
            radio.session.useFilter("genre")
            val load = radio.last
            radio.session.type("jazz")
            radio.session.run(STOP, emptyMap())
            radio.session.search()
            assertTrue(load in radio.cancels)
            assertEquals(listOf(NOW, GENRE_LIST), radio.runs)
            assertNull(radio.ui.notice)
            radio.done(130)
            val search = """{"action":"search","target":"jazz"}"""
            assertEquals(listOf(NOW, GENRE_LIST, search), radio.runs)
            radio.done()
            assertEquals(listOf(NOW, GENRE_LIST, search), radio.runs)
            radio.session.useFilter("genre")
            assertEquals(listOf(NOW, GENRE_LIST, search, GENRE_LIST), radio.runs)
        }

    // R10, R16. Bug caught: an action that waits for a load starts for a screen that was left.
    @Test
    fun anActionThatWaitsIsDroppedWithItsScreen() =
        runTest {
            val radio = Radio(this)
            radio.open()
            radio.session.useFilter("genre")
            radio.session.run(STOP, emptyMap())
            assertEquals(listOf(radio.last), radio.cancels)
            radio.session.show(false)
            radio.done(130)
            radio.session.show(true)
            assertEquals(listOf(NOW, GENRE_LIST), radio.runs)
        }

    // R10, R16. Bug caught: an action that comes just after the screen was left waits, and starts when it is shown again.
    @Test
    fun anActionForAScreenThatWasLeftDoesNotWait() =
        runTest {
            val radio = Radio(this)
            radio.open()
            radio.session.useFilter("genre")
            radio.session.show(false)
            radio.session.run(STOP, emptyMap())
            radio.done(130)
            radio.session.show(true)
            assertEquals(listOf(NOW, GENRE_LIST), radio.runs)
        }

    // R16. Bug caught: an action that waits for a load is sent after the connection has dropped.
    @Test
    fun anActionThatWaitsIsDroppedWithTheConnection() =
        runTest {
            val radio = Radio(this)
            radio.open()
            radio.session.useFilter("genre")
            radio.session.run(STOP, emptyMap())
            assertEquals(listOf(radio.last), radio.cancels)
            radio.client.disconnect()
            assertEquals(listOf(NOW, GENRE_LIST), radio.runs)
        }

    // R26, NFR5. Bug caught: the clock starts again on a redraw or an update, or counts from the wrong time.
    @Test
    fun aButtonQuestionWithPassedSecondsIsAClockSetOnce() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.run(STOP, emptyMap())
            radio.ask(1, ASK_STOP)
            val clock = assertIs<ListPhase.Clock>(radio.ui.phase)
            assertEquals(ListPhase.Clock("Recording", "Stop", "Kept.", 2.5, 1_000), clock)
            radio.now = 61_700
            radio.ui("warn", """{"message":"later"}""")
            radio.ask(1, ASK_STOP)
            assertEquals(clock, radio.ui.phase)
            assertEquals(63, clock.seconds(radio.now))
            // by the session's own time, which the screen has no other way to read
            assertEquals(63, radio.session.seconds(clock))
        }

    // AC22, NFR5. Bug caught: a question is answered without a press, or a press answers a question that has no clock.
    @Test
    fun onlyAPressOnTheShownClockSendsAnAnswer() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            radio.session.run(STOP, emptyMap())
            radio.ask(1, """{"prompt":"Record with Mic?","kind":"button","label":"Start"}""")
            radio.session.press()
            radio.session.show(true)
            radio.session.show(false)
            assertIs<ListPhase.Running>(radio.ui.phase)
            assertEquals(
                1,
                radio.client.state.value.run
                    ?.ask
                    ?.ask,
            )
            radio.ask(2, ASK_STOP)
            assertEquals(emptyList(), radio.answers)
            radio.session.press()
            radio.session.press()
            assertEquals(listOf("""{"text":""}"""), radio.answers)
            assertIs<ListPhase.Running>(radio.ui.phase)
            radio.done()
            val other = radio.other()
            radio.ask(3, ASK_STOP, run = other)
            radio.session.press()
            assertEquals(1, radio.answers.size)
            assertEquals(ListPhase.Idle, radio.ui.phase)
        }

    // R20. Bug caught: the screen starts anew on each visit, or lives on after its section changed, its plugin was removed
    // or the connection ended.
    @Test
    fun aSessionLastsAsLongAsItsSectionAndTheConnection() =
        runTest {
            val radio = Radio(this)
            radio.connect()
            val sessions = ListSessions(radio.client, radio.scope) { 0 }
            val first = assertNotNull(sessions.of(plugin()))
            first.type("jazz")
            assertSame(first, sessions.of(plugin()))
            val changed = APP.copy(title = "Other")
            val second = assertNotNull(sessions.of(plugin(changed)))
            assertNotSame(first, second)
            assertNull(sessions.of(plugin(null)))
            radio.connection.push("""{"type":"plugins","plugins":[]}""")
            radio.list()
            val third = assertNotNull(sessions.of(plugin()))
            assertNotSame(second, third)
            third.run(STOP, emptyMap())
            assertSame(third, sessions.owner(radio.last))
            radio.client.disconnect()
            assertNull(sessions.owner(radio.last))
        }
}
