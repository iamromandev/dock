package dev.dock.cross.desktop

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import dev.dock.cross.PluginInfo
import dev.dock.cross.grantText
import dev.dock.cross.programText
import dev.dock.cross.wantedApproval
import dev.dock.cross.wantedRemoval
import dev.dock.cross.wantedUpdate

private const val FLOWS = "Queued and scheduled flows that use this plugin have to be added again."

/**
 * Above the form of an installed plugin: its version, the update there is, and what can be done about it, else the commands.
 * [managing] is whether the group with its removal is open; it is kept while a question takes the place of all this.
 */
@Composable
internal fun PluginHeader(
    plugin: PluginInfo,
    installed: Set<String>,
    copy: CopyText,
    changes: ChangeFlow?,
    managing: MutableState<Boolean>,
    modifier: Modifier = Modifier,
) {
    var manage by managing
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("${plugin.id}, version ${plugin.version}", style = MaterialTheme.typography.bodySmall)
        val update = plugin.update
        if (update != null) {
            Text("Update available: ${update.version}", style = MaterialTheme.typography.titleSmall)
            val adds = update.adds.map(::grantText) + listOfNotNull(update.program?.let(::programText))
            if (adds.isEmpty()) {
                Text("It asks for nothing new.")
            } else {
                Text("It adds:")
                adds.forEach { Text(it) }
            }
            Needs(update.needs.filterNot { it in installed }, installed)
            val wanted = plugin.wantedUpdate(installed)
            if (wanted == null) {
                Text(SEVERAL_FOLDERS)
            } else if (changes == null) {
                CopyCommand("dock plugin install ${plugin.id}", copy)
            } else {
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                    ChangeButton("Update", "Update ${plugin.id} to ${update.version}", wanted, changes)
                    Text(FLOWS, style = MaterialTheme.typography.bodySmall)
                }
            }
        }
        plugin.wantedApproval()?.let { wanted ->
            Text("It is not allowed to start its own program on this Mac:")
            wanted.program?.let { Text("${it.command}, port ${it.port}", fontFamily = FontFamily.Monospace) }
            if (changes != null) ChangeButton("Allow…", "Allow the program of ${plugin.id} ${plugin.version}", wanted, changes)
        }
        val wanted = plugin.wantedUpdate(installed) ?: plugin.wantedApproval()
        if (changes == null && wanted != null) Text(TURN_ON)
        GroupHeader("Manage", manage) { manage = !manage }
        if (manage && changes != null) {
            ChangeButton("Remove", "Remove ${plugin.id} ${plugin.version}", plugin.wantedRemoval(), changes)
        } else if (manage) {
            CopyCommand(removeCommand(plugin.id), copy)
            if (wanted == null) Text(TURN_ON) // else it is above
        }
    }
}
