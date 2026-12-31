package dev.dock.cross

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** One row of a table: its cells by column name, and by column the files that the server confirmed. */
data class ListRow(
    val values: Map<String, String>,
    val files: Map<String, String> = emptyMap(),
)

/** The levels of the log lines that the screen shows; an error line that is the reason of a failure is shown as that. */
private val SHOWN_LEVELS = setOf("warn", "warning", "error")

sealed interface ListPhase {
    data object Idle : ListPhase

    data class Running(
        val bar: RunItem.Bar?,
    ) : ListPhase

    /** A button question with a clock, which counts on from [base] seconds as of the time [since]. */
    data class Clock(
        val message: String,
        val label: String,
        val cancel: String?,
        val base: Double,
        val since: Long,
    ) : ListPhase {
        /** The whole seconds to show at the time [now], in milliseconds as [since] is. */
        fun seconds(now: Long): Long = (base + (now - since) / 1000.0).toLong()
    }

    data class Failed(
        val message: String,
    ) : ListPhase
}

/**
 * What the list screen shows. [tables] holds only those whose rows have arrived, so an absent one is new and an empty one
 * had no result. [suggestions] are those of a filter that hold what is typed in it. [busy] while any run is active, also
 * one of another plugin. [notice] says why a press did nothing. [results] belong to the run [resultsRun].
 */
data class ListUi(
    val tab: Int = 0,
    val text: String = "",
    val filters: Map<String, String> = emptyMap(),
    val suggestions: Map<String, List<String>> = emptyMap(),
    val tables: Map<String, List<ListRow>> = emptyMap(),
    val unexpected: Boolean = false,
    val phase: ListPhase = ListPhase.Idle,
    val busy: Boolean = false,
    val canSearch: Boolean = false,
    val warnings: List<String> = emptyList(),
    val notice: String? = null,
    val results: List<ResultFile> = emptyList(),
    val more: Boolean = false,
    val resultsRun: String? = null,
)

/**
 * The logic of one plugin's list screen: what the user typed, the rows and the outcome of its own runs, and what may be
 * sent. It reads nothing of a run it did not start, and it answers a question only on [press].
 *
 * The start run, a tab's run and suggestions run in the background: they wait while a run is active, the plugin is being
 * changed or the screen is out of sight. A run of suggestions does not count as busy: an action cancels it and starts
 * once it has ended.
 */
