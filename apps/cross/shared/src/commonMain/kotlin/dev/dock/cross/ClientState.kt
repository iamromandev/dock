package dev.dock.cross

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

sealed interface ConnState {
    data class Disconnected(
        val reason: String?,
    ) : ConnState

    data object Connecting : ConnState

    data class Connected(
        val server: String,
        val pickFiles: Boolean = false,
        val allowInstall: Boolean = false,
    ) : ConnState
}

sealed interface RunItem {
    /** [kind] is `output` or `log`; only a log line has a [level]. */
    data class Text(
        val kind: String,
        val text: String,
        val level: String? = null,
    ) : RunItem

    data class Table(
        val id: String,
        val params: JsonObject,
    ) : RunItem

    data class Panel(
        val id: String,
        val title: String,
        val items: List<Pair<String, String>>,
    ) : RunItem

    data class Bar(
        val id: String,
        val params: JsonObject,
    ) : RunItem

    data class Warn(
        val message: String,
    ) : RunItem

    /**
     * The rows of a list screen, which only that screen shows. [files] holds, for each column that an action opens, the
     * path the server confirmed for each row, or null.
     */
    data class Rows(
        val id: String,
        val columns: List<String>,
        val rows: List<List<String>>,
        val files: Map<String, List<String?>> = emptyMap(),
    ) : RunItem
}

data class AskState(
    val ask: Int,
    val method: String,
    val params: JsonObject,
) {
    /** [params] parsed for the UI; not part of equality. */
    val info: AskInfo = AskInfo.parse(method, params)
}

data class DoneInfo(
    val code: Int,
    val error: String?,
    val files: List<ResultFile> = emptyList(),
    val more: Boolean = false,
)

data class RunState(
    val id: String,
    val plugin: String,
    val command: String,
    val items: List<RunItem> = emptyList(),
    val ask: AskState? = null,
    val done: DoneInfo? = null,
)

data class ClientState(
    val conn: ConnState = ConnState.Disconnected(null),
    val plugins: List<PluginInfo> = emptyList(),
    /** The catalog's plugins that are not installed, from the last list. */
    val available: List<AvailablePlugin> = emptyList(),
    /** The ids of the installed plugins, also of those that do not load, so are not in [plugins]. */
    val installed: Set<String> = emptySet(),
    /** How many plugin lists have arrived, so that one equal to the last is still seen. */
    val lists: Int = 0,
    /** The ids of the `list` requests that are not answered yet. */
    val listing: Set<String> = emptySet(),
    /** The ids of those that a list has answered; one that failed or was cut off by the connection is in neither. */
    val listed: Set<String> = emptySet(),
    /** The last change of the installed plugins that was asked for. */
    val change: ChangeState? = null,
    val run: RunState? = null,
    /** Request id -> message; [GENERAL_ERROR] holds errors that carry no id. */
    val errors: Map<String, String> = emptyMap(),
) {
    companion object {
        const val GENERAL_ERROR = ""
    }
}

fun reduce(
    state: ClientState,
    frame: ServerFrame,
): ClientState =
    when (frame) {
        is ServerFrame.Welcome -> state.copy(conn = ConnState.Connected(frame.server, frame.pickFiles, frame.allowInstall))
        is ServerFrame.Plugins -> onList(state, frame)
        is ServerFrame.Ui -> onRun(state, frame.run) { run -> run.withUi(frame.method, frame.params) }
        is ServerFrame.Ask -> onRun(state, frame.run) { it.copy(ask = AskState(frame.ask, frame.method, frame.params)) }
        is ServerFrame.Done -> onRun(state, frame.run) { it.copy(ask = null, done = frame.info()) }
        is ServerFrame.Error -> onError(state, frame)
        is ServerFrame.Changed -> state.changeEnded(frame.id, ChangeEnd.Done(frame.version)) ?: state
        is ServerFrame.Unknown -> state
    }

private fun onList(
    state: ClientState,
    frame: ServerFrame.Plugins,
): ClientState {
    val answered = state.answeredBy(frame)
    return state.copy(
        plugins = frame.plugins,
        available = frame.available,
        installed = frame.installed ?: frame.plugins.map { it.id }.toSet(),
        lists = state.lists + 1,
        listing = state.listing - answered,
        listed = state.listed + answered,
    )
}

/**
 * The open `list` requests that [frame] is an answer to. The server takes them in turn, so a list with the catalog is also
 * new enough for those before it: an older server names no request when it fails to make a list, so they would stay open.
 */
private fun ClientState.answeredBy(frame: ServerFrame.Plugins): Set<String> {
    val id = frame.id?.takeIf { it in listing } ?: return emptySet()
    return if (frame.installed == null) setOf(id) else listing.take(listing.indexOf(id) + 1).toSet()
}

/** Null when [id] is not the change that is under way. */
private fun ClientState.changeEnded(
    id: String?,
    end: ChangeEnd,
): ClientState? = change?.takeIf { it.id == id && it.end == null }?.let { copy(change = it.copy(end = end)) }

private fun ServerFrame.Done.info() = DoneInfo(code, error, files, more)

/** A run the client has just asked for; the server's frames for [id] fill it in. */
fun runStarted(
    state: ClientState,
    id: String,
    plugin: String,
    command: String,
): ClientState = state.copy(run = RunState(id, plugin, command))

