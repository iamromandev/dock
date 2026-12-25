package dev.dock.cross.desktop

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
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
import dev.dock.cross.FieldKind
import dev.dock.cross.MAC_PLUGIN
import dev.dock.cross.MacSession
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

private data class Selected(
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
) {
    var selected by remember { mutableStateOf<Selected?>(null) }
    var ownRun by remember { mutableStateOf<String?>(null) }
    Row(Modifier.fillMaxSize()) {
        LazyColumn(Modifier.width(280.dp).fillMaxHeight().padding(8.dp)) {
            items(state.plugins) { plugin ->
                Text(plugin.id, style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(top = 8.dp))
                for (command in plugin.commands) {
                    Column(Modifier.fillMaxWidth().clickable { selected = Selected(plugin.id, command) }.padding(vertical = 4.dp)) {
                        Text(command.name)
                        if (command.summary.isNotEmpty()) Text(command.summary, style = MaterialTheme.typography.bodySmall)
                    }
                }
                HorizontalDivider()
            }
        }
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
                    if (command != null) selected = Selected(MAC_PLUGIN, command)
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
                            Text("Pick a command.")
                        } else {
                            CommandForm(sel, client, state, scope, ownRun, Modifier.heightIn(max = most)) { ownRun = it }
                        }
                        shown?.let { RunView(it, client, scope, Modifier.weight(1f), tools) }
                    }
                }
            }
        }
    }
}

@Composable
private fun CommandForm(
    sel: Selected,
    client: DockClient,
    state: ClientState,
    scope: CoroutineScope,
    ownRun: String?,
    modifier: Modifier,
    onRun: (String?) -> Unit,
) {
    var form by remember(sel) { mutableStateOf(FormState.initial(sel.command)) }
    var localError by remember(sel) { mutableStateOf<String?>(null) }
    val active = state.run?.let { it.done == null } ?: false

    Column(modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("${sel.plugin} ${sel.command.name}", style = MaterialTheme.typography.titleMedium)
        val fields = form.fields
        if (fields == null) {
            OutlinedTextField(
                form.raw,
                { form = form.withRaw(it) },
                label = { Text("Inputs (JSON object, optional)") },
                minLines = 3,
                modifier = Modifier.fillMaxWidth(),
            )
        } else {
            for (f in fields) {
                val label = if (f.required) "${f.name} *" else f.name
                val value = form.values[f.name].orEmpty()
                when (f.kind) {
                    FieldKind.Checkbox -> {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Checkbox(value == "true", { form = form.with(f.name, it.toString()) })
                            Text(label)
                        }
                    }

                    FieldKind.Lines -> {
                        OutlinedTextField(
                            value,
                            { form = form.with(f.name, it) },
                            label = { Text("$label (one per line)") },
                            minLines = 2,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }

                    FieldKind.Text, FieldKind.Number -> {
                        OutlinedTextField(
                            value,
                            { form = form.with(f.name, it) },
                            label = { Text(label) },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                }
            }
        }
        localError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
        ErrorList(splitErrors(state.errors, ownRun).first, client)
        Button(
            enabled = !active,
            onClick = {
                form.build(sel.command).fold(
                    {
                        localError = null
                        scope.launch { onRun(client.run(sel.plugin, sel.command.name, it)) }
                    },
                    { localError = it.message },
                )
            },
        ) { Text("Run") }
    }
}

@Composable
private fun ErrorList(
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
