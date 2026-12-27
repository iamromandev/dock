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
import androidx.compose.material3.MaterialTheme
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
import androidx.compose.ui.unit.dp
import dev.dock.cross.ClientState
import dev.dock.cross.CommandInfo
import dev.dock.cross.DockClient
import dev.dock.cross.Kept
import dev.dock.cross.MAC_PLUGIN
import dev.dock.cross.MacSession
import dev.dock.cross.installedRows
import dev.dock.cross.keep
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

internal data class Selected(
    val plugin: String,
    val command: CommandInfo,
)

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
) {
    var selected by remember { mutableStateOf<Selected?>(null) }
    var ownRun by remember { mutableStateOf<String?>(null) }
    // what the last new list did to the chosen command
    var note by remember { mutableStateOf<String?>(null) }
    // the chosen command that a list no longer had, which the note names
    var gone by remember { mutableStateOf<Selected?>(null) }

    fun open(command: Selected) {
        selected = command
        note = null
        gone = null
    }
    // the count also moves for a list that equals the one before
    LaunchedEffect(state.lists, state.plugins) {
        val old = selected
        if (old == null) {
            val missing = gone ?: return@LaunchedEffect
            if (keep(missing.plugin, missing.command, state.plugins) != Kept.Gone) {
                note = null
                gone = null
            }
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
                selected = null
                gone = old
                note = "${old.command.ui?.title ?: old.command.name} is no longer in the list."
            }
        }
    }
    Row(Modifier.fillMaxSize()) {
        val rows = remember(state.plugins) { installedRows(state.plugins) }
        PluginList(
            rows,
            onRefresh = { scope.launch { client.list() } },
            onOpen = { open(Selected(it.key.plugin, it.command)) },
            modifier = Modifier.width(280.dp).fillMaxHeight().padding(8.dp),
        )
        Column(Modifier.weight(1f).fillMaxHeight().padding(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            val sel = selected
            val onMac = sel != null && isMac(sel.plugin)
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
                MacScreen(mac, scope, Modifier.weight(1f))
                shown?.let { RunView(it, client, scope, Modifier.weight(1f), tools) }
            } else {
                BoxWithConstraints(Modifier.weight(1f)) {
                    // a form leaves a run at least half of the room, and both scroll; what a short one does not use is the run's
                    val most = if (shown == null) maxHeight else maxHeight / 2
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        if (sel == null) {
                            Text(note ?: "Pick a command.")
                        } else {
                            note?.let { Text(it) }
                            CommandForm(sel, client, state, scope, ownRun, Modifier.heightIn(max = most), chooseFiles) {
                                ownRun = it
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
