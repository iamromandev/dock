package dev.dock.cross.desktop

import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.PrimaryTabRow
import androidx.compose.material3.Switch
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import dev.dock.cross.Checklist
import dev.dock.cross.DiskBar
import dev.dock.cross.GroupTotal
import dev.dock.cross.MacPhase
import dev.dock.cross.MacSession
import dev.dock.cross.MacTab
import dev.dock.cross.MacUi
import dev.dock.cross.PickRow
import dev.dock.cross.RunItem
import dev.dock.cross.active
import dev.dock.cross.formatSize
import dev.dock.cross.macLimit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** Scan, tick and clean. What may be sent is up to the [session]; this only shows its phase and passes the clicks on. */
@Composable
fun MacScreen(
    session: MacSession,
    scope: CoroutineScope,
    modifier: Modifier = Modifier,
    chooseFolders: () -> List<String> = ::chooseFolders,
) {
    val ui by session.state.collectAsState()
    val phase = ui.shown
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        val fill = Modifier.weight(1f, fill = false)
        Text("Clean this Mac", style = MaterialTheme.typography.titleMedium)
        PrimaryTabRow(ui.tab.ordinal) {
            Tab(ui.tab == MacTab.Caches, { session.show(MacTab.Caches) }, text = { Text("Caches") })
            Tab(ui.tab == MacTab.Large, { session.show(MacTab.Large) }, text = { Text("Large files") })
        }
        if (ui.tab == MacTab.Caches) ui.disk?.let { Disk(it) }
        ui.notice?.let { Problem(it) }
        if (ui.blocked) MacBusy(session, scope)
        // while the run needs the user or is at work, there is nothing to start
        if (!phase.active || phase is MacPhase.Listed) {
            when (ui.tab) {
                MacTab.Caches -> {
                    Row(horizontalArrangement = Arrangement.spacedBy(16.dp), verticalAlignment = Alignment.CenterVertically) {
                        Button(onClick = { scope.launch { session.scan() } }, enabled = !ui.blocked) { Text("Scan") }
                        ForGood(ui.permanent, !ui.blocked, session::setPermanent)
                    }
                }

                MacTab.Large -> {
                    Search(ui, session, chooseFolders) { scope.launch { session.find() } }
                }
            }
        }
        when (phase) {
            is MacPhase.Scanning -> {
                phase.warning?.let { Text("warning: $it", color = MaterialTheme.colorScheme.tertiary) }
                Progress(phase.bar) { scope.launch { session.cancel() } }
            }

            is MacPhase.Working -> {
                Progress(phase.bar) { scope.launch { session.cancel() } }
            }

            is MacPhase.Listed -> {
                Items(
                    phase,
                    session,
                    fill,
                    overview = ui.tab == MacTab.Caches,
                    onClose = { scope.launch { session.close() } },
                    onClean = { scope.launch { session.clean() } },
                )
            }

            is MacPhase.Confirming -> {
                Confirmation(
                    phase,
                    onGoOn = { scope.launch { session.confirm() } },
                    onStop = { scope.launch { session.stop() } },
                    fill,
                )
            }

            is MacPhase.Typing -> {
                Word(
                    phase,
                    onType = { scope.launch { session.type(it) } },
                    onStop = { scope.launch { session.cancel() } },
                    fill,
                )
            }

            MacPhase.Idle -> {
                Text(
                    when (ui.tab) {
                        MacTab.Caches -> "Scan looks for caches and logs."
                        MacTab.Large -> "Find looks in your folders for large files and files that nobody used for long."
                    } + " Nothing is removed before you choose it and say yes.",
                )
            }

            MacPhase.Closed -> {
                Text("Nothing was removed.")
            }

            MacPhase.Lost -> {
                Text("The last run is no longer connected to this screen, so its result is not known. Search again to see what is there.")
            }

            MacPhase.Outdated -> {
                Problem("The mac plugin asked something this screen does not know, so the run was ended without an answer.")
                if (ui.confirmed) Text("You had already said yes, so the result is not known. Search again to see what is there.")
                Text("The plugin needs an update. In the dock folder, run: dock plugin install plugins/mac")
            }

            is MacPhase.Failed -> {
                Problem(phase.message)
            }

            is MacPhase.Finished -> {
                Lines(phase.text, fill)
                if (!phase.ok) Problem("The run did not succeed: ${phase.error}")
            }
        }
    }
}

/**
 * Why nothing else can run while the mac screen has a run open; only a list without a yes can be closed from here.
 * [onGo] opens the mac screen.
 */
