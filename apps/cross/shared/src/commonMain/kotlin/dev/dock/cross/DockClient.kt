package dev.dock.cross

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.flow.updateAndGet
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonObject
import kotlin.concurrent.Volatile

/**
 * One connection to a dock server: sends requests, reduces every frame it receives into [state].
 * The token is only ever put into the hello frame; it is not kept, and no state or message holds it.
 */
class DockClient(
    private val transport: Transport,
    private val scope: CoroutineScope,
) {
    private val mutable = MutableStateFlow(ClientState())
    val state: StateFlow<ClientState> = mutable

    @Volatile
    private var connection: Connection? = null

    /** Who hears of each frame for one run, see [run]. */
    @Volatile
    private var watcher: Pair<String, (String, ClientState) -> Unit>? = null

    /** Held around every send, so the socket sees one send at a time; it also guards [nextId]. */
    private val sendLock = Mutex()
    private var nextId = 0

    /** Connects and says hello; returns once the server has welcomed or rejected us ([state] tells which). */
    suspend fun connect(
        host: String,
        port: Int,
        token: String,
    ) {
        disconnect()
        // nobody told how a lost change ended, which the new connection does not tell either
        mutable.update { ClientState(conn = ConnState.Connecting, change = it.change?.takeIf { c -> c.end == ChangeEnd.Lost }) }
        val conn =
            try {
                transport.connect("ws://$host:$port")
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                mutable.update { it.copy(conn = ConnState.Disconnected(e.message ?: "could not connect")) }
                return
            }
        connection = conn
        scope.launch {
            try {
                conn.incoming.collect { text ->
                    val frame = Protocol.decode(text)
                    // taken first: once the frame shows that the run has ended, another one may replace the watcher
                    val watching = watcher
                    val after = mutable.updateAndGet { reduce(it, frame) }
                    try {
                        watching?.let { (run, heard) -> heard(run, after) }
                    } catch (e: CancellationException) {
                        throw e
                    } catch (_: Exception) {
                        // a listener that fails must not end the reading of the socket
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // a failed socket ends the same way as a closed one
            }
            if (connection === conn) mutable.update { if (it.conn is ConnState.Disconnected) it else connectionLost(it) }
        }
        if (!sendLock.withLock { trySend(conn, ClientFrame.hello(token)) }) return
        val answered = withTimeoutOrNull(HANDSHAKE_TIMEOUT_MS) { mutable.first { it.conn !is ConnState.Connecting } }
        if (answered == null) mutable.update { it.copy(conn = ConnState.Disconnected("no answer from the server")) }
        if (mutable.value.conn !is ConnState.Connected) conn.close()
    }

    /**
     * Asks for the plugin list, with [catalog] also for what the catalog offers; returns the request id the `plugins`
     * reply carries.
     */
    suspend fun list(catalog: Boolean = false): String =
        sendLock.withLock {
            newId().also { id ->
                mutable.update { if (it.conn is ConnState.Connected) it.copy(listing = it.listing + id) else it }
                sendLocked(ClientFrame.list(id, catalog))
            }
        }

    /**
     * Starts a run; returns its id, which keys the run's frames and any error for it. Returns null, sending nothing,
     * while another run is still active (the server allows one run per connection). [starting] gets the id before
     * [state] shows the run, so that its owner knows it from the first moment. [picked] holds the full paths of the files
     * chosen for an input, only for a server that [ConnState.Connected.pickFiles]. [heard] gets the run's id and the state
     * after each frame from then on until another run starts, so that nothing of the run is lost when one follows at once.
     * [wanted] is asked right before the run is sent, after any wait for the socket; a no returns null too.
     */
    suspend fun run(
        plugin: String,
        command: String,
        inputs: JsonObject?,
        picked: Map<String, List<String>> = emptyMap(),
        heard: ((String, ClientState) -> Unit)? = null,
        wanted: () -> Boolean = { true },
        starting: (String) -> Unit = {},
    ): String? =
        sendLock.withLock {
            val active = mutable.value.run
            if (active != null && active.done == null) return@withLock null
            if (!wanted()) return@withLock null
            val id = newId()
            starting(id)
            watcher = heard?.let { id to it }
            mutable.update { runStarted(it, id, plugin, command) }
            sendLocked(ClientFrame.run(id, plugin, command, inputs, picked))
            id
        }

    /**
     * Installs or updates [plugin] as the user was shown it; returns the request's id, which [ClientState.change] carries.
     * Returns null, sending nothing, while another change is under way (the server allows one per connection) or without
     * a connection. [program] is the plugin's own one, only when the user allowed it.
     */
    suspend fun install(
        plugin: String,
        version: String,
        grants: List<String>,
        program: ProgramInfo?,
        kind: ChangeKind = ChangeKind.Install,
    ): String? = change(plugin, kind) { ClientFrame.install(it, plugin, version, grants, program) }

    /** Approves the own [program] of an installed plugin; else as [install]. */
    suspend fun approve(
        plugin: String,
        program: ProgramInfo,
    ): String? = change(plugin, ChangeKind.Approve) { ClientFrame.approve(it, plugin, program) }

    /** Removes an installed [plugin]; else as [install]. */
    suspend fun remove(plugin: String): String? = change(plugin, ChangeKind.Remove) { ClientFrame.remove(it, plugin) }

    private suspend fun change(
        plugin: String,
        kind: ChangeKind,
        frame: (String) -> String,
    ): String? =
        sendLock.withLock {
            val id = newId()
            mutable.update {
                val free = it.conn is ConnState.Connected && (it.change == null || it.change.end != null)
                if (free) changeStarted(it, id, plugin, kind) else it
            }
            if (mutable.value.change?.id != id) return@withLock null
            sendLocked(frame(id))
            id
        }

    suspend fun answer(
        ask: Int,
        result: JsonObject,
    ) {
        mutable.update { s -> s.copy(run = s.run?.let { if (it.ask?.ask == ask) it.copy(ask = null) else it }) }
        sendLock.withLock { sendLocked(ClientFrame.answer(ask, result)) }
    }

    /**
     * Answers [ask] only while [run] is still the active run and waits for that answer; else sends nothing. Checked
     * when the socket is free, so a slow send cannot carry the answer over to another run's question.
     */
    suspend fun answerRun(
        run: String,
        ask: Int,
        result: JsonObject,
    ) {
        sendLock.withLock {
            val active = mutable.value.run
            if (active?.id != run || active.ask?.ask != ask) return
            mutable.update { s -> s.copy(run = s.run?.let { if (it.id == run && it.ask?.ask == ask) it.copy(ask = null) else it }) }
            sendLocked(ClientFrame.answer(ask, result))
        }
    }

    /** Cancels the active run, if there is one and it is [only] (any run when null); the server ends it with `done`. */
    suspend fun cancel(only: String? = null) {
        sendLock.withLock {
            val run = mutable.value.run ?: return
            if (run.done == null && (only == null || run.id == only)) sendLocked(ClientFrame.cancel(run.id))
        }
    }

    fun clearError(id: String) {
        mutable.update { clearError(it, id) }
    }

    /** Forgets how the last change ended. */
    fun clearChange() {
        mutable.update { if (it.change?.end == null) it else it.copy(change = null) }
    }

    fun disconnect() {
        val conn = connection ?: return
        connection = null
        conn.close()
        mutable.update { if (it.conn is ConnState.Disconnected) it else connectionLost(it).copy(conn = ConnState.Disconnected(null)) }
    }

    private fun newId(): String = "req-${++nextId}"

    private suspend fun sendLocked(text: String) {
        val conn = connection ?: return
        if (mutable.value.conn is ConnState.Connected) trySend(conn, text)
    }

    private suspend fun trySend(
        conn: Connection,
        text: String,
    ): Boolean =
        try {
            conn.send(text)
            true
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            if (connection === conn) connection = null
            conn.close()
            mutable.update { if (it.conn is ConnState.Disconnected) it else connectionLost(it) }
            false
        }

    private companion object {
        const val HANDSHAKE_TIMEOUT_MS = 10_000L
    }
}
