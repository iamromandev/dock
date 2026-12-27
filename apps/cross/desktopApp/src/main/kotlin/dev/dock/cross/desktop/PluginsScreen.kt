package dev.dock.cross.desktop

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import dev.dock.cross.ClientState
import dev.dock.cross.CommandInfo
import dev.dock.cross.DockClient
import dev.dock.cross.Kept
import dev.dock.cross.MAC_PLUGIN
import dev.dock.cross.MacSession
import dev.dock.cross.RowState
import dev.dock.cross.availableRows
import dev.dock.cross.installedRows
import dev.dock.cross.keep
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** What was chosen in the list. */
internal sealed interface Opened {
    val plugin: String
}

internal data class Selected(
    override val plugin: String,
    val command: CommandInfo,
) : Opened

/** A plugin without a form: not installed, or installed and no longer loading. [name] is that of its row. */
internal data class Formless(
    override val plugin: String,
    val name: String,
) : Opened

private val HEADER_HEIGHT = 240.dp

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
) {
    var selected by remember { mutableStateOf<Opened?>(null) }
    var ownRun by remember { mutableStateOf<String?>(null) }
    // what the last new list did to the chosen command
    var note by remember { mutableStateOf<String?>(null) }
    // what was chosen that a list no longer had, which the note names
    var gone by remember { mutableStateOf<Opened?>(null) }

    fun open(what: Opened) {
        selected = what
        note = null
        gone = null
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
        val installed = state.plugins.associateBy { it.id }

        fun offered(id: String) = state.available.any { it.id == id }

        // no longer loads but has an update, so its row is there
        fun formless(id: String) = installed[id]?.let { it.commands.isEmpty() && it.update != null } == true
        when (val old = selected) {
            null -> {
                val back =
                    when (val missing = gone) {
                        null -> false
                        is Selected -> formless(missing.plugin) || keep(missing.plugin, missing.command, state.plugins) != Kept.Gone
                        is Formless -> missing.plugin in installed || offered(missing.plugin)
                    }
                if (back) {
                    note = null
                    gone = null
                }
            }

            is Formless -> {
                // installed or repaired meanwhile, in a terminal: its form
                val command = installed[old.plugin]?.commands?.firstOrNull()
                if (command != null) {
                    open(Selected(old.plugin, command))
                } else if (old.plugin !in installed && !offered(old.plugin)) {
                    close(old, "${old.name} is no longer in the list.")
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
                        val where = if (offered(old.plugin)) "installed" else "in the list"
                        close(old, "${old.command.ui?.title ?: old.command.name} is no longer $where.")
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
                open(command?.let { Selected(row.key.plugin, it) } ?: Formless(row.key.plugin, row.name))
            },
            modifier = Modifier.width(280.dp).fillMaxHeight().padding(8.dp),
        )
        Column(Modifier.weight(1f).fillMaxHeight().padding(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            val sel = selected
            val onMac = sel is Selected && isMac(sel.plugin)
            // a server that sends no version has nothing to say above a form
            val header: @Composable (String, Modifier) -> Unit = { id, modifier ->
                state.plugins.firstOrNull { it.id == id && it.version != null }?.let { PluginHeader(it, state.installed, copy, modifier) }
            }
            // where no form scrolls it
            val scrolled = key(sel?.plugin) { rememberScrollState() }
            val bounded = Modifier.heightIn(max = HEADER_HEIGHT).verticalScroll(scrolled)
            // the mac screen shows its own run, with its errors and questions
            val other = state.run?.takeUnless { mac.owns(it.id) }
            ErrorList(splitErrors(state.errors, ownRun).second.filterKeys { !mac.owns(it) }, client)
            val macActive = state.run?.let { mac.owns(it.id) && it.done == null } ?: false
            if (macActive && !onMac) {
                MacBusy(mac, scope) {
                    val command =
                        state.plugins
                            .firstOrNull { isMac(it.id) }
                            ?.commands
                            ?.firstOrNull()
                    if (command != null) open(Selected(MAC_PLUGIN, command))
                }
            }
            val shown = other?.takeIf { !onMac || it.done == null }
            if (onMac) {
                header(MAC_PLUGIN, bounded)
                MacScreen(mac, scope, Modifier.weight(1f))
                shown?.let { RunView(it, client, scope, Modifier.weight(1f), tools) }
            } else {
                BoxWithConstraints(Modifier.weight(1f)) {
                    // a form leaves a run at least half of the room, and both scroll; what a short one does not use is the run's
                    val most = if (shown == null) maxHeight else maxHeight / 2
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        when (sel) {
                            null -> {
                                Text(note ?: "Pick a command.")
                            }

                            is Formless -> {
                                val offer = state.available.firstOrNull { it.id == sel.plugin }
                                if (offer != null) {
                                    key(offer.id) {
                                        MissingPane(offer, sel.name, state.installed, copy, Modifier.heightIn(max = most))
                                    }
                                } else {
                                    header(sel.plugin, bounded)
                                    Text("It no longer loads, so it has no form.")
                                }
                            }

                            is Selected -> {
                                note?.let { Text(it) }
                                CommandForm(
                                    sel,
                                    client,
                                    state,
                                    scope,
                                    ownRun,
                                    Modifier.heightIn(max = most),
                                    chooseFiles,
                                    above = { header(sel.plugin, Modifier) },
                                ) { ownRun = it }
                            }
                        }
                        shown?.let { RunView(it, client, scope, Modifier.weight(1f), tools) }
                    }
                }
            }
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
