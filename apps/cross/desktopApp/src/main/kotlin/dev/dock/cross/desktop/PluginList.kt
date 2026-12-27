package dev.dock.cross.desktop

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.dock.cross.PluginRow
import dev.dock.cross.RowKey
import dev.dock.cross.matching

internal const val SEARCH_TAG = "search"
internal const val ROW_TAG = "row"

/**
 * The search box, the Refresh button and below them the rows that the search keeps: those of the installed plugins,
 * then under their own heading those of the plugins that are not.
 */
@Composable
internal fun PluginList(
    rows: List<PluginRow>,
    missing: List<PluginRow>,
    onRefresh: () -> Unit,
    onOpen: (PluginRow) -> Unit,
    modifier: Modifier = Modifier,
) {
    var query by remember { mutableStateOf("") }
    val shown = remember(rows, query) { keyed("installed", rows.matching(query)) }
    val others = remember(missing, query) { keyed("available", missing.matching(query)) }
    val list = rememberLazyListState()
    val searchFocus = remember { FocusRequester() }

    fun search(text: String) {
        query = text
        list.requestScrollToItem(0)
    }
    // the list holds on to its first row by key, which at the very top would put a new row above the view
    DisposableEffect(shown, others) {
        Snapshot.withoutReadObservation { if (!list.canScrollBackward) list.requestScrollToItem(0) }
        onDispose {}
    }
    Column(modifier) {
        OutlinedTextField(
            query,
            ::search,
            label = { Text("Search") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth().focusRequester(searchFocus).testTag(SEARCH_TAG),
        )
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            TextButton(
                onClick = {
                    search("")
                    // the button disables itself, which would leave the keyboard nowhere
                    searchFocus.requestFocus()
                },
                enabled = query.isNotEmpty(),
            ) { Text("Clear") }
            TextButton(onClick = onRefresh) { Text("Refresh") }
        }
        if (shown.isEmpty() && others.isEmpty() && query.isNotBlank()) Text("Nothing matches \"${query.trim()}\".")
        LazyColumn(Modifier.weight(1f), state = list) {
            section(shown, onOpen)
            if (others.isNotEmpty()) {
                item(key = "not installed") {
                    Text(
                        "Not installed",
                        Modifier.padding(top = 12.dp).semantics { heading() },
                        style = MaterialTheme.typography.titleSmall,
                    )
                }
                section(others, onOpen)
            }
        }
    }
}

private fun LazyListScope.section(
    rows: List<Pair<String, PluginRow>>,
    onOpen: (PluginRow) -> Unit,
) {
    items(rows, key = { it.first }) { (_, row) ->
        PluginListRow(row) { onOpen(row) }
        HorizontalDivider()
    }
}

/**
 * Each row with its key in the lazy list, unique across sections. A manifest may name two commands of a plugin alike, so
 * the key counts them.
 */
private fun keyed(
    section: String,
    rows: List<PluginRow>,
): List<Pair<String, PluginRow>> {
    val seen = mutableMapOf<RowKey, Int>()
    return rows.map { row ->
        val nth = seen.merge(row.key, 1, Int::plus)
        "$section\u0000${row.key.plugin}\u0000${row.key.command}\u0000$nth" to row
    }
}

/** One element to a screen reader and to the keyboard. The desktop reads no state description, so the state is named. */
@Composable
private fun PluginListRow(
    row: PluginRow,
    open: () -> Unit,
) {
    val spoken = listOfNotNull(row.name, row.key.plugin, row.version?.let { "version $it" }, row.state.words).joinToString()
    Column(
        Modifier
            .fillMaxWidth()
            .clickable(role = Role.Button, onClick = open)
            .testTag(ROW_TAG)
            .semantics { contentDescription = spoken }
            .padding(vertical = 4.dp),
    ) {
        Text(row.name)
        if (row.summary.isNotEmpty()) {
            // many summaries hold the whole usage of the command line, which would leave room for a few rows only
            Text(row.summary, maxLines = 2, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(row.key.plugin, Modifier.weight(1f, fill = false), style = MaterialTheme.typography.bodySmall)
            row.version?.let {
                val version = row.update?.let { newer -> "$it, update to $newer" } ?: it
                Text(version, style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}