@Composable
internal fun MacBusy(
    mac: MacSession,
    scope: CoroutineScope,
    onGo: () -> Unit = {},
) {
    val ui by mac.state.collectAsState()
    val open = ui.phase is MacPhase.Listed || ui.phase is MacPhase.Confirming || ui.phase is MacPhase.Typing
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(if (open) "The mac list is open." else "The mac screen is still busy.")
        TextButton(
            onClick = {
                ui.runTab?.let(mac::show)
                onGo()
            },
        ) { Text(if (open) "Go to the list" else "Go to the mac screen") }
        if (open) TextButton(onClick = { scope.launch { mac.close() } }) { Text("Close the list") }
    }
}

/** Used and free space; after a clean also what was free before, and where a move went. */
@Composable
private fun Disk(bar: DiskBar) {
    val style = MaterialTheme.typography.bodySmall
    val used = bar.space.total - bar.space.free
    val before = bar.freeBefore?.let { " (${formatSize(it)} free before)" }.orEmpty()
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("Disk: ${formatSize(used)} used, ${formatSize(bar.space.free)} free$before", style = style)
        if (bar.space.total > 0) {
            LinearProgressIndicator(progress = { used.toFloat() / bar.space.total }, modifier = Modifier.fillMaxWidth())
        }
        bar.note?.let { Text(it, style = style) }
    }
}

/** The switch and its text are one element for the mouse, the keyboard and a screen reader. */
@Composable
private fun ForGood(
    on: Boolean,
    enabled: Boolean,
    onChange: (Boolean) -> Unit,
) {
    Row(
        Modifier.toggleable(value = on, enabled = enabled, role = Role.Switch, onValueChange = onChange),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Switch(on, onCheckedChange = null, enabled = enabled)
        Text("Delete for good")
    }
}

/** Where to look for large and old files, and from which size and age on. */
@Composable
private fun Search(
    ui: MacUi,
    session: MacSession,
    chooseFolders: () -> List<String>,
    onFind: () -> Unit,
) {
    // kept here too: the session's state comes back too late for a text field
    var minMb by remember { mutableStateOf(ui.minMb) }
    var days by remember { mutableStateOf(ui.days) }
    Column(Modifier.heightIn(max = 120.dp).verticalScroll(rememberScrollState())) {
        for (folder in ui.folders) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                MiddleLine(folder, MaterialTheme.typography.bodySmall, Modifier.weight(1f))
                TextButton(
                    onClick = { session.removeFolder(folder) },
                    modifier = Modifier.semantics { contentDescription = "Remove ${visible(folder)}" },
                ) { Text("Remove") }
            }
        }
    }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        OutlinedButton(onClick = { session.addFolders(chooseFolders()) }) { Text("Add folders") }
        Limit("Smallest size in MB", minMb) {
            minMb = it
            session.setLimits(minMb, days)
        }
        Limit("Age in days", days) {
            days = it
            session.setLimits(minMb, days)
        }
        Button(onClick = onFind, enabled = ui.canFind && !ui.blocked) { Text("Find") }
    }
}

@Composable
private fun Limit(
    label: String,
    value: String,
    onChange: (String) -> Unit,
) {
    val bad = macLimit(value) == null
    OutlinedTextField(
        value,
        onChange,
        Modifier.width(180.dp),
        label = { Text(label) },
        supportingText = if (bad) ({ Text("1 to 1000000") }) else null,
        isError = bad,
        singleLine = true,
    )
}

@Composable
private fun Problem(text: String) = Text(text, color = MaterialTheme.colorScheme.error)

/** mac's own text; it takes the focus, so that the keyboard can scroll it. */
@Composable
private fun Lines(
    text: String,
    modifier: Modifier = Modifier,
) {
    if (text.isEmpty()) return
    Text(
        text,
        modifier.verticalScroll(rememberScrollState()).focusable(),
        fontFamily = FontFamily.Monospace,
        style = MaterialTheme.typography.bodySmall,
    )
}

@Composable
private fun Progress(
    bar: RunItem.Bar?,
    onCancel: () -> Unit,
) {
    if (bar == null) LinearProgressIndicator(Modifier.fillMaxWidth()) else BarItem(bar)
    Button(onClick = onCancel) { Text("Cancel") }
}

@Composable
private fun Items(
    phase: MacPhase.Listed,
    session: MacSession,
    modifier: Modifier,
    overview: Boolean,
    onClose: () -> Unit,
    onClean: () -> Unit,
) {
    val list = phase.list
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (overview) Overview(list, session::filterBy)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(onClick = { session.tickShown(true) }) { Text("Tick all shown") }
            TextButton(onClick = { session.tickShown(false) }) { Text("Untick all shown") }
            TextButton(onClick = onClose) { Text("Close the list") }
        }
        PickList(list, session::tick, Modifier.weight(1f, fill = false))
        Lines(phase.notes, Modifier.heightIn(max = 120.dp))
        if (phase.outOfDate) OutOfDate("Search again to clean.")
        Button(onClick = onClean, enabled = list.chosen.isNotEmpty() && !phase.outOfDate, modifier = Modifier.align(Alignment.End)) {
            Text(cleanText(list, phase.permanent))
        }
    }
}

