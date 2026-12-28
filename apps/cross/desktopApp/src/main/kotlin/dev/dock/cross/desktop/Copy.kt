package dev.dock.cross.desktop

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch
import java.awt.datatransfer.StringSelection

/** Puts a text on the clipboard. */
typealias CopyText = suspend (String) -> Unit

internal const val SEVERAL_FOLDERS = "It is in several catalog folders, so install it by its folder in a terminal."

internal const val TURN_ON = "To do this here, start the server with --allow-install."

internal fun removeCommand(plugin: String) = "dock plugin remove $plugin"

@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun clipboardText(): CopyText {
    val clipboard = LocalClipboard.current
    return { clipboard.setClipEntry(ClipEntry(StringSelection(it))) }
}

/** A command for a terminal, with a button that copies it. */
@Composable
internal fun CopyCommand(
    command: String,
    copy: CopyText,
) {
    val scope = rememberCoroutineScope()
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(command, Modifier.weight(1f, fill = false), fontFamily = FontFamily.Monospace)
        TextButton(
            onClick = { scope.launch { copy(command) } },
            modifier = Modifier.semantics { contentDescription = "Copy $command" },
        ) { Text("Copy") }
    }
}
