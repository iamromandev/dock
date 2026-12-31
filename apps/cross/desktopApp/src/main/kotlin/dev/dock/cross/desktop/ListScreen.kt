package dev.dock.cross.desktop

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.VerticalScrollbar
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.rememberScrollbarAdapter
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.PrimaryTabRow
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import dev.dock.cross.AskInfo
import dev.dock.cross.DockClient
import dev.dock.cross.FilterSpec
import dev.dock.cross.ListPhase
import dev.dock.cross.ListRow
import dev.dock.cross.ListSession
import dev.dock.cross.ListUi
import dev.dock.cross.PluginInfo
import dev.dock.cross.RowAction
import dev.dock.cross.RunItem
import dev.dock.cross.RunState
import dev.dock.cross.StatusSpec
import dev.dock.cross.TabSpec
import dev.dock.cross.Wanted
import dev.dock.cross.fill
import dev.dock.cross.wantedApproval
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.io.File
import java.util.WeakHashMap

/** How often the clock is looked at; it changes once a second. */
private const val TICK_MS = 200L

private val SUGGESTIONS_HEIGHT = 96.dp

/** A message that is always in sight takes no more than this; a longer one scrolls. */
private val MESSAGE_HEIGHT = 72.dp

/** A longer label of a button is cut off, so that what is beside it keeps its room. */
private val LABEL_WIDTH = 120.dp

/** The room beside a scrolling list for its bar. */
private val BAR_ROOM = 12.dp

/** What the tabs, the messages, the rows and the status bar keep; what is above the tabs scrolls when that leaves it too little. */
private val BELOW_HEADING = 300.dp

/** What is above the tabs keeps at least this much, however long the messages are. */
private val HEADING_LEAST = 96.dp

/**
 * Where each tab of each list screen is scrolled to. A session keeps the rest of its screen, and this lives as long as the
 * screen of the plugins does, so that both are as they were after a look at another plugin.
 */
internal class ListScrolls {
    private val all = WeakHashMap<ListSession, MutableMap<Int, LazyListState>>()

    fun of(
        session: ListSession,
        tab: Int,
    ): LazyListState = all.getOrPut(session) { mutableMapOf() }.getOrPut(tab) { LazyListState() }
}

/**
 * The screen that a plugin declares: its search, tabs, rows and status bar. What it shows and what may be sent is up to
 * the [session]. While the plugin is [changing] the server runs nothing of it, so the actions are off. What is [above]
 * it scrolls with its heading and search.
 */