class ListSession(
    val plugin: String,
    val app: AppSpec,
    private val client: DockClient,
    private val scope: CoroutineScope,
    private val now: () -> Long,
) {
    /** A search is an action of the user that also shows the first tab. */
    private enum class Kind { Start, Open, Suggest, Search, Action }

    private val Kind.asked: Boolean get() = this == Kind.Search || this == Kind.Action

    /** A run that is asked for; [filter] is the one that a suggestion run is for. */
    private class Request(
        val kind: Kind,
        val inputs: JsonObject,
        val filter: String? = null,
    )

    /** The last run that was started; [before] are the warnings that stay unless it has its own. */
    private data class Current(
        val id: String,
        val request: Request,
        val before: List<String>,
        val ended: Boolean = false,
    )

    private data class Table(
        val source: RunItem.Rows,
        val rows: List<ListRow>,
    )

    private data class Asked(
        val run: String,
        val ask: Int,
        val phase: ListPhase.Clock,
    )

    /** [run] is the one that the text is about: it is shown while that run is active. */
    private data class Notice(
        val text: String,
        val run: String? = null,
    )

    private data class Own(
        val visible: Boolean = false,
        val started: Boolean = false,
        val tab: Int = 0,
        val text: String = "",
        val filters: Map<String, String> = emptyMap(),
        /** The background runs that wait. */
        val queue: List<Request> = emptyList(),
        /** The last action that was asked for while suggestions loaded; it starts once that run has ended. */
        val pending: Request? = null,
        val current: Current? = null,
        val runs: Set<String> = emptySet(),
        val tables: Map<String, Table> = emptyMap(),
        /** The tables that last came with other columns than declared. */
        val unexpected: Set<String> = emptySet(),
        val clock: Asked? = null,
        val warnings: List<String> = emptyList(),
        val error: String? = null,
        val failed: Request? = null,
        val notice: Notice? = null,
        val results: DoneInfo? = null,
        val resultsRun: String? = null,
    )

    private val own = MutableStateFlow(Own())
    private val mutable = MutableStateFlow(ListUi())
    val state: StateFlow<ListUi> = mutable

    init {
        scope.launch { merge(client.state, own).collect { refresh() } }
        scope.launch { merge(client.state, own).collect { startWaiting() } }
    }

    /** Whether the screen is in sight. The first time on a connection this asks for the start run. */
    fun show(visible: Boolean) {
        val start = app.start?.let { request(Kind.Start, it) }
        own.update {
            if (!visible) {
                it.copy(visible = false, pending = null, queue = it.queue.filterNot { r -> r.kind == Kind.Suggest })
            } else {
                val wanted = start != null && !it.started && it.queue.none { r -> r.kind == Kind.Start }
                it.copy(visible = true, queue = if (wanted) listOf(start) + it.queue else it.queue)
            }
        }
    }

    /** [state] holds the text on return: a text field that is bound to it would else lose characters. */
    fun type(text: String) {
        own.update { it.copy(text = text, notice = null) }
        refresh()
    }

    fun filter(
        name: String,
        text: String,
    ) {
        own.update { it.copy(filters = it.filters + (name to text), notice = null) }
        refresh()
    }

    /** Loads the suggestions of the filter [name], unless they are here or on their way. */
    fun useFilter(name: String) {
        val suggest = app.filters[name]?.suggest ?: return
        val load = request(Kind.Suggest, suggest.run, name) ?: return
        own.update {
            val coming =
                it.queue.any { r -> r.filter == name } || it.current
                    ?.takeUnless { c -> c.ended }
                    ?.request
                    ?.filter == name
            if (suggest.table in it.tables || coming) it else it.copy(queue = it.queue + load)
        }
    }

    /** Chooses a tab; the run of another tab no longer waits. */
    fun choose(tab: Int) {
        val spec = app.tabs.getOrNull(tab) ?: return
        val open = spec.openRun?.let { request(Kind.Open, it) }
        own.update {
            val (start, others) = it.queue.filterNot { r -> r.kind == Kind.Open }.partition { r -> r.kind == Kind.Start }
            it.copy(tab = tab, queue = start + listOfNotNull(open) + others, notice = null)
        }
    }

    fun search() {
        val search = app.search ?: return
        val command = command() ?: return
        val mine = own.value
        if (!canSearch(mine, command)) return
        act(Kind.Search, fillRun(search.run, typed(mine), command, drop = true))
    }

    /** A click or a button, with the values of its [row]; none for a button of a whole list. */
    fun run(
        action: RowAction.Run,
        row: Map<String, String>,
    ) {
        val command = command() ?: return
        act(Kind.Action, fillRun(action.inputs, row, command, drop = false))
    }

    /** Starts the run that failed last once more, with the same inputs. */
    fun retry() {
        // a failed background run is now one that the user asks for
        own.value.failed?.let { start(if (it.kind == Kind.Search) Kind.Search else Kind.Action, it.inputs) }
    }

    /** Presses the button of the clock. It answers only the question of the run whose clock is shown. */
    suspend fun press() {
        val asked = own.value.clock ?: return
        client.answerRun(asked.run, asked.ask, AskAnswer.prompt(""))
    }

    /** Cancels its own run, if one is active. */
    suspend fun cancel() {
        val current = own.value.current?.takeUnless { it.ended } ?: return
        client.cancel(current.id)
    }

    /** What [clock] shows now, by the time that its [ListPhase.Clock.since] is from. */
    fun seconds(clock: ListPhase.Clock): Long = clock.seconds(now())

    fun owns(run: String): Boolean = run in own.value.runs

    private fun command(): CommandInfo? =
        client.state.value.plugins
            .firstOrNull { it.id == plugin }
            ?.commands
            ?.firstOrNull { it.name == app.command }

    /** A background run, whose inputs hold no placeholders. */
    private fun request(
        kind: Kind,
        run: JsonObject,
        filter: String? = null,
    ): Request? {
        val command = command() ?: return null
        val filled = fillRun(run, emptyMap(), command, drop = false) as? Filled.Ready ?: return null
        return Request(kind, filled.inputs, filter)
    }

    /** The values of the search box and of every filter, by their placeholder names. */
    private fun typed(mine: Own): Map<String, String> =
        app.filters.keys.associateWith { mine.filters[it].orEmpty() } + ("text" to mine.text)

    private fun canSearch(
        mine: Own,
        command: CommandInfo,
    ): Boolean {
        val search = app.search ?: return false
        val values = typed(mine)
        return values.values.any { it.isNotBlank() } && fillRun(search.run, values, command, drop = true) != Filled.Missing
    }

    private fun act(
        kind: Kind,
        filled: Filled,
    ) {
        when (filled) {
            is Filled.Ready -> start(kind, filled.inputs)
            is Filled.NotANumber -> say("\"${filled.input}\" must be a whole number.")
            Filled.Missing -> say("A value that this needs is missing.")
        }
    }

    private fun say(
        text: String,
        run: String? = null,
    ) = own.update { it.copy(notice = Notice(text, run)) }

    /**
     * A run that the user asked for. While a run is active it is refused, except for a load of suggestions of this screen,
     * which is cancelled so that the run can start after it.
     */
    private fun start(
        kind: Kind,
        inputs: JsonObject,
    ) {
        val request = Request(kind, inputs)
        val active =
            client.state.value.run
                ?.takeIf { it.done == null }
        if (active != null) {
            if (!defer(request, active)) refuse(active)
            return
        }
        scope.launch {
            if (send(request) != null) return@launch
            // another run got in between
            val other =
                client.state.value.run
                    ?.takeIf { it.done == null }
            if (other == null) {
                say("Another run got in first. Try again.")
            } else if (!defer(request, other)) {
                refuse(other)
            }
        }
    }

    /** Takes [request] to start after [active], when that is this screen's load of suggestions; drops it once that was left. */
    private fun defer(
        request: Request,
        active: RunState,
    ): Boolean {
        if (!loads(own.value, active)) return false
        own.update { if (it.visible) it.copy(pending = request, notice = null) else it }
        scope.launch { client.cancel(active.id) }
        return true
    }

    private fun loads(
        mine: Own,
        run: RunState,
    ): Boolean = mine.current?.let { it.id == run.id && it.request.kind == Kind.Suggest } == true

    /** Said for its own run too, which may have started just before the press and not be shown yet. */
    private fun refuse(active: RunState) = say("${active.plugin} is still running. Wait for it or cancel it first.", active.id)

    private suspend fun send(
        request: Request,
        wanted: () -> Boolean = { true },
    ): String? =
        client.run(plugin, app.command, request.inputs, heard = ::heard, wanted = wanted) { id ->
            own.update { started(it, id, request) }
        }

    private fun started(
        mine: Own,
        id: String,
        request: Request,
    ): Own {
        // the results of a search would land out of sight, and the run of the tab that is left would replace them
        val leaves = request.kind == Kind.Search && mine.tab != 0
        val next =
            mine.copy(
                started = mine.started || request.kind == Kind.Start,
                tab = if (request.kind == Kind.Search) 0 else mine.tab,
                queue = mine.queue.filterNot { it === request || (leaves && it.kind == Kind.Open) },
                pending = if (request.kind.asked) null else mine.pending,
                current = Current(id, request, if (request.kind.asked) emptyList() else mine.warnings),
                runs = mine.runs + id,
            )
        if (!request.kind.asked) return next
        return next.copy(
            unexpected = emptySet(),
            clock = null,
            warnings = emptyList(),
            error = null,
            failed = null,
            notice = null,
            results = null,
            resultsRun = null,
        )
    }

    /**
     * Starts what waits, once nothing is active: the action that the user asked for, else the first background run. Only
     * one collector calls this, so each is sent once.
     */
    private suspend fun startWaiting() {
        val mine = own.value
        if (!mine.visible) return
        val action = mine.pending
        val next = action ?: mine.queue.firstOrNull() ?: return
        // its own last run must be heard to its end first
        if (mine.current?.ended == false) return
        val theirs = client.state.value
        if (theirs.conn !is ConnState.Connected) {
            // what the user asked for on a connection that is gone is not sent on another one
            if (action != null) own.update { it.copy(pending = null) }
            return
        }
        val active = theirs.run?.takeIf { it.done == null }
        if (action != null) {
            // another run got in between, so the action is refused as one asked for now would be
            if (active != null) {
                own.update { it.copy(pending = null) }
                refuse(active)
            } else {
                send(action) { own.value.pending === action }
            }
            return
        }
        if (active != null || changing(theirs)) return
        // when another run gets in between, the request stays and is tried after that one
        send(next) { !changing(client.state.value) && own.value.let { it.visible && it.queue.any { r -> r === next } } }
    }

    /** Whether the plugin is being installed, updated or removed; allowing its program changes nothing that runs. */
    private fun changing(theirs: ClientState): Boolean =
        theirs.change?.let { it.plugin == plugin && it.end == null && it.kind != ChangeKind.Approve } == true

    /** What a frame changed of the run [id]; called in the order of the frames. */
    private fun heard(
        id: String,
        theirs: ClientState,
    ) {
        val time = now()
        val run = theirs.run?.takeIf { it.id == id }
        if (run != null) {
            own.update { absorbed(it, run, time) }
        } else {
            val refusal = theirs.errors[id] ?: return
            own.update { ended(it, id, refusal) }
        }
    }

    private fun absorbed(
        mine: Own,
        run: RunState,
        time: Long,
    ): Own {
        var next = withRows(mine, run)
        val current = next.current?.takeIf { it.id == run.id && !it.ended } ?: return next
        if (current.request.kind != Kind.Suggest) {
            next = next.copy(warnings = warnings(run.items).ifEmpty { current.before })
        }
        val ask = run.ask
        val prompt = ask?.info as? AskInfo.Prompt
        val button = prompt?.button
        val elapsed = button?.elapsed
        val old = next.clock
        if (elapsed != null && (old?.run != run.id || old.ask != ask.ask)) {
            val message = button.message ?: prompt.text
            next = next.copy(clock = Asked(run.id, ask.ask, ListPhase.Clock(message, button.label, button.cancel, elapsed, time)))
        }
        val done = run.done ?: return next
        if (done.files.isNotEmpty()) next = next.copy(results = done, resultsRun = run.id)
        val failed = done.code != 0 && done.code != CANCELLED
        // the error of `done` over a warning of the host, which may only say that the plugin is being prepared
        val reason =
            if (failed) run.items.lastReason<RunItem.Text>() ?: done.error?.trim() ?: problem(run.items, done.code) else null
        return ended(next, run.id, reason)
    }

    /** The run is over, with the [reason] of its failure. A suggestion run fails in silence: the next use asks again. */
    private fun ended(
        mine: Own,
        id: String,
        reason: String?,
    ): Own {
        val current = mine.current?.takeIf { it.id == id && !it.ended } ?: return mine
        val next = mine.copy(current = current.copy(ended = true))
        if (reason == null || current.request.kind == Kind.Suggest) return next
        return next.copy(error = reason, failed = current.request, warnings = next.warnings.filterNot { it.trim() == reason })
    }

    private fun warnings(items: List<RunItem>): List<String> =
        items.mapNotNull {
            when {
                it is RunItem.Warn -> it.message
                it is RunItem.Text && it.kind == "log" && it.level in SHOWN_LEVELS -> it.text
                else -> null
            }
        }

    private fun withRows(
        mine: Own,
        run: RunState,
    ): Own {
        var tables = mine.tables
        var unexpected = mine.unexpected
        for (item in run.items.filterIsInstance<RunItem.Rows>()) {
            val declared = app.tables[item.id] ?: continue
            if (item.columns != declared) {
                unexpected = unexpected + item.id
            } else if (tables[item.id]?.source !== item) {
                tables = tables + (item.id to Table(item, listRows(item)))
                unexpected = unexpected - item.id
            }
        }
        return mine.copy(tables = tables, unexpected = unexpected)
    }

    private fun listRows(item: RunItem.Rows): List<ListRow> =
        item.rows.mapIndexed { i, cells ->
            val files = item.files.mapNotNull { (column, paths) -> paths.getOrNull(i)?.let { column to it } }
            ListRow(item.columns.zip(cells).toMap(), files.toMap())
        }

    /** Built inside the update, which starts over when another one came in between: an older state never wins. */
    private fun refresh() = mutable.update { view() }

    private fun view(): ListUi {
        val theirs = client.state.value
        val mine = own.value
        val active = theirs.run?.takeIf { it.done == null }
        val loading = active != null && loads(mine, active)
        val running = active?.takeIf { it.id == mine.current?.id && !loading }
        val clock = mine.clock?.takeIf { running?.id == it.run && running.ask?.ask == it.ask }?.phase
        val phase =
            clock
                ?: running?.let { run -> ListPhase.Running(run.items.filterIsInstance<RunItem.Bar>().lastOrNull { !it.isDone() }) }
                ?: mine.error?.let { ListPhase.Failed(it) }
                ?: ListPhase.Idle
        val command = command()
        return ListUi(
            tab = mine.tab,
            text = mine.text,
            filters = mine.filters,
            suggestions = suggestions(mine),
            tables = mine.tables.mapValues { it.value.rows },
            unexpected = mine.unexpected.isNotEmpty(),
            phase = phase,
            busy = active != null && !loading,
            canSearch = command != null && canSearch(mine, command),
            warnings = mine.warnings,
            notice = mine.notice?.takeIf { it.run == null || it.run == active?.id }?.text,
            results = mine.results?.files.orEmpty(),
            more = mine.results?.more == true,
            resultsRun = mine.resultsRun,
        )
    }

    private fun suggestions(mine: Own): Map<String, List<String>> =
        app.filters.entries
            .mapNotNull { (name, filter) ->
                val suggest = filter.suggest ?: return@mapNotNull null
                val rows = mine.tables[suggest.table]?.rows ?: return@mapNotNull null
                val typed = mine.filters[name].orEmpty().trim()
                name to rows.mapNotNull { it.values[suggest.column] }.filter { it.contains(typed, ignoreCase = true) }.distinct()
            }.toMap()
}

