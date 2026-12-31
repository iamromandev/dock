package dev.dock.cross

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.joinAll
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

@OptIn(ExperimentalCoroutinesApi::class)
class DockClientTest {
    private val welcome = """{"type":"welcome","version":2,"server":"0.1.0"}"""

    private fun obj(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

    private fun TestScope.client(transport: FakeTransport) = DockClient(transport, CoroutineScope(UnconfinedTestDispatcher(testScheduler)))

    private fun answering(reply: String) = FakeTransport { text -> if (obj(text)["type"]!!.jsonPrimitive.content == "hello") push(reply) }

    // AC12 (part). Bug caught: hello is malformed, or the token leaks into state or toString output.
    @Test
    fun handshakeSendsHelloAndTheTokenStaysOutOfState() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("127.0.0.1", 7464, "s3cret-token")
            assertEquals("ws://127.0.0.1:7464", transport.url)
            assertEquals(obj("""{"type":"hello","version":2,"token":"s3cret-token"}"""), obj(transport.connection!!.sent.single()))
            assertEquals(ConnState.Connected("0.1.0"), c.state.value.conn)
            assertFalse("s3cret-token" in c.state.value.toString())
            assertFalse("s3cret-token" in c.toString())
        }

    // file-picker AC17, R18. Bug caught: the picked paths are not sent, are sent as inputs, or an empty `picked` is sent.
    @Test
    fun aRunSendsItsPickedFilesAndLeavesOutAnEmptyPicked() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            var seen: String? = null
            val first = c.run("p", "c", null, mapOf("subs" to listOf("/a/x.srt", "/b/x.srt"))) { seen = it }!!
            transport.connection!!.push("""{"type":"done","run":"$first","code":0}""")
            val second = c.run("p", "c", null, emptyMap())!!
            val sent =
                transport.connection!!
                    .sent
                    .drop(1)
                    .map { obj(it) }
            assertEquals(first, seen)
            assertEquals(
                obj("""{"type":"run","id":"$first","plugin":"p","command":"c","picked":{"subs":["/a/x.srt","/b/x.srt"]}}"""),
                sent[0],
            )
            assertEquals(obj("""{"type":"run","id":"$second","plugin":"p","command":"c"}"""), sent[1])
        }

    // AC2. Bug caught: a rejected token leaves connect hanging or the client looking connected.
    @Test
    fun authErrorLeavesTheClientDisconnected() =
        runTest {
            val c = client(answering("""{"type":"error","code":"auth","message":"wrong or missing token"}"""))
            c.connect("127.0.0.1", 7464, "bad")
            assertEquals(ConnState.Disconnected("authentication failed"), c.state.value.conn)
        }

    // Bug caught: an unreachable server throws out of connect instead of showing as disconnected.
    @Test
    fun unreachableServerIsDisconnectedWithAReason() =
        runTest {
            val t = FakeTransport().also { it.failWith = RuntimeException("refused") }
            val c = client(t)
            c.connect("127.0.0.1", 1, "t")
            val conn = c.state.value.conn
            assertIs<ConnState.Disconnected>(conn)
            assertTrue("refused" in conn.reason!!)
        }

    // Bug caught: list/run/answer/cancel frames carry the wrong ids or fields.
    @Test
    fun listRunAnswerAndCancelAreEncodedWithTheirIds() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            val conn = transport.connection!!
            val listId = c.list()
            val runId = c.run("dev.dock.probe", "exitcode", buildJsonObject { put("code", 3) })!!
            c.answer(7, buildJsonObject { put("value", "x") })
            c.cancel()
            val sent = conn.sent.drop(1).map { obj(it) }
            assertEquals(obj("""{"type":"list","id":"$listId"}"""), sent[0])
            assertEquals(
                obj("""{"type":"run","id":"$runId","plugin":"dev.dock.probe","command":"exitcode","inputs":{"code":3}}"""),
                sent[1],
            )
            assertEquals(obj("""{"type":"answer","ask":7,"result":{"value":"x"}}"""), sent[2])
            assertEquals(obj("""{"type":"cancel","run":"$runId"}"""), sent[3])
            assertTrue(listId != runId)
            assertEquals(
                runId,
                c.state.value.run!!
                    .id,
            )
        }

    // R7. Bug caught: the client drops the request for the catalog on the way to the socket.
    @Test
    fun aListCanAskForTheCatalog() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            val id = c.list(catalog = true)
            assertEquals(obj("""{"type":"list","id":"$id","catalog":true}"""), obj(transport.connection!!.sent.last()))
        }

    // AC15, AC16, R14. Bug caught: a change is sent with other fields than the server takes, a program that nobody allowed is
    // in it, or a second click sends a second one.
    @Test
    fun oneChangeAtATimeIsSentWithExactlyWhatWasAllowed() =
        runTest {
            val transport = answering("""{"type":"welcome","version":2,"server":"0.1.0","allow_install":true}""")
            val c = client(transport)
            assertNull(c.install("p", "1", emptyList(), null), "not connected")
            c.connect("h", 1, "t")
            assertEquals(ConnState.Connected("0.1.0", allowInstall = true), c.state.value.conn)
            val conn = transport.connection!!
            val program = ProgramInfo("serve 'a b'", 2000)

            val first = c.install("p", "1.1.0", listOf("perm:network", "env:A"), program, ChangeKind.Update)!!
            assertEquals(ChangeState(first, "p", ChangeKind.Update), c.state.value.change)
            assertNull(c.install("q", "1", emptyList(), null))
            assertNull(c.approve("q", program))
            conn.push("""{"type":"changed","id":"$first","plugin":"p","version":"1.1.0"}""")
            val second = c.install("q", "1", emptyList(), null)!!
            conn.push("""{"type":"error","id":"$second","code":"stale","message":"m"}""")
            val third = c.approve("p", program)!!
            assertNull(c.remove("q"))
            conn.push("""{"type":"changed","id":"$third","plugin":"p","version":"1.1.0"}""")
            val fourth = c.remove("p")
            assertEquals(ChangeState("$fourth", "p", ChangeKind.Remove), c.state.value.change)

            val sent = """{"command":"serve 'a b'","port":2000}"""
            assertEquals(
                listOf(
                    """{"type":"install","id":"$first","plugin":"p","version":"1.1.0","grants":["perm:network","env:A"],"program":$sent}""",
                    """{"type":"install","id":"$second","plugin":"q","version":"1","grants":[]}""",
                    """{"type":"approve","id":"$third","plugin":"p","program":$sent}""",
                    """{"type":"remove","id":"$fourth","plugin":"p"}""",
                ).map(::obj),
                conn.sent.drop(1).map(::obj),
            )
        }

    // Edge case "the connection drops during a change". Bug caught: connecting again forgets that nobody knows how the change
    // ended, or keeps the reason of an old refusal.
    @Test
    fun aLostChangeIsStillKnownAfterConnectingAgain() =
        runTest {
            val c = client(answering(welcome))
            c.connect("h", 1, "t")
            c.install("p", "1", emptyList(), null)
            c.connect("h", 1, "t")
            assertEquals(
                ChangeEnd.Lost,
                c.state.value.change
                    ?.end,
            )
            c.clearChange()
            assertNull(c.state.value.change)
        }

    // R20. Bug caught: the list that shows the result of a change is taken for one that was asked for before it.
    @Test
    fun aListRequestIsOpenUntilItsOwnAnswer() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            val (old, new) = listOf(c.list(), c.list(catalog = true))
            transport.connection!!.push("""{"type":"plugins","id":"$old","plugins":[]}""")
            assertEquals(setOf(new), c.state.value.listing)
            transport.connection!!.push("""{"type":"error","id":"$new","code":"internal","message":"m"}""")
            assertEquals(emptySet(), c.state.value.listing)
        }

    // Bug caught: an answer or cancel meant for one run reaches the question of another, for example after a reconnect.
    @Test
    fun answerRunAndCancelOnlyReachTheRunTheyName() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            val runId = c.run("p", "c", null)!!
            transport.connection!!.push("""{"type":"ask","run":"$runId","ask":7,"method":"prompt_user","params":{"prompt":"?"}}""")
            c.answerRun("other", 7, buildJsonObject { put("text", "y") })
            c.answerRun(runId, 6, buildJsonObject { put("text", "y") })
            c.cancel("other")
            assertEquals(2, transport.connection!!.sent.size, "only hello and run")
            repeat(2) { c.answerRun(runId, 7, buildJsonObject { put("text", "n") }) }
            c.cancel(runId)
            assertEquals(
                listOf(obj("""{"type":"answer","ask":7,"result":{"text":"n"}}"""), obj("""{"type":"cancel","run":"$runId"}""")),
                transport.connection!!
                    .sent
                    .drop(2)
                    .map { obj(it) },
            )
        }

    // Bug caught: server frames after the handshake are not reduced into state; a closed socket is not noticed.
    @Test
    fun framesAreReducedAndAClosedSocketDisconnects() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            val runId = c.run("p", "c", null)!!
            transport.connection!!.push("""{"type":"ui","run":"$runId","method":"output","params":{"text":"hi"}}""")
            assertEquals(
                listOf(RunItem.Text("output", "hi")),
                c.state.value.run!!
                    .items,
            )
            transport.connection!!.close()
            assertIs<ConnState.Disconnected>(c.state.value.conn)
            assertTrue(
                c.state.value.run!!
                    .done != null,
            )
            assertNull(
                c.state.value.run!!
                    .ask,
            )
        }

    // Bug caught: a second run replaces the active one, so the server's busy error then wipes the first run's UI.
    @Test
    fun runIsRefusedWhileAnotherRunIsActive() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            val first = c.run("p", "c", null)!!
            assertNull(c.run("p", "c2", null))
            assertEquals(1, transport.connection!!.sent.count { "\"run\"" in it && "\"type\":\"run\"" in it })
            assertEquals(
                first,
                c.state.value.run!!
                    .id,
            )
            transport.connection!!.push("""{"type":"done","run":"$first","code":0}""")
            assertTrue(c.run("p", "c3", null) != null, "a finished run no longer blocks a new one")
        }

    // Bug caught: overlapping sends reach the socket (java.net.http.WebSocket rejects them).
    @Test
    fun sendsAreSerialised() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            transport.connection!!.sendDelayMs = 10
            val jobs =
                listOf(
                    launch { c.run("p", "c", null) },
                    launch { c.answer(1, buildJsonObject { put("text", "x") }) },
                    launch { c.cancel() },
                    launch { c.list() },
                )
            jobs.joinAll()
            assertEquals(4, transport.connection!!.sent.size - 1)
            assertTrue(jobs.none { it.isCancelled })
        }

    // Bug caught: a failed send marks the client disconnected but leaves the socket open and referenced.
    @Test
    fun failedSendClosesTheConnection() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            transport.connection!!.failSend = RuntimeException("broken pipe")
            c.list()
            assertTrue(transport.connection!!.closed)
            assertIs<ConnState.Disconnected>(c.state.value.conn)
            transport.connection!!.failSend = null
            c.list()
            assertEquals(1, transport.connection!!.sent.size, "nothing is sent after the connection was dropped")
        }

    // Bug caught: request ids collide when list() is called from several threads.
    @Test
    fun requestIdsAreUniqueUnderConcurrentCalls() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            val ids = withContext(Dispatchers.Default) { (1..200).map { async { c.list() } }.awaitAll() }
            assertEquals(200, ids.toSet().size)
        }

    // Bug caught: disconnecting mid-run leaves the run looking live or the socket open.
    @Test
    fun disconnectMidRunEndsTheRunAndClosesTheSocket() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            c.run("p", "c", null)
            c.disconnect()
            assertTrue(transport.connection!!.closed)
            assertNotNull(
                c.state.value.run!!
                    .done,
            )
            assertEquals(ConnState.Disconnected(null), c.state.value.conn)
        }

    // Bug caught: clearing an error does not reach the client's state.
    @Test
    fun clearErrorRemovesItFromState() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            transport.connection!!.push("""{"type":"error","id":"q","code":"internal","message":"m"}""")
            assertEquals(mapOf("q" to "m"), c.state.value.errors)
            c.clearError("q")
            assertTrue(
                c.state.value.errors
                    .isEmpty(),
            )
        }

    // Bug caught: a listener that fails ends the reading of the socket, which looks like a lost connection.
    @Test
    fun aListenerThatFailsDoesNotEndTheConnection() =
        runTest {
            val transport = answering(welcome)
            val c = client(transport)
            c.connect("h", 1, "t")
            val id = c.run("p", "c", null, heard = { _, _ -> error("broken listener") })!!
            transport.connection!!.push("""{"type":"ui","run":"$id","method":"output","params":{"text":"a"}}""")
            transport.connection!!.push("""{"type":"done","run":"$id","code":0}""")
            assertIs<ConnState.Connected>(c.state.value.conn)
            assertEquals(
                DoneInfo(0, null),
                c.state.value.run
                    ?.done,
            )
        }
}