@Composable
internal fun ListScreen(
    session: ListSession,
    plugin: PluginInfo,
    scope: CoroutineScope,
    tools: ResultTools,
    scrolls: ListScrolls,
    changes: ChangeFlow?,
    copy: CopyText,
    modifier: Modifier = Modifier,
    changing: Boolean = false,
    above: @Composable () -> Unit = {},
) {
    val app = session.app
    val ui by session.state.collectAsState()
    val free = !ui.busy && !changing
    // kept here too: the session's state comes back too late for a text field
    var text by remember(session) { mutableStateOf(session.state.value.text) }
    var filters by remember(session) { mutableStateOf(session.state.value.filters) }
    var fileMessage by remember(session) { mutableStateOf<String?>(null) }
    val results = rememberResultStates(ui.resultsRun.orEmpty(), tools)
    val tab = app.tabs.getOrNull(ui.tab) ?: return

    fun search() {
        val now = session.state.value
        if (now.busy || changing || !now.canSearch) return
        // the results of a new search are read from their start
        scrolls.of(session, 0).requestScrollToItem(0)
        session.search()
    }

    fun onFile(path: String) {
        fileMessage = null
        scope.launch {
            fileMessage = if (canOpen(File(path).name)) tools.actions.open(path) else tools.actions.reveal(path)
        }
    }

    // of what is always in sight below the tabs
    var messages by remember { mutableStateOf(0.dp) }
    val density = LocalDensity.current
    val outcomeScroll = remember(session) { LazyListState() }

    BoxWithConstraints(modifier) {
        val outcome = maxHeight / 5
        val heading = (maxHeight - BELOW_HEADING - messages).coerceAtLeast(HEADING_LEAST)
        Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            // what is below this is measured first, so the status bar stays in sight
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Heading(session, Modifier.heightIn(max = heading)) {
                    above()
                    Line(app.title, Modifier.semantics { heading() }, MaterialTheme.typography.titleMedium)
                    app.search?.let { spec ->
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                            OutlinedTextField(
                                text,
                                {
                                    text = it
                                    session.type(it)
                                },
                                Modifier.weight(1f).onEnter(::search),
                                label = { Line(spec.label) },
                                singleLine = true,
                            )
                            Button(onClick = ::search, enabled = free && ui.canSearch) { Text("Search") }
                        }
                    }
                    if (app.filters.isNotEmpty()) {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            for ((name, spec) in app.filters) {
                                key(name) {
                                    Filter(
                                        spec,
                                        filters[name].orEmpty(),
                                        ui.suggestions[name].orEmpty(),
                                        onType = {
                                            filters = filters + (name to it)
                                            session.filter(name, it)
                                        },
                                        onUse = { session.useFilter(name) },
                                        onSearch = ::search,
                                        modifier = Modifier.weight(1f),
                                    )
                                }
                            }
                        }
                    }
                }
                PrimaryTabRow(ui.tab) {
                    app.tabs.forEachIndexed { i, spec ->
                        Tab(i == ui.tab, { session.choose(i) }, text = { Line(spec.title) })
                    }
                }
                Column(
                    Modifier.onSizeChanged { messages = with(density) { it.height.toDp() } },
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    (ui.phase as? ListPhase.Running)?.let { Progress(it.bar) { scope.launch { session.cancel() } } }
                    ui.notice?.let { Message { Wrong(it) } }
                    if (ui.unexpected) Message { Wrong("The plugin sent an unexpected table.") }
                    (ui.phase as? ListPhase.Failed)?.let { failed ->
                        plugin.wantedApproval()?.let { Approval(plugin, it, changes, copy) }
                        Failure(failed.message, free, session::retry)
                    }
                    fileMessage?.let { Message { Wrong(it) } }
                }
                Scrolled(outcomeScroll, Modifier.fillMaxWidth().heightIn(max = outcome), Arrangement.spacedBy(4.dp)) {
                    // some are log lines of the level error, so none is called a warning here
                    items(ui.warnings) { Text(it, color = MaterialTheme.colorScheme.tertiary) }
                    // the paths are the keys, and a list that names one twice must not bring the app down
                    items(ui.results.distinctBy { it.path }, key = { it.path }) { ResultView(it, results, tools.actions) }
                    if (ui.more) item { Text("Only the first 100 files are listed.") }
                }
                val rows = ui.tables[tab.table]
                if (tab.actions.isNotEmpty() && !rows.isNullOrEmpty()) {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        for (action in tab.actions) {
                            OutlinedButton(
                                onClick = { session.run(action.run, emptyMap()) },
                                enabled = free,
                                modifier = Modifier.semantics { contentDescription = "${action.label}, ${visible(tab.title)}" },
                            ) { Line(action.label) }
                        }
                    }
                }
                if (rows.isNullOrEmpty()) {
                    Box(Modifier.weight(1f).verticalScroll(rememberScrollState())) {
                        Text((if (rows == null) tab.hint else tab.empty).orEmpty())
                    }
                } else {
                    Rows(tab, rows, free, tools.actions.revealLabel, scrolls.of(session, ui.tab), session, ::onFile, Modifier.weight(1f))
                }
            }
            if (ui.phase is ListPhase.Clock) {
                ListClock(session, scope)
            } else {
                app.status?.let { Status(it, ui, free, session) }
            }
        }
    }
}

/**
 * What a run of a list screen asks, wherever the user is by then. A question with a clock is left out: its screen shows
 * it in a bar.
 */
@Composable
internal fun SessionAsk(
    run: RunState,
    client: DockClient,
    scope: CoroutineScope,
) {
    val ask = run.ask ?: return
    if ((ask.info as? AskInfo.Prompt)?.button?.elapsed != null) return
    key(run.id) { AskDialog(ask, client, scope, run.id) }
}

/** The clock of [session], when its run shows one. */
@Composable
internal fun ListClock(
    session: ListSession,
    scope: CoroutineScope,
) {
    val ui by session.state.collectAsState()
    val phase = ui.phase as? ListPhase.Clock ?: return
    key(phase) { ClockBar(phase, session, scope) }
}