/** A change the client has just asked for; the server ends it with `changed` or an `error` for [id]. */
fun changeStarted(
    state: ClientState,
    id: String,
    plugin: String,
    kind: ChangeKind,
): ClientState = state.copy(change = ChangeState(id, plugin, kind))

/** Forgets the error shown for request [id] (use [ClientState.GENERAL_ERROR] for the one without an id). */
fun clearError(
    state: ClientState,
    id: String,
): ClientState = state.copy(errors = state.errors - id)

/** The socket closed or failed: the client is disconnected, and the run and the change, if any, will get no more frames. */
fun connectionLost(state: ClientState): ClientState =
    state.copy(
        conn = ConnState.Disconnected("connection lost"),
        run = state.run?.let { if (it.done == null) it.copy(ask = null, done = DoneInfo(-1, "connection lost")) else it },
        listing = emptySet(),
        change = state.change?.let { if (it.end == null) it.copy(end = ChangeEnd.Lost) else it },
    )

private inline fun onRun(
    state: ClientState,
    id: String,
    change: (RunState) -> RunState,
): ClientState {
    val run = state.run
    return if (run == null || run.id != id) state else state.copy(run = change(run))
}

private fun onError(
    state: ClientState,
    e: ServerFrame.Error,
): ClientState =
    when (e.code) {
        "auth" -> {
            state.copy(conn = ConnState.Disconnected("authentication failed"))
        }

        "version" -> {
            state.copy(conn = ConnState.Disconnected("version not supported: ${e.message}"))
        }

        else -> {
            // whoever shows the change shows its reason too, so it is not among the errors
            state.changeEnded(e.id, ChangeEnd.Refused(e.code, e.message)) ?: run {
                val key = e.id ?: ClientState.GENERAL_ERROR
                val refused = state.run?.takeIf { it.id == e.id && it.done == null }
                state.copy(
                    errors = state.errors + (key to e.message),
                    run = if (refused != null) null else state.run,
                    listing = state.listing - key,
                )
            }
        }
    }

private fun RunState.withUi(
    method: String,
    p: JsonObject,
): RunState =
    when (method) {
        "output" -> copy(items = items + RunItem.Text(method, p.str("text") ?: ""))
        "log" -> copy(items = items + RunItem.Text(method, p.str("message") ?: "", p.str("level")))
        "table" -> upsert(p.str("id")) { RunItem.Table(it, p) }
        "bar" -> upsert(p.str("id")) { RunItem.Bar(it, p) }
        "panel" -> upsert(p.str("id")) { RunItem.Panel(it, p.str("title") ?: "", p.pairs("items")) }
        "warn" -> copy(items = items + RunItem.Warn(p.str("message") ?: ""))
        "clear" -> remove(p.str("id"), p.str("kind"))
        "rows" -> rowsItem(p)?.let { item -> upsert(item.id) { item } } ?: this
        else -> this
    }

/** Removes the live item of class [kind] (bar, table or panel) with [id]; anything else is a no-op. */
private fun RunState.remove(
    id: String?,
    kind: String?,
): RunState {
    val type =
        when (kind) {
            "bar" -> RunItem.Bar::class
            "table" -> RunItem.Table::class
            "panel" -> RunItem.Panel::class
            else -> return this
        }
    return copy(items = items.filterNot { it::class == type && it.liveId() == id })
}

/** Live items (bar, table, panel) are updated in place by id, so an update stream does not grow the list. */
private fun RunState.upsert(
    id: String?,
    make: (String) -> RunItem,
): RunState {
    if (id == null) return this
    val item = make(id)
    val at = items.indexOfFirst { it::class == item::class && it.liveId() == id }
    return copy(items = if (at < 0) items + item else items.toMutableList().also { it[at] = item })
}

private fun RunItem.liveId(): String? =
    when (this) {
        is RunItem.Table -> id
        is RunItem.Bar -> id
        is RunItem.Panel -> id
        is RunItem.Rows -> id
        else -> null
    }

/** Null unless every row has one string per column. */
private fun rowsItem(p: JsonObject): RunItem.Rows? {
    val id = p.str("id") ?: return null
    val columns = strings(p["columns"]) ?: return null
    val rows = (p["rows"] as? JsonArray)?.map { row -> strings(row)?.takeIf { it.size == columns.size } ?: return null } ?: return null
    val files =
        (p["files"] as? JsonObject).orEmpty().entries.mapNotNull { (column, paths) ->
            // a list of another length could give a row the file of another one
            val all = (paths as? JsonArray)?.takeIf { it.size == rows.size } ?: return@mapNotNull null
            column to all.map { (it as? JsonPrimitive)?.takeIf { path -> path.isString }?.content }
        }
    return RunItem.Rows(id, columns, rows, files.toMap())
}

private fun strings(e: JsonElement?): List<String>? =
    (e as? JsonArray)?.map { (it as? JsonPrimitive)?.takeIf { s -> s.isString }?.content ?: return null }

private fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content

private fun JsonObject.pairs(key: String): List<Pair<String, String>> =
    (this[key] as? JsonArray).orEmpty().mapNotNull { row ->
        val cells = (row as? JsonArray)?.map { (it as? JsonPrimitive)?.content ?: it.toString() }
        if (cells != null && cells.size == 2) cells[0] to cells[1] else null
    }
