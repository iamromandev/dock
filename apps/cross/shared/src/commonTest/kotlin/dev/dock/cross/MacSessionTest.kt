package dev.dock.cross

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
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
import kotlin.test.assertNull
import kotlin.test.assertTrue

private const val TEN_MINUTES = 600_000L

private fun obj(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

/** Ten items in four categories, largest first, with 3 and 5 ticked and 2 in use. */
private val PICK =
    listOf(
        """{"key":"1","cells":["Slack","~/Slack"],"group":"apps","size":900,"ticked":false}""",
        """{"key":"2","cells":["JetBrains","~/JB"],"group":"apps","size":800,"blocked":"in use by JetBrains"}""",
        """{"key":"3","cells":["Go","~/go"],"group":"dev","size":700,"ticked":true}""",
        """{"key":"4","cells":["uv","~/uv"],"group":"dev","size":600,"ticked":false}""",
        """{"key":"5","cells":["Homebrew","~/brew"],"group":"brew","size":500,"ticked":true}""",
        """{"key":"6","cells":["npm","~/npm"],"group":"dev","size":400,"ticked":false}""",
        """{"key":"7","cells":["Zoom","~/Zoom"],"group":"apps","size":300,"ticked":false}""",
        """{"key":"8","cells":["a.log","~/a"],"group":"logs","size":200,"ticked":false}""",
        """{"key":"9","cells":["b.log","~/b"],"group":"logs","size":100,"ticked":false}""",
        """{"key":"10","cells":["c.log","~/c"],"group":"logs","size":50,"ticked":false}""",
    ).joinToString(",", """{"title":"What to clean","columns":["name","path"],"rows":[""", "]}")

private const val YES_OR_NO = """{"prompt":"Move 2 items (1.2 kB) to the Trash? [y/N] ","kind":"confirm"}"""
private const val FOR_GOOD = """{"prompt":"Delete 2 items (1.2 kB) for good, without the Trash? [y/N] ","kind":"confirm"}"""
private const val TYPE_IT = """{"prompt":"This cannot be undone. Type delete to go on: "}"""
private const val DETAILS = "To be deleted for good:\n  ~/go (700 B)\n  ~/brew (500 B)"
private const val GB = 1_000_000_000L
private const val TEXT_QUESTION = """{"prompt":"Which ones? "}"""

/** What a search for large files gives: one group, nothing ticked. */
private const val LARGE =
    """{"columns":["name","path"],"rows":[
      {"key":"1","cells":["a.mov","/Volumes/a/a.mov"],"group":"large","size":900,"ticked":false},
      {"key":"2","cells":["b.mov","/Volumes/a/b.mov"],"group":"large","size":800,"ticked":false}]}"""

/** A session on a fake connection, with a `mac` that says what the test makes it say. */
@OptIn(ExperimentalCoroutinesApi::class)
private class Mac(
    test: TestScope,
) {
    var now = 5_000_000L

    /** While it is set, a reading of the disk waits for it. */
    var gate: CompletableDeferred<Unit>? = null
    private var reads = 0
    private var atRead: () -> Unit = {}
    private val transport = FakeTransport { if (obj(it).type == "hello") push("""{"type":"welcome","version":2,"server":"0"}""") }
    val scope = CoroutineScope(test.backgroundScope.coroutineContext + UnconfinedTestDispatcher(test.testScheduler))
    val client = DockClient(transport, scope)
    var free: Long? = 80 * GB
    val session =
        MacSession(client, scope, ::clock) {
            gate?.await()
            free?.let { DiskSpace(500 * GB, it) }
        }
    val connection get() = transport.connection!!
    val ui get() = session.state.value
    val phase get() = ui.phase
    val listed get() = assertIs<MacPhase.Listed>(phase)

    val notice get() = ui.notice

    private val JsonObject.type get() = getValue("type").jsonPrimitive.content

    private fun clock(): Long {
        if (reads > 0 && --reads == 0) atRead()
        return now
    }

    /**
     * Does [act] when the session reads the clock for the [read]th time from now. It does so between its look at the run and
     * its change of it, and again in the redraw that follows the change, so this gets in between without a second thread.
     */
    fun atClockRead(
        read: Int,
        act: () -> Unit,
    ) {
        atRead = act
        reads = read
    }

    /** The types of the frames sent, in order. */
    val types get() = connection.sent.map { obj(it).type }

    suspend fun connect() = client.connect("h", 1, "t")

    fun sent(type: String) = connection.sent.map(::obj).filter { it.type == type }

    /** The `result` of every answer sent, as JSON. */
    val answers get() = sent("answer").map { it.getValue("result").toString() }

    private val run get() =
        sent("run")
            .last()
            .getValue("id")
            .jsonPrimitive.content

    fun print(text: String) = ui("output", """{"text":${JsonPrimitive(text)}}""")

    fun warn(message: String) = ui("warn", """{"message":${JsonPrimitive(message)}}""")

    /** The end of a run that mac itself fails: the reason is a log line, and `done` has none. */
    fun fail(message: String) {
        ui("log", """{"level":"error","message":${JsonPrimitive(message)}}""")
        done(1)
    }

    fun ui(
        method: String,
        params: String,
    ) = connection.push("""{"type":"ui","run":"$run","method":"$method","params":$params}""")

    fun ask(
        id: Int,
        method: String,
        params: String,
    ) = connection.push("""{"type":"ask","run":"$run","ask":$id,"method":"$method","params":$params}""")

    fun done(
        code: Int,
        error: String? = null,
    ) = connection.push("""{"type":"done","run":"$run","code":$code,"error":${JsonPrimitive(error)}}""")

    fun refuse(message: String) = connection.push("""{"type":"error","id":"$run","code":"busy","message":"$message"}""")

    suspend fun openList() {
        connect()
        session.scan()
        ask(1, "pick", PICK)
    }

    suspend fun openQuestion() {
        openList()
        session.clean()
        ask(2, "prompt_user", YES_OR_NO)
    }

    /** A permanent delete up to the question for the word. */
    suspend fun openWord() {
        session.setPermanent(true)
        openList()
        session.clean()
        ask(2, "prompt_user", FOR_GOOD)
        session.confirm()
        print("\n$DETAILS\n")
        ask(3, "prompt_user", TYPE_IT)
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class MacSessionTest {
    private fun keys(rows: List<PickRow>) = rows.map { it.key }

    // Bug caught: a state of the run shows as the wrong phase; the worst are a result claimed after a lost connection,
    // and a question shown as mac's own when it is not the one that follows from what the user did.
    @Test
    fun everyRowOfThePhaseTable() {
        val list = assertIs<AskInfo.Pick>(AskInfo.parse("pick", obj(PICK))).checklist()
        val scanned = MacRun("r")
        val listed = scanned.copy(listAsk = 1, listedAt = 0, checklist = list)
        val chosen = listed.copy(chosen = list.chosen, mark = 1, answered = setOf(1))
        val confirmed = chosen.copy(confirmed = true, mark = 1, answered = setOf(1, 2))
        val notes = RunItem.Text("output", "Skipped: ~/Private\n")
        val result = RunItem.Text("output", "moved to the Trash: Go\n")
        val scanBar = RunItem.Bar("b", obj("""{"id":"b","percent":100,"done":true}"""))
        val bar = RunItem.Bar("b", obj("""{"id":"b","percent":50}"""))
        val on = RunState("r", MAC_PLUGIN, "mac", listOf(scanBar, notes))
        val pick = AskState(1, "pick", obj(PICK))
        val yesOrNo = AskState(2, "prompt_user", obj(YES_OR_NO))
        val text = AskState(3, "prompt_user", obj(TEXT_QUESTION))
        val question = "Move 2 items (1.2 kB) to the Trash? [y/N] "

        fun phase(
            run: MacRun?,
            theirs: RunState?,
            now: Long = 0,
            errors: Map<String, String> = emptyMap(),
            conn: ConnState = ConnState.Connected("s"),
        ) = macPhase(run, ClientState(conn, run = theirs, errors = errors), now)

        assertEquals(MacPhase.Idle, phase(null, on))
        assertEquals(MacPhase.Outdated, phase(scanned.copy(outdated = true), on))
        assertEquals(MacPhase.Failed("busy"), phase(scanned, null, errors = mapOf("r" to "busy")))
        assertEquals(MacPhase.Failed("busy"), phase(scanned, on.copy(id = "x"), errors = mapOf("r" to "busy")))
        assertEquals(MacPhase.Lost, phase(confirmed, on.copy(id = "x", done = DoneInfo(0, null))))
        assertEquals(MacPhase.Lost, phase(confirmed, null))
        assertEquals(MacPhase.Lost, phase(confirmed, on.copy(done = DoneInfo(-1, "connection lost"))))
        assertEquals(MacPhase.Lost, phase(listed, on.copy(ask = pick), conn = ConnState.Disconnected(null)))
        assertEquals(MacPhase.Closed, phase(listed, on.copy(done = DoneInfo(130, null))))
        assertEquals(MacPhase.Closed, phase(chosen, on.copy(done = DoneInfo(130, null))), "without a yes nothing was removed")
        val ended = on.copy(items = on.items + result)
        assertEquals(
            MacPhase.Finished("moved to the Trash: Go", true, null),
            phase(confirmed, ended.copy(done = DoneInfo(0, null))),
        )

        // the reason of a failure, each time with an item before the last answer that must not count
        val failure = RunItem.Text("log", "1 item could not be removed", "error")
        val info = RunItem.Text("log", "looking", "info")
        val warning = RunItem.Warn("could not start mac")

        fun failed(
            vararg more: RunItem,
            error: String? = null,
        ) = phase(confirmed, on.copy(items = on.items + result + more, done = DoneInfo(1, error)))
        assertEquals(MacPhase.Finished("moved to the Trash: Go", false, "1 item could not be removed"), failed(failure))
        assertEquals(MacPhase.Finished("moved to the Trash: Go\nlooking", false, "exit 1"), failed(info))
        assertEquals(MacPhase.Finished("moved to the Trash: Go", false, "could not start mac"), failed(warning))
        assertEquals(
            MacPhase.Finished("moved to the Trash: Go\nwarning: could not start mac", false, "1 item could not be removed"),
            failed(failure, warning),
        )
        assertEquals(
            MacPhase.Finished("moved to the Trash: Go\n1 item could not be removed", false, "internal error"),
            failed(failure, error = "internal error"),
        )
        assertEquals(
            MacPhase.Finished("moved to the Trash: Go\nwarning: could not start mac", false, "cancelled"),
            phase(confirmed, ended.copy(items = ended.items + warning, done = DoneInfo(130, null))),
        )
        assertEquals(
            MacPhase.Finished("moved to the Trash: Go", false, "cancelled"),
            phase(confirmed, ended.copy(done = DoneInfo(130, null))),
        )
        assertEquals(MacPhase.Listed(list, "Skipped: ~/Private", false), phase(listed, on.copy(ask = pick), now = TEN_MINUTES - 1))
        assertEquals(MacPhase.Listed(list, "Skipped: ~/Private", true), phase(listed, on.copy(ask = pick), now = TEN_MINUTES))
        assertEquals(MacPhase.Confirming(question, list.chosen, false), phase(chosen, on.copy(ask = yesOrNo)))
        assertEquals(MacPhase.Confirming(question, list.chosen, true), phase(chosen, on.copy(ask = yesOrNo), now = TEN_MINUTES))
        assertEquals(MacPhase.Scanning(null), phase(scanned, on), "a finished bar is no progress")
        assertEquals(MacPhase.Scanning(bar), phase(scanned, on.copy(items = listOf(bar))))
        assertEquals(MacPhase.Scanning(null), phase(listed.copy(cancelled = true), on.copy(ask = pick)))
        assertEquals(MacPhase.Working(null), phase(chosen, on.copy(ask = pick)), "the pick is answered")
        assertEquals(MacPhase.Working(bar), phase(confirmed, on.copy(items = listOf(bar))))

        val forGood = confirmed.copy(permanent = true)
        val word = AskState(3, "prompt_user", obj(TYPE_IT))
        val asksWord = ended.copy(ask = word)
        val typeIt = "This cannot be undone. Type delete to go on: "
        assertEquals(MacPhase.Typing(typeIt, "moved to the Trash: Go", false), phase(forGood, asksWord))
        assertEquals(MacPhase.Typing(typeIt, "moved to the Trash: Go", true), phase(forGood, asksWord, now = TEN_MINUTES))
        assertEquals(MacPhase.Closed, phase(forGood, ended.copy(done = DoneInfo(130, null))), "without the word nothing was removed")
        assertEquals(MacPhase.Working(null), phase(forGood.copy(typed = true, answered = setOf(1, 2, 3)), asksWord))
        assertEquals(MacPhase.Outdated, phase(chosen.copy(permanent = true), on.copy(ask = word)), "the word before the yes")
        assertEquals(MacPhase.Outdated, phase(forGood.copy(typed = true), on.copy(ask = word)), "the word twice")

        // questions that do not follow from what the user did
        assertEquals(MacPhase.Outdated, phase(scanned, on.copy(ask = text)))
        assertEquals(MacPhase.Outdated, phase(scanned, on.copy(ask = yesOrNo)))
        assertEquals(MacPhase.Outdated, phase(listed, on.copy(ask = yesOrNo)))
        assertEquals(MacPhase.Outdated, phase(chosen, on.copy(ask = text)))
        assertEquals(MacPhase.Outdated, phase(chosen, on.copy(ask = pick.copy(ask = 4))))
        assertEquals(MacPhase.Outdated, phase(confirmed, on.copy(ask = yesOrNo.copy(ask = 4))))
        assertEquals(MacPhase.Outdated, phase(confirmed, on.copy(ask = text)))
    }

    // AC10. Bug caught: a second click starts a second run, the progress stays hidden, or Cancel does not end the run.
    @Test
    fun scanSendsOneRunAndCancelEndsIt() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            mac.connection.sendDelayMs = 10
            val clicks = listOf(launch { mac.session.scan() }, launch { mac.session.scan() })
            clicks.forEach { it.join() }
            val run = mac.sent("run").single()
            val id = run.getValue("id").jsonPrimitive.content
            assertEquals(
                obj("""{"type":"run","id":"$id","plugin":"$MAC_PLUGIN","command":"mac","inputs":{"action":"clean"}}"""),
                run,
            )
            assertTrue(mac.session.owns(id))
            mac.ui("bar", """{"id":"b","percent":40}""")
            assertEquals(MacPhase.Scanning(RunItem.Bar("b", obj("""{"id":"b","percent":40}"""))), mac.phase)
            mac.session.cancel()
            assertEquals(listOf(obj("""{"type":"cancel","run":"$id"}""")), mac.sent("cancel"))
            mac.done(130)
            assertEquals(MacPhase.Closed, mac.phase)
        }

    // AC10. Bug caught: an empty result, a refused run or a failed one leaves the screen without its text or stuck.
    @Test
    fun aScanWithoutAListShowsWhyAndCanBeRepeated() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            mac.session.scan()
            mac.print("Nothing to clean was found.\n")
            mac.done(0)
            assertEquals(MacPhase.Finished("Nothing to clean was found.", true, null), mac.phase)
            mac.session.scan()
            mac.refuse("another client uses mac")
            assertEquals(MacPhase.Failed("another client uses mac"), mac.phase)
            mac.session.scan()
            mac.done(1, "the helper is not running")
            assertEquals(MacPhase.Finished("", false, "the helper is not running"), mac.phase)
            assertEquals(emptyMap(), mac.client.state.value.errors, "the error of an earlier scan is gone")
            assertEquals(3, mac.sent("run").size)
        }

    // R16. Bug caught: the minutes of a first start look like a hang, or a helper that cannot start says only "exit 1".
    @Test
    fun theHostsWarningsShowWhileScanningAndWhenTheHelperCannotStart() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            mac.session.scan()
            mac.warn("the image is old")
            mac.warn("starting mac server… (log: /x/log)")
            assertEquals(MacPhase.Scanning(null, "starting mac server… (log: /x/log)"), mac.phase)
            mac.warn("the mac server did not start")
            mac.done(1)
            val text = "warning: the image is old\nwarning: starting mac server… (log: /x/log)"
            assertEquals(MacPhase.Finished(text, false, "the mac server did not start"), mac.phase)
        }

    // AC11, AC12. Bug caught: mac's notes or ticks get lost on the way to the screen, or a filter drops ticks.
    @Test
    fun theListKeepsItsNotesAndTicksWhileItIsFiltered() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            mac.session.scan()
            mac.print("Skipped, and not in the sizes:\n  ~/Private: no access\n")
            mac.ask(1, "pick", PICK)
            assertEquals("Skipped, and not in the sizes:\n  ~/Private: no access", mac.listed.notes)
            assertEquals(
                listOf(
                    GroupTotal("apps", 2000, 3, 0),
                    GroupTotal("dev", 1700, 3, 700),
                    GroupTotal("brew", 500, 1, 500),
                    GroupTotal("logs", 350, 3, 0),
                ),
                mac.listed.list.groups,
            )
            mac.session.tick("5", false)
            mac.session.tick("4", true)
            mac.session.tick("2", true)
            mac.session.filterBy("apps")
            mac.session.tickShown(true)
            assertEquals(listOf("1", "2", "7"), keys(mac.listed.list.shown))
            assertEquals(listOf("1", "3", "4", "7"), keys(mac.listed.list.chosen))
            assertEquals(emptyList(), mac.answers)
        }

    // AC15. Bug caught: the notice only comes with the next frame, or a new scan is refused because the old list is open.
    @Test
    fun anOldListIsOutOfDateAndANewScanReplacesIt() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            mac.now += TEN_MINUTES
            advanceTimeBy(1_001)
            assertTrue(mac.listed.outOfDate)
            val scan = launch { mac.session.scan() }
            runCurrent()
            assertEquals(1, mac.sent("cancel").size)
            assertEquals(1, mac.sent("run").size, "the server allows one run: wait for the old one to end")
            mac.done(130)
            scan.join()
            assertEquals(2, mac.sent("run").size)
            mac.ask(2, "pick", PICK)
            assertEquals(false, mac.listed.outOfDate)
            assertEquals(emptyList(), mac.answers)
        }

    // Bug caught: an old run that does not end blocks the screen for ever, or a second run is sent on top of it.
    @Test
    fun aRunThatDoesNotEndIsReportedAfterFifteenSeconds() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            launch { mac.session.scan() }
            advanceTimeBy(15_001)
            assertEquals(1, mac.sent("run").size)
            assertTrue("not ended" in mac.notice.orEmpty())
            mac.done(130)
            assertNull(mac.notice)
        }

    // AC9 (R20). Bug caught: the text question of an old mac is answered, or cancelled again with every frame.
    @Test
    fun anOldMacIsCancelledOnceAndGetsNoAnswer() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            mac.session.scan()
            mac.print("1  Go")
            mac.ask(1, "prompt_user", TEXT_QUESTION)
            mac.print("2  uv")
            assertEquals(MacPhase.Outdated, mac.phase)
            assertEquals(1, mac.sent("cancel").size)
            mac.done(130)
            assertEquals(MacPhase.Outdated, mac.phase)
            assertEquals(emptyList(), mac.answers)
        }

    // R19. Bug caught: the screen cancels or answers a run of another plugin, or gives no reason why Scan does nothing.
    @Test
    fun aRunOfAnotherPluginIsLeftAlone() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            val other = mac.client.run("dev.dock.pdf", "pdf", null)!!
            mac.ask(1, "prompt_user", YES_OR_NO)
            mac.session.scan()
            assertTrue("dev.dock.pdf" in mac.notice.orEmpty())
            mac.session.cancel()
            mac.session.close()
            assertEquals(false, mac.session.owns(other))
            assertEquals(1, mac.sent("run").size)
            assertEquals(emptyList(), mac.sent("cancel") + mac.sent("answer"))
            mac.done(0)
            assertNull(mac.notice, "the other run has ended")
        }

    // AC12 to AC14. Bug caught: ticks hidden by the filter are left out of the answer or the confirmation, a double click
    // sends a second answer, or the result loses mac's lines.
    @Test
    fun aCleanSendsTheTickedKeysAndOneYesAndShowsTheResult() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            mac.connection.sendDelayMs = 10
            mac.session.tick("1", true)
            mac.session.filterBy("logs")
            mac.warn("said before the answer, so it is not part of the result")
            listOf(launch { mac.session.clean() }, launch { mac.session.clean() }).forEach { it.join() }
            assertEquals(listOf("""{"keys":["1","3","5"]}"""), mac.answers)
            assertEquals(MacPhase.Working(null), mac.phase)
            mac.ask(2, "prompt_user", YES_OR_NO)
            assertEquals(listOf("1", "3", "5"), keys(assertIs<MacPhase.Confirming>(mac.phase).rows))
            listOf(launch { mac.session.confirm() }, launch { mac.session.confirm() }, launch { mac.session.stop() }).forEach { it.join() }
            assertEquals(listOf("""{"keys":["1","3","5"]}""", """{"text":"y"}"""), mac.answers)
            val result =
                "moved to the Trash: ~/Slack (900 B)\nfailed: Go: no access\n" +
                    "moved to the Trash: Homebrew (500 B)\nMoved 2 of 3 items."
            mac.print("\n$result\n")
            mac.fail("1 item could not be removed")
            assertEquals(MacPhase.Finished(result, false, "1 item could not be removed"), mac.phase)
            assertEquals("Moved 2 of 3 items.", mac.ui.disk?.note, "the total, not the failure")
        }

    // AC13. Bug caught: Stop sends nothing or a yes, or a later press on the go-on button still sends one.
    @Test
    fun stopSendsANoAndNothingAfterIt() =
        runTest {
            val mac = Mac(this)
            mac.openQuestion()
            mac.session.stop()
            mac.session.confirm()
            mac.print("Nothing was removed.\n")
            mac.done(0)
            mac.session.confirm()
            assertEquals(listOf("""{"keys":["3","5"]}""", """{"text":"n"}"""), mac.answers)
            assertEquals(MacPhase.Finished("Nothing was removed.", true, null), mac.phase)
        }

    // AC13. Bug caught: a yes is sent before the user has seen the question, or an empty choice is sent.
    @Test
    fun nothingIsSentBeforeItsTurn() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            mac.session.clean()
            mac.session.scan()
            mac.session.clean()
            mac.ask(1, "pick", PICK)
            mac.session.confirm()
            mac.session.stop()
            mac.session.tickShown(false)
            mac.session.clean()
            assertEquals(emptyList(), mac.answers)
            assertEquals(emptyList(), mac.listed.list.chosen)
            assertEquals(emptyList(), mac.sent("cancel"))
        }

    // AC13, NFR1. Bug caught: a yes that nobody asked for is answered when the user presses a button afterwards.
    @Test
    fun aQuestionThatDoesNotFollowFromAButtonCancelsTheRun() =
        runTest {
            val early = Mac(this)
            early.openList()
            early.ask(2, "prompt_user", YES_OR_NO)
            early.session.confirm()
            early.session.stop()
            early.session.clean()
            assertEquals(MacPhase.Outdated, early.phase)
            assertEquals(listOf(0, 1), listOf(early.answers.size, early.sent("cancel").size))

            val again = Mac(this)
            again.openQuestion()
            again.session.confirm()
            again.ask(3, "prompt_user", YES_OR_NO)
            again.session.confirm()
            assertEquals(MacPhase.Outdated, again.phase)
            assertEquals(listOf(2, 1), listOf(again.answers.size, again.sent("cancel").size))
        }

    // AC13, AC16. Bug caught: the yes follows a no or a cancel, because the question was looked at only when the button was
    // pressed. After a cancel the question stays open on the client's side until the run has ended.
    @Test
    fun aStopOrACancelWhileTheDiskIsReadWinsOverTheYes() =
        runTest {
            suspend fun yesWhile(act: suspend MacSession.() -> Unit): Mac {
                val mac = Mac(this)
                mac.openQuestion()
                val gate = CompletableDeferred<Unit>().also { mac.gate = it }
                val yes = launch { mac.session.confirm() }
                runCurrent()
                mac.session.act()
                gate.complete(Unit)
                yes.join()
                return mac
            }
            assertEquals(listOf("""{"keys":["3","5"]}""", """{"text":"n"}"""), yesWhile { stop() }.answers)
            assertEquals(listOf("""{"keys":["3","5"]}"""), yesWhile { cancel() }.answers)
        }

    // AC13. Bug caught: a press that had to wait says yes to the question of a later run.
    @Test
    fun aYesThatWaitedIsNotForTheNextRun() =
        runTest {
            val mac = Mac(this)
            mac.openQuestion()
            val gate = CompletableDeferred<Unit>().also { mac.gate = it }
            val yes = launch { mac.session.confirm() }
            runCurrent()
            mac.session.cancel()
            mac.done(130)
            mac.session.scan()
            mac.ask(3, "pick", PICK)
            mac.session.clean()
            mac.ask(4, "prompt_user", YES_OR_NO)
            assertIs<MacPhase.Confirming>(mac.phase)
            gate.complete(Unit)
            yes.join()
            assertEquals(List(2) { """{"keys":["3","5"]}""" }, mac.answers)
            assertIs<MacPhase.Confirming>(mac.phase)
        }

    // AC13. Bug caught: a press from before the question says yes to it once it opens.
    @Test
    fun aPressBeforeTheQuestionDoesNotAnswerIt() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            mac.session.clean()
            val gate = CompletableDeferred<Unit>().also { mac.gate = it }
            val early = launch { mac.session.confirm() }
            runCurrent()
            mac.ask(2, "prompt_user", YES_OR_NO)
            gate.complete(Unit)
            early.join()
            assertIs<MacPhase.Confirming>(mac.phase)
            assertEquals(listOf("""{"keys":["3","5"]}"""), mac.answers)
        }

    // AC16 (R24). Bug caught: an answer overwrites what came between the look at the run and the change of it, so the keys
    // go out although the switch has just closed the list.
    @Test
    fun aListClosedWhileItsAnswerIsMadeIsNotAnswered() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            mac.atClockRead(1) { mac.session.setPermanent(true) }
            mac.session.clean()
            assertEquals(true, mac.ui.permanent, "the switch came in between")
            assertEquals(emptyList(), mac.answers)
            assertEquals(1, mac.sent("cancel").size)
        }

    // AC16. Bug caught: a cancel gets in between the mark on a question and the sending of its answer, and a yes follows it.
    @Test
    fun aCancelWaitsForTheAnswerThatIsBeingSent() =
        runTest {
            val mac = Mac(this)
            mac.openQuestion()
            // the press, the look before the answer, and the redraw once the question is marked as answered
            mac.atClockRead(3) { mac.scope.launch { mac.session.cancel() } }
            mac.session.confirm()
            assertEquals(listOf("answer", "cancel"), mac.types.takeLast(2))
            assertEquals(1, mac.sent("cancel").size)
        }

    // AC15. Bug caught: a choice or a yes for a list that the helper has already forgotten is sent. The clock is not
    // ticked here, so the check must be made at the press, not when the screen was last drawn.
    @Test
    fun afterTenMinutesOnlyANoIsSent() =
        runTest {
            val list = Mac(this)
            list.openList()
            list.now += TEN_MINUTES
            list.session.clean()
            assertEquals(emptyList(), list.answers)

            val question = Mac(this)
            question.openQuestion()
            question.now += TEN_MINUTES
            question.session.confirm()
            assertEquals(1, question.answers.size, "only the keys, no yes")
            question.session.stop()
            assertEquals("""{"text":"n"}""", question.answers.last())
        }

    // AC16. Bug caught: an answer is sent after a cancel or a lost connection, or to the question of another plugin that
    // has the same ask id after a reconnect.
    @Test
    fun nothingIsAnsweredAfterACancelADisconnectOrForAnotherRun() =
        runTest {
            val cancelled = Mac(this)
            cancelled.openQuestion()
            cancelled.session.cancel()
            cancelled.session.confirm()
            cancelled.session.stop()
            assertEquals(1, cancelled.answers.size, "only the keys")
            cancelled.done(130)
            assertEquals(MacPhase.Closed, cancelled.phase)

            val lost = Mac(this)
            lost.openQuestion()
            lost.client.disconnect()
            val before = lost.connection
            lost.session.confirm()
            assertEquals(1, before.sent.count { "answer" in it }, "only the keys")
            lost.connect()
            lost.client.run("dev.dock.pdf", "pdf", null)
            lost.ask(2, "prompt_user", YES_OR_NO)
            lost.session.confirm()
            lost.session.stop()
            lost.session.clean()
            assertEquals(emptyList(), lost.answers + lost.sent("cancel"))
        }

    // AC14. Bug caught: a result the user has not read yet turns into "not known" once another plugin runs or the
    // connection is made again.
    @Test
    fun aFinishedResultStaysUntilTheNextScan() =
        runTest {
            val mac = Mac(this)
            mac.openQuestion()
            mac.session.confirm()
            mac.print("Moved 2 of 2 items (1.2 kB) to the Trash.\n")
            mac.done(0)
            val result = MacPhase.Finished("Moved 2 of 2 items (1.2 kB) to the Trash.", true, null)
            mac.client.run("dev.dock.pdf", "pdf", null)
            assertEquals(result, mac.phase)
            mac.done(0)
            mac.client.disconnect()
            mac.connect()
            assertEquals(result, mac.phase)
            mac.session.scan()
            assertEquals(MacPhase.Scanning(null), mac.phase)
        }

    // Bug caught: a result is claimed for a removal whose end nobody saw.
    @Test
    fun aConnectionLostDuringARemovalClaimsNothing() =
        runTest {
            val mac = Mac(this)
            mac.openQuestion()
            mac.session.confirm()
            mac.print("half a result\n")
            mac.connection.close()
            assertEquals(MacPhase.Lost, mac.phase)
            mac.connect()
            mac.client.run("dev.dock.pdf", "pdf", null)
            mac.done(0)
            assertEquals(MacPhase.Lost, mac.phase)
        }

    // AC17. Bug caught: a folder with a space, a comma or a line break is split, trimmed or cleaned, a value is lost, or
    // something is ticked or removed without the list and the yes.
    @Test
    fun findSendsTheFoldersAndLimitsAsTheyAre() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            mac.session.show(MacTab.Large)
            assertEquals(listOf("100", "365"), listOf(mac.ui.minMb, mac.ui.days))
            mac.session.addFolders(listOf("/Users/ada/My Movies, old", "/Volumes/a\nb"))
            mac.session.addFolders(listOf("/Volumes/a\nb", "/tmp/gone"))
            mac.session.removeFolder("/tmp/gone")
            mac.session.setLimits("500", "30")
            mac.session.find()
            assertEquals(
                obj("""{"action":"large","targets":["/Users/ada/My Movies, old","/Volumes/a\nb"],"min_mb":500,"days":30}"""),
                mac.sent("run").single().getValue("inputs"),
            )
            mac.ask(1, "pick", LARGE)
            assertEquals(emptyList(), mac.listed.list.chosen)
            mac.session.tick("2", true)
            mac.session.clean()
            mac.ask(2, "prompt_user", YES_OR_NO)
            assertEquals(listOf("2"), keys(assertIs<MacPhase.Confirming>(mac.ui.shown).rows))
            assertEquals(listOf("""{"keys":["2"]}"""), mac.answers)
        }

    // AC17. Bug caught: a search without a folder or with a limit that mac refuses is sent.
    @Test
    fun findIsOffWithoutAFolderOrWithALimitThatDoesNotFit() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            assertEquals(false, mac.ui.canFind, "no folder")
            mac.session.find()
            mac.session.addFolders(listOf("/Volumes/a"))
            assertEquals(true, mac.ui.canFind)
            for ((minMb, days) in listOf(
                "0" to "30",
                "500" to "0",
                "big" to "30",
                "500" to "",
                "1000001" to "30",
                "-5" to "30",
                "1.5" to "30",
            )) {
                mac.session.setLimits(minMb, days)
                assertEquals(false, mac.ui.canFind, "$minMb MB, $days days")
                mac.session.find()
            }
            assertEquals(emptyList(), mac.sent("run"))
        }

    // AC18. Bug caught: what the user entered is gone after mac refused a folder, or the reason is not shown.
    @Test
    fun aRefusedFolderKeepsWhatTheUserEntered() =
        runTest {
            val mac = Mac(this)
            mac.connect()
            mac.session.show(MacTab.Large)
            mac.session.addFolders(listOf("/Users/ada/Movies", "/Users/ada"))
            mac.session.setLimits("500", "30")
            mac.session.find()
            mac.fail("/Users/ada is the whole home folder")
            assertEquals(MacPhase.Finished("", false, "/Users/ada is the whole home folder"), mac.ui.shown)
            assertEquals(listOf("/Users/ada/Movies", "/Users/ada"), mac.ui.folders)
            assertEquals(listOf("500", "30"), listOf(mac.ui.minMb, mac.ui.days))
        }

    // R19, R22. Bug caught: a search in one tab throws away the open list of the other, or the list shows in both.
    @Test
    fun anOpenListInOneTabBlocksTheOther() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            mac.session.addFolders(listOf("/Volumes/a"))
            mac.session.show(MacTab.Large)
            assertEquals(true, mac.ui.blocked)
            assertEquals(MacPhase.Idle, mac.ui.shown)
            mac.session.find()
            assertTrue("other tab" in mac.notice.orEmpty())
            assertEquals(listOf(1, 0), listOf(mac.sent("run").size, mac.sent("cancel").size))
            mac.session.show(MacTab.Caches)
            assertEquals(listOf("3", "5"), keys(mac.listed.list.chosen))
            mac.session.close()
            mac.done(130)
            mac.session.show(MacTab.Large)
            mac.session.find()
            assertEquals(2, mac.sent("run").size)
        }

    // AC19. Bug caught: the switch is on at the start, the run does not ask for what the switch says, the list or the question
    // does not know it, or the typed word is changed, sent twice or sent when it is empty.
    @Test
    fun aPermanentDeleteSendsTheWordAsItWasTyped() =
        runTest {
            for (typed in listOf("delete", "Delete", " delete ")) {
                val mac = Mac(this)
                assertEquals(false, mac.ui.permanent)
                mac.session.setPermanent(true)
                mac.openList()
                assertEquals(
                    """{"action":"clean","permanent":true}""",
                    mac
                        .sent("run")
                        .single()
                        .getValue("inputs")
                        .toString(),
                )
                assertEquals(true, mac.listed.permanent)
                mac.session.type(typed)
                mac.session.clean()
                mac.ask(2, "prompt_user", FOR_GOOD)
                assertEquals(true, assertIs<MacPhase.Confirming>(mac.phase).permanent)
                mac.session.type(typed)
                mac.session.confirm()
                mac.print("\n$DETAILS\n")
                mac.ask(3, "prompt_user", TYPE_IT)
                assertEquals(MacPhase.Typing("This cannot be undone. Type delete to go on: ", DETAILS, false), mac.phase)
                mac.session.type("")
                mac.session.confirm()
                mac.session.stop()
                assertEquals(2, mac.answers.size, "an empty text is no answer")
                mac.connection.sendDelayMs = 10
                listOf(launch { mac.session.type(typed) }, launch { mac.session.type(typed) }).forEach { it.join() }
                assertEquals(listOf("""{"keys":["3","5"]}""", """{"text":"y"}""", """{"text":"$typed"}"""), mac.answers)
                mac.print("Nothing was removed.\n")
                mac.done(0)
                assertEquals(MacPhase.Finished("Nothing was removed.", true, null), mac.phase)
            }
        }

    // AC19. Bug caught: a word that nobody should be asked for is sent: with the switch off, for a large files run, or when
    // the switch was turned on after the run had started.
    @Test
    fun aTextQuestionWithoutAPermanentRunCancelsIt() =
        runTest {
            suspend fun Mac.askWord() {
                session.tick("2", true)
                session.clean()
                ask(2, "prompt_user", YES_OR_NO)
                session.setPermanent(true)
                session.confirm()
                ask(3, "prompt_user", TYPE_IT)
                session.type("delete")
                assertEquals(MacPhase.Outdated, phase)
                assertEquals(listOf(2, 1), listOf(answers.size, sent("cancel").size))
            }
            val caches = Mac(this)
            caches.openList()
            caches.askWord()

            val large = Mac(this)
            large.connect()
            large.session.setPermanent(true)
            large.session.addFolders(listOf("/Volumes/a"))
            large.session.find()
            assertEquals(
                false,
                "permanent" in
                    large
                        .sent("run")
                        .single()
                        .getValue("inputs")
                        .toString(),
            )
            large.ask(1, "pick", LARGE)
            assertEquals(false, large.listed.permanent)
            large.askWord()
        }

    // AC19 (R24). Bug caught: an open list goes on with the other meaning, or the switch changes while a question is open.
    @Test
    fun theSwitchClosesAnOpenListAndIsFixedDuringAQuestion() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            mac.session.setPermanent(true)
            mac.session.clean()
            assertEquals(MacPhase.Scanning(null), mac.phase)
            assertEquals(1, mac.sent("cancel").size)
            mac.done(130)
            assertEquals(listOf(MacPhase.Closed, true), listOf(mac.phase, mac.ui.permanent))
            mac.session.scan()
            mac.ask(2, "pick", PICK)
            mac.session.clean()
            mac.ask(3, "prompt_user", FOR_GOOD)
            mac.session.setPermanent(false)
            assertEquals(true, mac.ui.permanent)
            assertEquals(true, assertIs<MacPhase.Confirming>(mac.phase).permanent)
            assertEquals(1, mac.answers.size)
        }

    // AC15, AC16 for the word. Bug caught: the word is sent for a list that is out of date, after a cancel or a lost
    // connection; or a run that was stopped before the word shows mac's list as if it had been deleted.
    @Test
    fun theWordIsNotSentLateOrAfterTheEnd() =
        runTest {
            val old = Mac(this)
            old.openWord()
            old.now += TEN_MINUTES
            old.session.type("delete")
            advanceTimeBy(1_001)
            assertEquals(true, assertIs<MacPhase.Typing>(old.phase).outOfDate)
            assertEquals(2, old.answers.size)
            old.session.cancel()
            old.session.type("delete")
            old.done(130)
            assertEquals(MacPhase.Closed, old.phase)
            assertEquals(2, old.answers.size)

            val lost = Mac(this)
            lost.openWord()
            val before = lost.connection
            before.close()
            lost.session.type("delete")
            assertEquals(MacPhase.Lost, lost.phase)
            assertEquals(2, before.sent.count { "\"answer\"" in it })
        }

    // AC20. Bug caught: the bar is not read again after the delete, or shows no space from before.
    @Test
    fun theDiskBarShowsTheSpaceBeforeAndAfterAPermanentDelete() =
        runTest {
            val mac = Mac(this)
            assertEquals(DiskBar(DiskSpace(500 * GB, 80 * GB)), mac.ui.disk)
            mac.openWord()
            mac.session.type("delete")
            mac.free = 83 * GB
            mac.print("deleted: Go\nDeleted 2 of 2 items (3.0 GB).\n")
            mac.done(0)
            assertEquals(DiskBar(DiskSpace(500 * GB, 83 * GB), 80 * GB), mac.ui.disk)

            val wrong = Mac(this)
            wrong.openWord()
            wrong.session.type("Delete")
            wrong.free = 81 * GB
            wrong.print("Nothing was removed.\n")
            wrong.done(0)
            assertEquals(DiskBar(DiskSpace(500 * GB, 81 * GB)), wrong.ui.disk, "a wrong word removes nothing")
        }

    // AC20 (R27). Bug caught: after a move the bar does not say where the space is, or says it after a stop too.
    @Test
    fun theDiskBarQuotesMacAfterAMoveOnly() =
        runTest {
            val mac = Mac(this)
            mac.openQuestion()
            mac.free = 79 * GB
            mac.session.confirm()
            val note = "Moved 2 of 2 items (3.0 GB) to the Trash. The space is freed once you empty the Trash."
            mac.print("\nmoved to the Trash: Go\n$note\n")
            mac.warn("did not stop on cancel; stopped it")
            mac.done(0)
            assertEquals(DiskBar(DiskSpace(500 * GB, 79 * GB), 79 * GB, note), mac.ui.disk)
            mac.free = null
            mac.session.scan()
            mac.ask(2, "pick", PICK)
            assertNull(mac.ui.disk, "a disk that cannot be read has no bar")
            mac.free = 79 * GB
            mac.session.clean()
            mac.ask(3, "prompt_user", YES_OR_NO)
            mac.session.stop()
            mac.print("Nothing was removed.\n")
            mac.done(0)
            assertEquals(DiskBar(DiskSpace(500 * GB, 79 * GB)), mac.ui.disk)
        }

    // AC16. Bug caught: after a lost connection the old list is still offered, or a result is claimed.
    @Test
    fun aLostConnectionEndsTheListWithoutAnAnswer() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            val before = mac.connection
            before.close()
            assertEquals(MacPhase.Lost, mac.phase)
            mac.connect()
            assertEquals(MacPhase.Lost, mac.phase)
            assertTrue((before.sent + mac.connection.sent).none { "answer" in it })
        }

    // R28. Bug caught: what was typed for a plugin that was removed is there again when it is installed again, or its last run
    // is no longer known as its own.
    @Test
    fun aRemovedPluginsInputIsForgottenAndItsLastRunIsNot() =
        runTest {
            val mac = Mac(this)
            mac.openList()
            mac.session.close()
            mac.done(130)
            mac.session.setPermanent(true)
            mac.session.show(MacTab.Large)
            mac.session.addFolders(listOf("/Volumes/a"))
            mac.session.setLimits("500", "30")
            val client = mac.client.state.value
            mac.session.forgetInput()
            val fresh = MacUi()
            val ui = mac.ui
            assertEquals(
                listOf(fresh.permanent, fresh.tab, fresh.folders, fresh.minMb, fresh.days),
                listOf(ui.permanent, ui.tab, ui.folders, ui.minMb, ui.days),
            )
            assertTrue(mac.session.owns(client.run!!.id))
        }
}