/**
 * Names the plugin whose [run] is active while its screen is out of sight, with the latest warning of that run; [onGo]
 * leads back to it. A run with a clock is cancelled on its own screen only, which asks first.
 */
@Composable
internal fun ListBusy(
    session: ListSession,
    run: RunState,
    scope: CoroutineScope,
    onGo: () -> Unit,
) {
    val ui by session.state.collectAsState()
    val title = session.app.title
    val warning =
        run.items.lastOrNull { it is RunItem.Warn || (it is RunItem.Text && it.kind == "log" && it.level in setOf("warn", "warning")) }
    Column {
        // in a narrow window the buttons go below the sentence, not into it
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            val middle = Modifier.align(Alignment.CenterVertically)
            Line("$title is still running.", middle)
            TextButton(onClick = onGo, modifier = middle.widthIn(max = LABEL_WIDTH)) { Line("Go to $title") }
            if (ui.phase !is ListPhase.Clock) {
                TextButton(onClick = { scope.launch { session.cancel() } }, modifier = middle) { Text("Cancel") }
            }
        }
        val said = (warning as? RunItem.Warn)?.message ?: (warning as? RunItem.Text)?.text
        said?.let { Text(visible(it), maxLines = 2, overflow = TextOverflow.Ellipsis) }
    }
}

/** Scrolls when it is too tall, and shows then that there is more. */
@Composable
private fun Heading(
    session: ListSession,
    modifier: Modifier,
    content: @Composable () -> Unit,
) {
    val scroll = remember(session) { ScrollState(0) }
    Box(modifier) {
        Column(
            Modifier.fillMaxWidth().verticalScroll(scroll).padding(end = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) { content() }
        Box(Modifier.matchParentSize()) {
            VerticalScrollbar(rememberScrollbarAdapter(scroll), Modifier.align(Alignment.CenterEnd).fillMaxHeight())
        }
    }
}

/** A list with a bar that shows that there is more, and scrolls to it. */
@Composable
private fun Scrolled(
    state: LazyListState,
    modifier: Modifier,
    arrangement: Arrangement.Vertical = Arrangement.Top,
    content: LazyListScope.() -> Unit,
) {
    Box(modifier) {
        LazyColumn(Modifier.fillMaxWidth().padding(end = BAR_ROOM), state, verticalArrangement = arrangement, content = content)
        Box(Modifier.matchParentSize()) {
            VerticalScrollbar(rememberScrollbarAdapter(state), Modifier.align(Alignment.CenterEnd).fillMaxHeight())
        }
    }
}

/** A message that stays in sight. */
@Composable
private fun Message(
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    Column(modifier.heightIn(max = MESSAGE_HEIGHT).verticalScroll(rememberScrollState())) { content() }
}

/** That the plugin's own program is not allowed yet, and the button or the command that allows it. */
@Composable
private fun Approval(
    plugin: PluginInfo,
    wanted: Wanted,
    changes: ChangeFlow?,
    copy: CopyText,
) {
    Column {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            Message(Modifier.weight(1f)) { Text("${plugin.id} needs its own program, which is not allowed yet.") }
            if (changes != null) ChangeButton("Allow…", "Allow the program that ${plugin.id} needs", wanted, changes)
        }
        if (changes == null) CopyCommand("dock plugin install ${plugin.id}", copy)
    }
}

/** One line of a plugin's text. */
@Composable
private fun Line(
    text: String,
    modifier: Modifier = Modifier,
    style: TextStyle = LocalTextStyle.current,
) = Text(visible(text), modifier, style = style, maxLines = 1, overflow = TextOverflow.Ellipsis)

@Composable
private fun Wrong(text: String) = Text(text, color = MaterialTheme.colorScheme.error)

private fun Modifier.onEnter(action: () -> Unit) =
    onPreviewKeyEvent { event ->
        val enter = event.key == Key.Enter || event.key == Key.NumPadEnter
        if (enter && event.type == KeyEventType.KeyDown) action()
        enter
    }

/**
 * A text box for one filter. Its suggestions are asked for when it gets the keyboard, and are offered below it until one
 * is taken or the keyboard leaves them.
 */
