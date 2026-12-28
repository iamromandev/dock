package dev.dock.cross

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

const val MAC_PLUGIN = "dev.dock.mac"

private const val MAC_COMMAND = "mac"

/** The helper's item ids end 10 minutes after the scan. */
private const val LIST_LIFE_MS = 600_000L
private const val CLOCK_MS = 1_000L
private const val CLOSE_TIMEOUT_MS = 15_000L
private const val CANCELLED = 130
private const val LOST = -1

/** What mac wants typed for a permanent delete. It only decides whether to compare the free space, never what is sent. */
private const val WORD = "delete"

/** The most that mac takes for both limits of a search for large files. */
private const val MOST = 1_000_000

enum class MacTab { Caches, Large }

/** The bytes of the disk that holds the home folder, and those that can still be used. */
data class DiskSpace(
    val total: Long,
    val free: Long,
)

/** The [space] now; after a clean also what was free before it, and after a move mac's own [note] about the Trash. */
data class DiskBar(
    val space: DiskSpace,
    val freeBefore: Long? = null,
    val note: String? = null,
)

/** The yes was sent, and for a permanent delete the word too: from here on something can be removed. */
private val MacRun.removes: Boolean get() = confirmed && (typed || !permanent)

/**
 * What the session knows of its own run, beside what the server says about it. A question in [answered] counts as gone,
 * whatever the client still shows. After [cancelled] nothing is answered any more. [mark] is the number of texts and
 * warnings that came before the last answer. [freeBefore] is kept only while the run may remove something. [ended] is how
 * the run ended and [total] the last line of mac's own output after the last answer, both kept because the client forgets a
 * run once another one starts or the connection is made again.
 */
data class MacRun(
    val id: String,
    val tab: MacTab = MacTab.Caches,
    val permanent: Boolean = false,
    val listAsk: Int? = null,
    val listedAt: Long? = null,
    val checklist: Checklist? = null,
    val chosen: List<PickRow>? = null,
    val confirmed: Boolean = false,
    val typed: Boolean = false,
    val freeBefore: Long? = null,
    val mark: Int = 0,
    val answered: Set<Int> = emptySet(),
    val cancelled: Boolean = false,
    val outdated: Boolean = false,
    val ended: MacPhase? = null,
    val total: String? = null,
)

sealed interface MacPhase {
    data object Idle : MacPhase

    /** mac asked something that does not follow from what the user did: it is too old, or not to be trusted. */
    data object Outdated : MacPhase

    /** The run is gone and nobody knows how it ended. */
    data object Lost : MacPhase

    /** Cancelled before the yes, or before the word of a permanent delete, so nothing was removed. */
    data object Closed : MacPhase

    /** The server refused the run. */
    data class Failed(
        val message: String,
    ) : MacPhase

    /** [warning] is the host's latest one: the first start of the helper can take minutes, and only a warning says so. */
    data class Scanning(
        val bar: RunItem.Bar?,
        val warning: String? = null,
    ) : MacPhase

    data class Listed(
        val list: Checklist,
        val notes: String,
        val outOfDate: Boolean,
        val permanent: Boolean = false,
    ) : MacPhase

    data class Confirming(
        val question: String,
        val rows: List<PickRow>,
        val outOfDate: Boolean,
        val permanent: Boolean = false,
    ) : MacPhase

    /** After the yes to a permanent delete, mac wants a word typed; [details] is its list of what will be deleted. */
    data class Typing(
        val question: String,
        val details: String,
        val outOfDate: Boolean,
    ) : MacPhase

    data class Working(
        val bar: RunItem.Bar?,
    ) : MacPhase

    data class Finished(
        val text: String,
        val ok: Boolean,
        val error: String?,
    ) : MacPhase
}

/**
 * [phase] is that of the session's run, which belongs to [runTab]. [folders], [minMb] and [days] are what the user entered
 * for large files, the limits as typed; no run changes them. [permanent] is for the next scan, and saved nowhere: what an
 * open list does is in its phase. [confirmed] is whether the yes was sent in the run.
 */
data class MacUi(
    val phase: MacPhase = MacPhase.Idle,
    val runTab: MacTab? = null,
    val tab: MacTab = MacTab.Caches,
    val permanent: Boolean = false,
    val folders: List<String> = emptyList(),
    val minMb: String = "100",
    val days: String = "365",
    val disk: DiskBar? = null,
    val notice: String? = null,
    val confirmed: Boolean = false,
) {
    /** What the chosen [tab] shows: a run of the other one is not its own. */
    val shown: MacPhase get() = if (runTab == null || runTab == tab) phase else MacPhase.Idle

    /** The run of the other tab has not ended, so this one cannot start another. */
    val blocked: Boolean get() = runTab != null && runTab != tab && phase.active

    val canFind: Boolean get() = folders.isNotEmpty() && macLimit(minMb) != null && macLimit(days) != null
}

