package dev.dock.cross.desktop

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import dev.dock.cross.PluginInfo
import dev.dock.cross.grantText
import dev.dock.cross.programText

/** Above the form of an installed plugin: its version, the update there is, and the commands for a terminal. */
@Composable
internal fun PluginHeader(
    plugin: PluginInfo,
    installed: Set<String>,
    copy: CopyText,
    modifier: Modifier = Modifier,
) {
    var manage by remember(plugin.id) { mutableStateOf(false) }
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
            if (update.several) Text(SEVERAL_FOLDERS) else CopyCommand("dock plugin install ${plugin.id}", copy)
        }
        GroupHeader("Manage", manage) { manage = !manage }
        if (manage) CopyCommand("dock plugin remove ${plugin.id}", copy)
    }
}