@Composable
private fun Filter(
    spec: FilterSpec,
    value: String,
    suggestions: List<String>,
    onType: (String) -> Unit,
    onUse: () -> Unit,
    onSearch: () -> Unit,
    modifier: Modifier,
) {
    var near by remember { mutableStateOf(false) }
    var closed by remember { mutableStateOf(false) }
    val field = remember { FocusRequester() }
    val whole = remember { BringIntoViewRequester() }
    val offered = near && !closed && suggestions.isNotEmpty()
    // in a small window what scrolls above the tabs would else hide them
    LaunchedEffect(offered) {
        if (offered) {
            // only once they are laid out is there more to bring into sight
            withFrameNanos {}
            whole.bringIntoView()
        }
    }
    Column(
        modifier
            .bringIntoViewRequester(whole)
            .onFocusChanged {
                near = it.hasFocus
                if (!it.hasFocus) closed = false
            }.onPreviewKeyEvent { event ->
                val escape = event.key == Key.Escape
                if (escape && event.type == KeyEventType.KeyDown) closed = true
                escape
            },
    ) {
        OutlinedTextField(
            value,
            {
                closed = false
                onType(it)
            },
            Modifier
                .fillMaxWidth()
                .focusRequester(field)
                .onFocusChanged { if (it.isFocused) onUse() }
                .onEnter {
                    closed = true
                    onSearch()
                },
            label = { Line(spec.label) },
            singleLine = true,
        )
        if (offered) {
            LazyColumn(Modifier.fillMaxWidth().heightIn(max = SUGGESTIONS_HEIGHT)) {
                items(suggestions) { suggestion ->
                    val take = {
                        // the suggestion leaves with the list, and would take the keyboard with it
                        field.requestFocus()
                        closed = true
                        onType(suggestion)
                    }
                    Line(suggestion, Modifier.fillMaxWidth().clickable(onClick = take).padding(8.dp))
                }
            }
        }
    }
}

@Composable
private fun Progress(
    bar: RunItem.Bar?,
    onCancel: () -> Unit,
) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f)) {
            if (bar == null) LinearProgressIndicator(Modifier.fillMaxWidth()) else BarItem(bar)
        }
        TextButton(onClick = onCancel) { Text("Cancel") }
    }
}

/** The reason of the last failure, which may be long, and the way to try the same again. */
@Composable
private fun Failure(
    message: String,
    free: Boolean,
    onRetry: () -> Unit,
) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        Message(Modifier.weight(1f)) { Wrong(message) }
        TextButton(onClick = onRetry, enabled = free) { Text("Try again") }
    }
}

@Composable
private fun Rows(
    tab: TabSpec,
    rows: List<ListRow>,
    free: Boolean,
    revealLabel: String,
    scroll: LazyListState,
    session: ListSession,
    onFile: (String) -> Unit,
    modifier: Modifier,
) {
    BoxWithConstraints(modifier.fillMaxWidth()) {
        // together they leave the row's text half of the width
        val label = minOf(LABEL_WIDTH, maxWidth / 2 / tab.buttons.size.coerceAtLeast(1))
        Scrolled(scroll, Modifier.fillMaxSize()) {
            items(rows.size) { RowView(tab, rows[it], free, revealLabel, session, label, onFile) }
        }
    }
}

/** What one action of a row does, and what it is called where that differs from what the plugin called it. */
private class Press(
    val enabled: Boolean,
    val label: String?,
    val run: () -> Unit,
)

/** Null for a file that the server has not confirmed, which leaves nothing to open. */
private fun press(
    action: RowAction,
    row: ListRow,
    free: Boolean,
    revealLabel: String,
    session: ListSession,
    onFile: (String) -> Unit,
): Press? =
    when (action) {
        is RowAction.Run -> {
            Press(free, null) { session.run(action, row.values) }
        }

        is RowAction.Open -> {
            row.files[action.column]?.let { path ->
                Press(true, revealLabel.takeUnless { canOpen(File(path).name) }) { onFile(path) }
            }
        }
    }

