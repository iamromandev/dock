package dev.dock.cross.desktop

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import dev.dock.cross.ChangeKind
import dev.dock.cross.ClientState
import dev.dock.cross.CommandInfo
import dev.dock.cross.ConnState
import dev.dock.cross.DockClient
import dev.dock.cross.Kept
import dev.dock.cross.ListSessions
import dev.dock.cross.MAC_PLUGIN
import dev.dock.cross.MacSession
import dev.dock.cross.RowState
import dev.dock.cross.availableRows
import dev.dock.cross.installedRows
import dev.dock.cross.keep
import dev.dock.cross.wantedApproval
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** What was chosen in the list. */
internal sealed interface Opened {
    val plugin: String

    /** What its row is called. */
    val row: String
}

internal data class Selected(
    override val plugin: String,
    val command: CommandInfo,
) : Opened {
    override val row get() = command.ui?.title ?: command.name
}

/** A plugin without a form: not installed, or installed and no longer loading. */
internal data class Formless(
    override val plugin: String,
    override val row: String,
) : Opened

private val HEADER_HEIGHT = 240.dp

/** What another plugin's run gets below a list screen. */
private val RUN_HEIGHT = 160.dp

/** Whether the plugin has the mac screen instead of the plain form. */
fun isMac(pluginId: String): Boolean = pluginId == MAC_PLUGIN

