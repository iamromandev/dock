package dev.dock.cross.desktop

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import dev.dock.cross.AvailablePlugin
import dev.dock.cross.grantText
import dev.dock.cross.programText
import dev.dock.cross.wantedInstall

/** What a plugin that is not installed is, asks for and needs, and the button or the command that installs it. */
@Composable
internal fun MissingPane(
    plugin: AvailablePlugin,
    name: String,
    installed: Set<String>,
    copy: CopyText,
    changes: ChangeFlow?,
    modifier: Modifier = Modifier,
) {
    val wanted = plugin.wantedInstall(installed)
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Column(
            Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            About(plugin, name, installed)
            if (wanted == null) {
                Text(SEVERAL_FOLDERS)
            } else if (changes == null) {
                CopyCommand("dock plugin install ${plugin.id}", copy)
                Text(TURN_ON)
            }
        }
        if (wanted != null && changes != null) ChangeButton("Install", "Install ${plugin.id} ${plugin.version}", wanted, changes)
    }
}

@Composable
private fun About(
    plugin: AvailablePlugin,
    name: String,
    installed: Set<String>,
) {
    Text(name, style = MaterialTheme.typography.titleMedium)
    Text("${plugin.id}, version ${plugin.version}")
    if (plugin.description.isNotEmpty()) Text(plugin.description)
    val asked = plugin.grants.map(::grantText) + listOfNotNull(plugin.program?.let(::programText))
    if (asked.isEmpty()) {
        Text("It asks for nothing.")
    } else {
        Text("It asks for:", style = MaterialTheme.typography.titleSmall)
        asked.forEach { Text(it) }
    }
    Needs(plugin.needs, installed)
}

/** The other plugins that a run starts, each with whether it is there; nothing when there are none. */
@Composable
internal fun Needs(
    needs: List<String>,
    installed: Set<String>,
) {
    if (needs.isEmpty()) return
    Text("It needs:", style = MaterialTheme.typography.titleSmall)
    needs.forEach { Text("$it, ${if (it in installed) "installed" else "not installed"}") }
}