@Composable
private fun RowView(
    tab: TabSpec,
    row: ListRow,
    free: Boolean,
    revealLabel: String,
    session: ListSession,
    buttonWidth: Dp,
    onFile: (String) -> Unit,
) {
    val line = visible(fill(tab.line, row.values).orEmpty())
    val click = tab.click?.let { press(it, row, free, revealLabel, session, onFile) }
    val spoken = click?.label?.let { "$it, $line" } ?: line
    Row(verticalAlignment = Alignment.CenterVertically) {
        val reached =
            when {
                click != null -> Modifier.clickable(enabled = click.enabled, onClick = click.run)

                // with nothing to reach in it, the keyboard could not scroll to it
                tab.buttons.isEmpty() -> Modifier.focusable()

                else -> Modifier
            }
        Column(
            Modifier
                .weight(1f)
                .then(reached)
                .semantics(mergeDescendants = true) { contentDescription = spoken }
                .padding(vertical = 6.dp, horizontal = 4.dp),
        ) {
            Line(line)
            tab.detail?.let {
                Text(
                    visible(fill(it, row.values).orEmpty()),
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            click?.label?.let {
                Text(it, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
            }
        }
        for (button in tab.buttons) {
            val press = press(button.action, row, free, revealLabel, session, onFile) ?: continue
            val label = press.label ?: button.label
            TextButton(
                onClick = press.run,
                enabled = press.enabled,
                modifier = Modifier.widthIn(max = buttonWidth).semantics { contentDescription = "${visible(label)}, $line" },
            ) { Line(label) }
        }
    }
    HorizontalDivider()
}

@Composable
private fun Status(
    spec: StatusSpec,
    ui: ListUi,
    free: Boolean,
    session: ListSession,
) {
    val row = ui.tables[spec.table]?.firstOrNull()
    Column {
        HorizontalDivider()
        Row(
            Modifier.fillMaxWidth().heightIn(min = 48.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val line = if (row == null) spec.empty else fill(spec.line, row.values).orEmpty()
            Line(line, Modifier.weight(1f))
            val button = spec.button
            if (row != null && button != null) {
                Button(
                    onClick = { session.run(button.run, row.values) },
                    enabled = free,
                    modifier =
                        Modifier.widthIn(max = LABEL_WIDTH).semantics {
                            contentDescription = "${visible(button.label)}, ${visible(line)}"
                        },
                ) { Line(button.label) }
            }
        }
    }
}

/** `0:07`, `12:30`, `1:02:03`. */
private fun clockText(seconds: Long): String {
    val tail = "%02d".format(seconds % 60)
    val minutes = seconds / 60
    return if (minutes < 60) "$minutes:$tail" else "${minutes / 60}:${"%02d".format(minutes % 60)}:$tail"
}

/**
 * A question with a clock: what runs, for how long, and the button that answers it. The button takes no click at first,
 * so that a double click on what started the run cannot press it, and it never has the keyboard on its own. Cancel asks
 * first.
 */
@Composable
private fun ClockBar(
    clock: ListPhase.Clock,
    session: ListSession,
    scope: CoroutineScope,
) {
    var seconds by remember { mutableStateOf(session.seconds(clock)) }
    var asks by remember { mutableStateOf(false) }
    val deaf = settling(Unit)
    LaunchedEffect(Unit) {
        while (true) {
            delay(TICK_MS)
            seconds = session.seconds(clock)
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        HorizontalDivider()
        Text(visible(clock.message), maxLines = 2, overflow = TextOverflow.Ellipsis)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(
                clockText(seconds),
                Modifier.weight(1f),
                style = MaterialTheme.typography.titleLarge,
                fontFamily = FontFamily.Monospace,
            )
            Button(
                onClick = { scope.launch { session.press() } },
                modifier = Modifier.widthIn(max = LABEL_WIDTH).deafWhile(deaf).semantics { contentDescription = visible(clock.label) },
            ) { Line(clock.label) }
            OutlinedButton(onClick = { asks = true }) { Text("Cancel") }
        }
    }
    if (asks) {
        YesOrNo(
            text = clock.cancel ?: "Cancel the run?",
            yes = "Cancel run",
            no = "Keep going",
            onYes = {
                asks = false
                scope.launch { session.cancel() }
            },
            onNo = { asks = false },
            onDismiss = { asks = false },
        )
    }
}