@Composable
fun PluginsScreen(
    client: DockClient,
    state: ClientState,
    mac: MacSession,
    scope: CoroutineScope,
    tools: ResultTools = ResultTools(),
    chooseFiles: ChooseFiles = fileChooser(null),
    copy: CopyText = clipboardText(),
    sessions: ListSessions = remember(client) { ListSessions(client, scope, System::currentTimeMillis) },
) {
    var selected by remember { mutableStateOf<Opened?>(null) }
    var ownRun by remember { mutableStateOf<String?>(null) }
    // what the last new list did to the chosen command
    var note by remember { mutableStateOf<String?>(null) }
    // what was chosen that a list no longer had, which the note names
    var gone by remember { mutableStateOf<Opened?>(null) }
    // the plugin that was removed here, when it is the note that says so: until it is installed again, not only offered
    var removed by remember { mutableStateOf<String?>(null) }
    val scrolls = remember(sessions) { ListScrolls() }
    val connected = state.conn as? ConnState.Connected
    val ui = rememberCoroutineScope()
    val flow =
        remember(client) {
            // the form of a plugin forgets by itself, but what was entered for mac is in its session
            ChangeFlow(client, ui, forget = { if (isMac(it)) mac.forgetInput() }) { selected?.plugin }
        }
    // null when the server changes nothing: then the commands for a terminal are shown
    val changes = flow.takeIf { connected?.allowInstall == true }

    fun open(what: Opened) {
        selected = what
        note = null
        gone = null
        removed = null
    }

    // by hand, which drops a question; it opened from the plugin that was chosen before
    fun choose(what: Opened) {
        flow.drop()
        open(what)
    }

    fun close(
        what: Opened,
        said: String,
    ) {
        selected = null
        gone = what
        note = said
    }
    // the count also moves for a list that equals the one before
    LaunchedEffect(state.lists, state.plugins) {
        flow.listed(state)
        val installed = state.plugins.associateBy { it.id }

        fun offered(id: String) = state.available.any { it.id == id }

        // no longer loads but has an update, so its row is there
        fun formless(id: String) = installed[id]?.let { it.commands.isEmpty() && it.update != null } == true
        flow.removed(state)?.let { plugin ->
            val old = selected?.takeIf { it.plugin == plugin } ?: return@let
            close(old, "${old.row} was removed.")
            removed = plugin
        }
        when (val old = selected) {
            null -> {
                val back =
                    when (val missing = gone) {
                        null -> false
                        is Selected -> formless(missing.plugin) || keep(missing.plugin, missing.command, state.plugins) != Kept.Gone
                        is Formless -> missing.plugin in installed || (removed == null && offered(missing.plugin))
                    }
                if (back) {
                    note = null
                    gone = null
                    removed = null
                }
            }

            is Formless -> {
                // installed or repaired meanwhile, in a terminal: its form
                val commands = installed[old.plugin]?.commands.orEmpty()
                val command = commands.firstOrNull { (it.ui?.title ?: it.name) == old.row } ?: commands.firstOrNull()
                if (command != null) {
                    open(Selected(old.plugin, command))
                } else if (old.plugin !in installed && !offered(old.plugin)) {
                    val unlisted = old.plugin !in state.installed
                    close(old, if (unlisted) "${old.row} is no longer in the list." else "${old.row} is installed, but it does not load.")
                }
            }

            is Selected -> {
                if (formless(old.plugin)) {
                    open(Formless(old.plugin, old.plugin))
                    return@LaunchedEffect
                }
                when (val kept = keep(old.plugin, old.command, state.plugins)) {
                    is Kept.Same -> {
                        selected = old.copy(command = kept.command)
                        note = null
                    }

                    is Kept.Changed -> {
                        selected = old.copy(command = kept.command)
                        // drawn above a form only, so never on the mac screen
                        note = "The form of this command has changed, so it starts anew."
                    }

                    Kept.Gone -> {
                        val broken = old.plugin !in installed && old.plugin in state.installed
                        val where = if (offered(old.plugin)) "installed" else "in the list"
                        close(old, if (broken) "${old.row} is installed, but it does not load." else "${old.row} is no longer $where.")
                    }
                }
            }
        }
    }
    Row(Modifier.fillMaxSize()) {
        val rows = remember(state.plugins) { installedRows(state.plugins) }
        val missing = remember(state.available) { availableRows(state.available) }
        PluginList(
            rows,
            missing,
            onRefresh = { scope.launch { client.list(catalog = true) } },
            onOpen = { row ->
                val command = row.command?.takeIf { row.state != RowState.NotInstalled }
                choose(command?.let { Selected(row.key.plugin, it) } ?: Formless(row.key.plugin, row.name))
            },
            modifier = Modifier.width(280.dp).fillMaxHeight().padding(8.dp),
        )
        Column(Modifier.weight(1f).fillMaxHeight().padding(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            val sel = selected
            val onMac = sel is Selected && isMac(sel.plugin)
            val asked = flow.asked
            // whether a file field is a picker is up to the server
            val memory = (sel as? Selected)?.let { rememberForm(it, connected?.pickFiles == true) }
            val managing = key(sel?.plugin) { remember { mutableStateOf(false) } }
            // a server that sends no version has nothing to say above a form
            val header: @Composable (String, Modifier) -> Unit = { id, modifier ->
                val plugin = state.plugins.firstOrNull { it.id == id && it.version != null }
                if (plugin != null) PluginHeader(plugin, state.installed, copy, changes, managing, modifier)
            }
            // where no form scrolls it
            val scrolled = key(sel?.plugin) { rememberScrollState() }
            val bounded = Modifier.heightIn(max = HEADER_HEIGHT).verticalScroll(scrolled)
            val listed = (sel as? Selected)?.takeUnless { onMac }?.let { s -> state.plugins.firstOrNull { it.id == s.plugin } }
            val list = listed?.let(sessions::of)
            // in sight for as long as its plugin is chosen, also while a change question takes its place
            if (list != null) {
                DisposableEffect(list) {
                    list.show(true)
                    onDispose { list.show(false) }
                }
            }
            // the mac screen and a list screen show their own runs, with their errors and questions
            val other = state.run?.takeUnless { mac.owns(it.id) || sessions.owner(it.id) != null }
            ErrorList(
                splitErrors(state.errors, ownRun).second.filterKeys { !mac.owns(it) && sessions.owner(it) == null },
                client,
            )
            val active = state.run?.takeIf { it.done == null }
            val owner = active?.let { sessions.owner(it.id) }
            if (active != null && owner != null) {
                // asked here, so that a run whose screen was left is not left waiting
                SessionAsk(active, client, scope)
                if (owner !== list) {
                    ListBusy(owner, active, scope) {
                        val command =
                            state.plugins
                                .firstOrNull { it.id == owner.plugin }
                                ?.commands
                                ?.firstOrNull { it.name == owner.app.command }
                        if (command != null) choose(Selected(owner.plugin, command))
                    }
                }
            }
            val macActive = state.run?.let { mac.owns(it.id) && it.done == null } ?: false
            if (macActive && !onMac) {
                MacBusy(mac, scope) {
                    val command =
                        state.plugins
                            .firstOrNull { isMac(it.id) }
                            ?.commands
                            ?.firstOrNull()
                    if (command != null) choose(Selected(MAC_PLUGIN, command))
                }
            }
            val shown = other?.takeIf { (!onMac && list == null) || it.done == null }
            if (onMac && asked == null) {
                ChangeStatus(flow, state.change)
                header(MAC_PLUGIN, bounded)
                // a question takes the place of all this, so a run that comes back may be where the answer was
                val below = Modifier.weight(1f).deafWhile(flow.justClicked)
                MacScreen(mac, scope, below)
                shown?.let { RunView(it, client, scope, below, tools) }
            } else if (list != null && asked == null) {
                ChangeStatus(flow, state.change)
                val changing = flow.underWay?.let { it.plugin == listed.id && it.kind != ChangeKind.Approve }
                ListScreen(
                    list,
                    listed,
                    scope,
                    tools,
                    scrolls,
                    changes,
                    copy,
                    // as for the mac screen: a question that was here may just have been answered
                    Modifier.weight(1f).deafWhile(flow.justClicked),
                    changing == true,
                    above = { header(listed.id, Modifier) },
                )
                shown?.let { RunView(it, client, scope, Modifier.heightIn(max = RUN_HEIGHT), tools) }
            } else {
                BoxWithConstraints(Modifier.weight(1f)) {
                    // a form leaves a run at least half of the room, and both scroll; what a short one does not use is the run's
                    val most = if (shown == null) maxHeight else maxHeight / 2
                    val offer = state.available.firstOrNull { it.id == sel?.plugin }
                    val open = state.plugins.firstOrNull { it.id == sel?.plugin }
                    val offered = offer != null || open?.update != null || open?.wantedApproval() != null
                    // a short form keeps no room for a removal while that is out of sight
                    val removable = open != null && managing.value
                    // where a change can be made a run keeps its place, or a double click on a button for it could cancel the run
                    val still = shown != null && (asked != null || flow.held || (changes != null && (offered || removable)))
                    val room = if (still) Modifier.height(most) else Modifier.heightIn(max = most)
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        Column(room, verticalArrangement = Arrangement.spacedBy(12.dp)) {
                            val rest = Modifier.weight(1f, fill = false)
                            ChangeStatus(flow, state.change)
                            when {
                                asked != null -> {
                                    key(asked) { ChangeQuestion(asked, { flow.answer(asked, it) }, rest) }
                                }

                                sel == null -> {
                                    Text(note ?: "Pick a command.")
                                }

                                sel is Formless -> {
                                    if (offer != null) {
                                        key(offer.id) {
                                            MissingPane(offer, sel.row, state.installed, copy, changes, rest)
                                        }
                                    } else {
                                        header(sel.plugin, rest.then(bounded))
                                        val update = state.plugins.firstOrNull { it.id == sel.plugin }?.update
                                        val why = if (update == null) "It has no command" else "It no longer loads"
                                        Text("$why, so it has no form.")
                                    }
                                }

                                sel is Selected && memory != null -> {
                                    val changing = flow.underWay?.let { it.plugin == sel.plugin && it.kind != ChangeKind.Approve }
                                    note?.let { Text(it) }
                                    CommandForm(
                                        sel,
                                        memory,
                                        client,
                                        state,
                                        scope,
                                        ownRun,
                                        rest,
                                        chooseFiles,
                                        changing == true,
                                        above = { header(sel.plugin, Modifier) },
                                    ) { ownRun = it }
                                }
                            }
                        }
                        shown?.let { RunView(it, client, scope, Modifier.weight(1f).deafWhile(onMac && flow.justClicked), tools) }
                    }
                }
            }
            // a change question has taken the place of the screen, and a recording must still be saved with its button
            if (list != null && asked != null) ListClock(list, scope)
        }
    }
}

@Composable
internal fun ErrorList(
    errors: Map<String, String>,
    client: DockClient,
) {
    for ((id, message) in errors) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(message, color = MaterialTheme.colorScheme.error, modifier = Modifier.weight(1f))
            TextButton(onClick = { client.clearError(id) }) { Text("Dismiss") }
        }
    }
}