/** Whether the run of the phase has not ended yet. */
val MacPhase.active: Boolean
    get() =
        when (this) {
            is MacPhase.Scanning, is MacPhase.Listed, is MacPhase.Confirming, is MacPhase.Typing, is MacPhase.Working -> true
            else -> false
        }

/** The whole number that mac takes as a limit, or null when [text] is none. */
fun macLimit(text: String): Int? = text.trim().toIntOrNull()?.takeIf { it in 1..MOST }

/** Where the session's [run] stands, given what the [client] has received. */
fun macPhase(
    run: MacRun?,
    client: ClientState,
    now: Long,
): MacPhase {
    if (run == null) return MacPhase.Idle
    if (run.outdated) return MacPhase.Outdated
    run.ended?.let { return it }
    val theirs =
        client.run?.takeIf { it.id == run.id }
            ?: return client.errors[run.id]?.let { MacPhase.Failed(it) } ?: MacPhase.Lost
    theirs.done?.let { return ended(run, theirs, it) }
    if (client.conn !is ConnState.Connected) return MacPhase.Lost
    val ask = theirs.ask?.takeIf { it.ask !in run.answered && !run.cancelled } ?: return progress(run, theirs)
    return asked(run, theirs, ask, now)
}

private fun ended(
    run: MacRun,
    theirs: RunState,
    done: DoneInfo,
): MacPhase =
    when {
        done.code == LOST -> MacPhase.Lost
        done.code == CANCELLED && !run.removes -> MacPhase.Closed
        else -> finished(theirs.said().drop(run.mark), done)
    }

/** The error is shown on its own, so the item that says the same is left out of the text. */
private fun finished(
    said: List<RunItem>,
    done: DoneInfo,
): MacPhase.Finished {
    val error = done.error ?: problem(said, done.code)
    return MacPhase.Finished(said.filter { error == null || it.reason() != error }.joined(), done.code == 0, error)
}

/** Why the run failed. mac gives its reason as a log line and the host as a warning, both without an error in `done`. */
private fun problem(
    said: List<RunItem>,
    code: Int,
): String? =
    when (code) {
        0 -> null
        CANCELLED -> "cancelled"
        else -> said.lastReason<RunItem.Text>() ?: said.lastReason<RunItem.Warn>() ?: "exit $code"
    }

private inline fun <reified T : RunItem> List<RunItem>.lastReason(): String? = filterIsInstance<T>().mapNotNull { it.reason() }.lastOrNull()

/** What an item gives as the reason of a failure; null for one that is no error or warning. */
private fun RunItem.reason(): String? =
    when (this) {
        is RunItem.Text -> text.takeIf { kind == "log" && level == "error" }
        is RunItem.Warn -> message
        else -> null
    }?.trim()?.ifEmpty { null }

private fun progress(
    run: MacRun,
    theirs: RunState,
): MacPhase {
    val bar = theirs.items.filterIsInstance<RunItem.Bar>().lastOrNull { !it.isDone() }
    return if (run.chosen == null) MacPhase.Scanning(bar, theirs.items.lastReason<RunItem.Warn>()) else MacPhase.Working(bar)
}

private fun asked(
    run: MacRun,
    theirs: RunState,
    ask: AskState,
    now: Long,
): MacPhase {
    val info = ask.info
    val outOfDate = run.listedAt != null && now - run.listedAt >= LIST_LIFE_MS
    return when {
        info is AskInfo.Pick && run.chosen == null && run.checklist != null && run.listAsk == ask.ask -> {
            MacPhase.Listed(run.checklist, theirs.said().outputs().joined(), outOfDate, run.permanent)
        }

        info is AskInfo.Prompt && info.confirm && run.chosen != null && !run.confirmed -> {
            MacPhase.Confirming(info.text, run.chosen, outOfDate, run.permanent)
        }

        info is AskInfo.Prompt && !info.confirm && run.permanent && run.confirmed && !run.typed -> {
            MacPhase.Typing(info.text, theirs.said().drop(run.mark).joined(), outOfDate)
        }

        else -> {
            MacPhase.Outdated
        }
    }
}

/** The texts and warnings, in order. Nothing takes them back, unlike bars and tables, so [MacRun.mark] can count them. */
private fun RunState.said(): List<RunItem> = items.filter { it is RunItem.Text || it is RunItem.Warn }