/** The categories with their totals; a click shows only the items of one. */
@Composable
private fun Overview(
    list: Checklist,
    onFilter: (String) -> Unit,
) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        for (group in list.groups) {
            val filtered = list.filter == group.name
            FilterChip(
                selected = filtered,
                onClick = { onFilter(group.name) },
                label = { Text(groupText(group)) },
                leadingIcon = if (filtered) ({ Text("✓") }) else null,
            )
        }
    }
}

private fun groupText(group: GroupTotal): String {
    val ticked = if (group.tickedSize > 0) ", ${formatSize(group.tickedSize)} ticked" else ""
    return "${group.name} ${formatSize(group.size)} (${group.count})$ticked"
}

/** [permanent] is what the run was started with, not what the switch says. */
private fun cleanText(
    list: Checklist,
    permanent: Boolean,
): String {
    val what = "${itemCount(list.chosen.size)} (${formatSize(list.chosenSize)})"
    return if (permanent) "Delete $what for good" else "Move $what to the Trash"
}

@Composable
private fun OutOfDate(hint: String) = Problem("This list is out of date: it works for 10 minutes. $hint")

/**
 * mac's question with every chosen item. Stop has the focus at first and Escape stops. The button to go on is at the
 * other side than the clean button, so that a double click on that one cannot reach it.
 */
@Composable
private fun Confirmation(
    phase: MacPhase.Confirming,
    onGoOn: () -> Unit,
    onStop: () -> Unit,
    modifier: Modifier,
) {
    val stop = remember { FocusRequester() }
    Column(
        modifier.onPreviewKeyEvent { event ->
            if (event.key == Key.Escape && event.type == KeyEventType.KeyDown) onStop()
            event.key == Key.Escape
        },
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        // the buttons take the place of the [y/N]
        Text(phase.question.trimEnd().removeSuffix("[y/N]"), style = MaterialTheme.typography.titleSmall)
        LazyColumn(Modifier.weight(1f, fill = false).fillMaxWidth()) {
            items(phase.rows, key = { it.key }) { ChosenRow(it) }
        }
        if (phase.outOfDate) OutOfDate("Stop, then search again.")
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Button(onClick = onGoOn, enabled = !phase.outOfDate) { Text(if (phase.permanent) "Delete for good" else "Move to the Trash") }
            OutlinedButton(onClick = onStop, modifier = Modifier.focusRequester(stop)) { Text("Stop") }
        }
    }
    LaunchedEffect(Unit) { stop.requestFocus() }
}

/**
 * mac's last question before a permanent delete. The field starts empty and says nothing of what to type but mac's own
 * question; what the user types is passed on as it is. Enter in an empty field does nothing, and Escape stops.
 */
@Composable
private fun Word(
    phase: MacPhase.Typing,
    onType: (String) -> Unit,
    onStop: () -> Unit,
    modifier: Modifier,
) {
    var text by remember { mutableStateOf("") }
    val field = remember { FocusRequester() }
    val ready = text.isNotEmpty() && !phase.outOfDate
    Column(
        modifier.onPreviewKeyEvent { event ->
            if (event.key == Key.Escape && event.type == KeyEventType.KeyDown) onStop()
            event.key == Key.Escape
        },
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Lines(phase.details, Modifier.weight(1f, fill = false))
        if (phase.outOfDate) OutOfDate("Stop, then search again.")
        OutlinedTextField(
            text,
            { text = it },
            Modifier.fillMaxWidth().focusRequester(field).onPreviewKeyEvent { event ->
                val enter = event.key == Key.Enter || event.key == Key.NumPadEnter
                if (enter && event.type == KeyEventType.KeyDown && ready) onType(text)
                enter
            },
            label = { Text(phase.question.trimEnd()) },
            singleLine = true,
        )
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Button(onClick = { onType(text) }, enabled = ready) { Text("Delete now") }
            OutlinedButton(onClick = onStop) { Text("Stop") }
        }
    }
    LaunchedEffect(Unit) { field.requestFocus() }
}

/** The path is shown in full, over more lines if it must; it takes the focus, so that the keyboard can scroll the list. */
@Composable
private fun ChosenRow(row: PickRow) {
    val style = MaterialTheme.typography.bodySmall
    Row(
        Modifier
            .fillMaxWidth()
            .focusable()
            .semantics(mergeDescendants = true) {}
            .padding(vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        row.cells.firstOrNull()?.let { Text(it, Modifier.weight(1f), style = style) }
        for (cell in row.cells.drop(1)) Text(cell, Modifier.weight(2f), style = style)
        row.size?.let { Text(formatSize(it), style = style) }
    }
    HorizontalDivider()
}