/** One [ListSession] per plugin, for as long as the connection lasts and the plugin's section stays as it is. */
class ListSessions(
    private val client: DockClient,
    private val scope: CoroutineScope,
    private val now: () -> Long,
) {
    /** A session with the job that its coroutines run under. */
    private class Held(
        val session: ListSession,
        val job: Job,
    )

    private val held = MutableStateFlow(emptyMap<String, Held>())

    init {
        scope.launch { client.state.collect(::drop) }
    }

    /** The session of [plugin], a new one when its section changed; null for a plugin without a list screen. */
    fun of(plugin: PluginInfo): ListSession? {
        val app = plugin.app ?: return null
        while (true) {
            val before = held.value
            val old = before[plugin.id]
            if (old != null && old.session.app == app) return old.session
            val job = Job(scope.coroutineContext[Job])
            val session = ListSession(plugin.id, app, client, CoroutineScope(scope.coroutineContext + job), now)
            if (held.compareAndSet(before, before + (plugin.id to Held(session, job)))) {
                old?.job?.cancel()
                return session
            }
            job.cancel()
        }
    }

    /** The session that started [run]. */
    fun owner(run: String): ListSession? =
        held.value.values
            .firstOrNull { it.session.owns(run) }
            ?.session

    /** Drops the sessions whose plugin is gone or has another section, and all of them without a connection. */
    private fun drop(state: ClientState) {
        val gone =
            held.value.filter { (id, it) ->
                state.conn !is ConnState.Connected || state.plugins.firstOrNull { p -> p.id == id }?.app != it.session.app
            }
        if (gone.isEmpty()) return
        held.update { it - gone.keys }
        gone.values.forEach { it.job.cancel() }
    }
}