private fun List<RunItem>.outputs(): List<RunItem.Text> = filterIsInstance<RunItem.Text>().filter { it.kind == "output" }

private fun List<RunItem>.joined(): String =
    mapNotNull {
        when (it) {
            is RunItem.Text -> it.text.trim('\n')
            is RunItem.Warn -> "warning: ${it.message}"
            else -> null
        }
    }.joinToString("\n")

/** The last line of mac's result, which is its total. A log line or a warning may follow it. */
private fun RunState.total(mark: Int): String? =
    said()
        .drop(mark)
        .outputs()
        .lastOrNull()
        ?.text
        ?.trim('\n')
        ?.lines()
        ?.last()
        ?.ifEmpty { null }

private fun RunItem.Bar.isDone(): Boolean = (params["done"] as? JsonPrimitive)?.booleanOrNull ?: false

/** Takes over the list of a first `pick`, once. */
private fun MacRun.withList(
    client: ClientState,
    now: Long,
): MacRun {
    val ask = client.run?.takeIf { it.id == id }?.ask
    val pick = ask?.info as? AskInfo.Pick
    if (pick == null || listAsk != null || cancelled) return this
    return copy(listAsk = ask.ask, listedAt = now, checklist = pick.checklist())
}

/**
 * The mac screen's logic: its own run of the mac plugin, the list with the user's ticks, and what may be sent. It never
 * touches a run it did not start, and it answers a question only when the user pressed the button for it.
 */
class MacSession(
    private val client: DockClient,
    private val scope: CoroutineScope,
    private val now: () -> Long,
    private val disk: suspend () -> DiskSpace?,
) {
    /** [text] is shown as long as the run with the id [run] is active. */
    private data class Notice(
        val text: String,
        val run: String,
    )

    private data class Own(
        val run: MacRun? = null,
        /** The tab whose run is about to start. */
        val starting: MacTab? = null,
        val notice: Notice? = null,
        val tab: MacTab = MacTab.Caches,
        val permanent: Boolean = false,
        val folders: List<String> = emptyList(),
        val minMb: String = MacUi().minMb,
        val days: String = MacUi().days,
    )

    /** What to ask of mac for a run of [tab], or null when what the user entered does not allow it. */
    private fun Own.inputs(tab: MacTab): JsonObject? =
        when (tab) {
            MacTab.Caches -> {
                buildJsonObject {
                    put("action", "clean")
                    if (permanent) put("permanent", true)
                }
            }

            MacTab.Large -> {
                val size = macLimit(minMb)
                val age = macLimit(days)
                if (folders.isEmpty() || size == null || age == null) return null
                buildJsonObject {
                    put("action", "large")
                    put("targets", JsonArray(folders.map { JsonPrimitive(it) }))
                    put("min_mb", size)
                    put("days", age)
                }
            }
        }

    private val own = MutableStateFlow(Own())
    private val clock = MutableStateFlow(0)
    private val mutable = MutableStateFlow(MacUi())
    val state: StateFlow<MacUi> = mutable

    private val space = MutableStateFlow<DiskSpace?>(null)

    /** The run and the point in it for which the disk was read last; only [refresh] uses it. */
    private var measured: Pair<String, Boolean>? = null
    private val measuring = Mutex()

    /** Held while something is sent for the own run, so that nothing can follow its cancel. */
    private val sending = Mutex()

    init {
        scope.launch { merge(client.state, own, clock, space).collect { refresh() } }
        scope.launch { measure() }
        // looks at the wall clock, since a list also gets old while the Mac sleeps
        scope.launch {
            state.map { ages(it.phase) }.distinctUntilChanged().collectLatest { ages ->
                while (ages) {
                    delay(CLOCK_MS)
                    clock.update { it + 1 }
                }
            }
        }
    }

    fun owns(runId: String): Boolean = own.value.run?.id == runId

    /** Starts a new search. An open list of its own is closed first; with a run of another plugin nothing is sent. */
    suspend fun scan() = start(MacTab.Caches)

    /** Starts a search for large and old files in the user's folders; see [scan]. */
    suspend fun find() = start(MacTab.Large)

    /**
     * For the next scan. An open list of caches is closed, since its run keeps what it started with; while a run is at work
     * or asks for the yes, nothing changes.
     */
    fun setPermanent(on: Boolean) {
        while (true) {
            val before = own.value
            if (before.starting != null || before.permanent == on) return
            val run = before.run
            val phase = macPhase(run, client.state.value, now())
            val closes = run != null && phase is MacPhase.Listed && run.tab == MacTab.Caches
            if (phase.active && !closes) return
            // no answer can follow from here on, even before the cancel is sent
            val after = before.copy(permanent = on, run = if (closes) run.copy(cancelled = true) else run)
            if (own.compareAndSet(before, after)) {
                if (closes) scope.launch { closeRun(run.id) }
                return
            }
        }
    }

    fun show(tab: MacTab) = own.update { it.copy(tab = tab) }

    fun addFolders(paths: List<String>) = own.update { it.copy(folders = (it.folders + paths).distinct()) }

    fun removeFolder(path: String) = own.update { it.copy(folders = it.folders - path) }

    /** Drops what the user entered, since the plugin was removed; the last run and its result stay. */
    fun forgetInput() =
        own.update {
            val new = Own()
            it.copy(tab = new.tab, permanent = new.permanent, folders = new.folders, minMb = new.minMb, days = new.days)
        }

    /** Takes the limits as they were typed. */
    fun setLimits(
        minMb: String,
        days: String,
    ) = own.update { it.copy(minMb = minMb, days = days) }

    /** Ends the own run and waits until it has ended. */
    suspend fun close() {
        own.value.run?.let { closeRun(it.id) }
    }

    /** Ends the own run; the server's `done` tells what came of it. */
    suspend fun cancel() {
        own.value.run?.let { end(it.id) }
    }

    fun tick(
        key: String,
        on: Boolean,
    ) = change { it.tick(key, on) }

    fun tickShown(on: Boolean) = change { it.tickShown(on) }

    fun filterBy(group: String) = change { it.filterBy(group) }

    /** Sends the ticked rows, those hidden by the filter too. mac then asks whether to go on. */
    suspend fun clean() =
        answer(own.value.run?.id) { run, phase ->
            val chosen = (phase as? MacPhase.Listed)?.takeIf { !it.outOfDate }?.list?.chosen
            if (chosen.isNullOrEmpty()) null else run.copy(chosen = chosen) to AskAnswer.pick(chosen.map { it.key })
        }

    /** The yes that lets mac remove the chosen items. Call it only when the user pressed the button to go on. */
    suspend fun confirm() {
        // reading the disk takes time, and the press counts only for the question that was open at the press
        val run = own.value.run ?: return
        if (macPhase(run, client.state.value, now()) !is MacPhase.Confirming) return
        val free = disk()?.free
        answer(run.id) { asked, phase ->
            if (phase !is MacPhase.Confirming || phase.outOfDate) {
                null
            } else {
                asked.copy(confirmed = true, freeBefore = free) to AskAnswer.prompt("y")
            }
        }
    }

    /** The no. It is sent for a list that is out of date too, since it ends the run. */
    suspend fun stop() =
        answer(own.value.run?.id) { run, phase ->
            if (phase !is MacPhase.Confirming) null else run to AskAnswer.prompt("n")
        }

    /** Sends what the user typed for a permanent delete, as it was typed. An empty text is not sent. */
    suspend fun type(text: String) =
        answer(own.value.run?.id) { run, phase ->
            if (phase !is MacPhase.Typing || phase.outOfDate || text.isEmpty()) {
                null
            } else {
                // after another word mac removes nothing, so there is no before and after; mac takes spaces around it
                run.copy(typed = true, freeBefore = run.freeBefore.takeIf { text.trim() == WORD }) to AskAnswer.prompt(text)
            }
        }

    /**
     * The only way a question of the own run is answered. [decide] gets the phase as it is now, not as it was drawn, and
     * gives the run after the answer with the answer, or null to send nothing. A question is marked as answered before
     * its answer is sent, so it gets one at most. [id] is the run in which the user pressed the button, so that a press
     * that had to wait cannot answer for a later run.
     */
    private suspend fun answer(
        id: String?,
        decide: (MacRun, MacPhase) -> Pair<MacRun, JsonObject>?,
    ) {
        sending.withLock {
            while (true) {
                val theirs = client.state.value
                val before = own.value
                val run = before.run?.takeIf { it.id == id } ?: return
                val (after, result) = decide(run, macPhase(run, theirs, now())) ?: return
                val asking = theirs.run ?: return
                val ask = asking.ask?.ask ?: return
                val answered = after.copy(answered = run.answered + ask, mark = asking.said().size)
                // it fails when a tick or a cancel came in between: then look again
                if (own.compareAndSet(before, before.copy(run = answered))) return client.answerRun(run.id, ask, result)
            }
        }
    }

    private fun change(edit: (Checklist) -> Checklist) =
        updateRun { if (it.chosen == null) it.copy(checklist = it.checklist?.let(edit)) else it }

    private fun updateRun(edit: (MacRun) -> MacRun) = own.update { it.copy(run = it.run?.let(edit)) }

    private suspend fun start(tab: MacTab) {
        val active =
            client.state.value.run
                ?.takeIf { it.done == null }
        if (active != null && !owns(active.id)) {
            own.update { it.copy(notice = Notice("${active.plugin} is still running. Wait for it or cancel it first.", active.id)) }
            return
        }
        if (active != null && own.value.run?.tab != tab) {
            own.update { it.copy(notice = Notice("The other tab is still in use. Close its list first.", active.id)) }
            return
        }
        // the run and its inputs come from one look at what the user has set, so they cannot disagree
        var inputs: JsonObject
        var permanent: Boolean
        while (true) {
            val before = own.value
            if (before.starting != null) return
            inputs = before.inputs(tab) ?: return
            permanent = tab == MacTab.Caches && before.permanent
            if (own.compareAndSet(before, before.copy(starting = tab, notice = null))) break
        }
        try {
            val old = own.value.run
            if (old != null && !closeRun(old.id)) return
            if (client.state.value.conn !is ConnState.Connected) return
            client.run(MAC_PLUGIN, MAC_COMMAND, inputs) { id -> own.update { it.copy(run = MacRun(id, tab, permanent)) } } ?: return
            old?.let { client.clearError(it.id) }
        } finally {
            own.update { it.copy(starting = null) }
        }
    }

    /** False, with a notice, when the run is still active after [CLOSE_TIMEOUT_MS]. */
    private suspend fun closeRun(id: String): Boolean {
        end(id)
        val ended = withTimeoutOrNull(CLOSE_TIMEOUT_MS) { client.state.first { it.run?.id != id || it.run.done != null } } != null
        if (!ended) own.update { it.copy(notice = Notice("The last mac run has not ended yet. Try again in a moment.", id)) }
        return ended
    }

    private suspend fun end(id: String) {
        sending.withLock {
            updateRun { if (it.id == id) it.copy(cancelled = true) else it }
            client.cancel(id)
        }
    }

    /** Called by one collector only, so an older state never replaces a newer one. */
    private fun refresh() {
        // the client first: a question it shows can only follow from an answer that [own] already has
        val theirs = client.state.value
        val time = now()
        updateRun { it.withList(theirs, time) }
        val mine = own.value
        val phase = macPhase(mine.run, theirs, time)
        val active = theirs.run?.takeIf { it.done == null }?.id
        mutable.value =
            MacUi(
                phase = if (mine.starting != null) MacPhase.Scanning(null) else phase,
                runTab = mine.starting ?: mine.run?.tab,
                tab = mine.tab,
                permanent = mine.permanent,
                folders = mine.folders,
                minMb = mine.minMb,
                days = mine.days,
                disk = space.value?.let { bar(it, mine.run) },
                notice = mine.notice?.takeIf { it.run == active }?.text,
                confirmed = mine.run?.confirmed == true,
            )
        val run = mine.run
        val listed = phase is MacPhase.Listed
        if (run != null && mine.starting == null && (listed || !phase.active) && measured != run.id to listed) {
            measured = run.id to listed
            scope.launch { measure() }
        }
        // only an end the server told about is kept; a lost run is not one
        if (run != null && run.ended == null && (phase is MacPhase.Finished || phase is MacPhase.Failed || phase == MacPhase.Closed)) {
            val total = theirs.run?.takeIf { it.id == run.id }?.total(run.mark)
            updateRun { if (it.id == run.id) it.copy(ended = phase, total = total) else it }
        }
        if (run != null && phase == MacPhase.Outdated && !run.outdated) {
            // an unexpected question is never answered
            updateRun { if (it.id == run.id) it.copy(cancelled = true, outdated = true) else it }
            scope.launch { end(run.id) }
        }
    }

    private suspend fun measure() = measuring.withLock { space.value = disk() }

    /** What the last run did to the disk, as far as mac has said how it ended. */
    private fun bar(
        space: DiskSpace,
        run: MacRun?,
    ): DiskBar {
        if (run?.ended !is MacPhase.Finished || !run.removes) return DiskBar(space)
        return DiskBar(space, run.freeBefore, run.total.takeIf { !run.permanent })
    }

    private fun ages(phase: MacPhase): Boolean =
        when (phase) {
            is MacPhase.Listed -> !phase.outOfDate
            is MacPhase.Confirming -> !phase.outOfDate
            is MacPhase.Typing -> !phase.outOfDate
            else -> false
        }
}
