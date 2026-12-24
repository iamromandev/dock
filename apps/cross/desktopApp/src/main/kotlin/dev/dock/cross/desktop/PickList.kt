package dev.dock.cross.desktop

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.TooltipArea
import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import dev.dock.cross.Checklist
import dev.dock.cross.PickRow
import dev.dock.cross.formatSize

/** Three lines of a row's full text. */
private val DETAIL_HEIGHT = 48.dp

internal fun itemCount(count: Int) = "$count item${if (count == 1) "" else "s"}"

/** What a row says, each cell with the name of its column, since the row itself has only one line for it. */
private fun fullText(
    columns: List<String>,
    row: PickRow,
): List<String> =
    columns.zip(row.cells) { column, cell -> visible(if (column.isEmpty()) cell else "$column: $cell") } +
        listOfNotNull(row.blocked?.let { visible(it) })

/**
 * The shown rows of [list] as checkboxes; a blocked row is off and says why. The full text of a row is in a tooltip for the
 * mouse, under the list for the row with the focus, and in its description for a screen reader.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun PickList(
    list: Checklist,
    onTick: (String, Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val grouped = list.rows.any { it.group != null }
    val sized = list.rows.any { it.size != null }
    var focused by remember { mutableStateOf<String?>(null) }
    Column(modifier.fillMaxWidth()) {
        LazyColumn(Modifier.weight(1f, fill = false).fillMaxWidth()) {
            items(list.shown, key = { it.key }) { row ->
                TooltipArea(tooltip = { Tip(fullText(list.columns, row)) }) {
                    PickRowView(
                        row,
                        row.blocked == null && row.key in list.ticked,
                        grouped,
                        sized,
                        Modifier.onFocusChanged { if (it.isFocused) focused = row.key },
                    ) { onTick(row.key, it) }
                }
            }
        }
        // always the same height, so that nothing below moves away under the pointer
        val style = MaterialTheme.typography.bodySmall
        Column(Modifier.height(DETAIL_HEIGHT).fillMaxWidth().verticalScroll(rememberScrollState())) {
            list.shown.firstOrNull { it.key == focused }?.let { row -> for (line in fullText(list.columns, row)) Text(line, style = style) }
        }
    }
}

@Composable
private fun Tip(lines: List<String>) {
    Surface(color = MaterialTheme.colorScheme.inverseSurface, shape = MaterialTheme.shapes.extraSmall) {
        Column(Modifier.widthIn(max = 640.dp).padding(8.dp)) {
            for (line in lines) Text(line, style = MaterialTheme.typography.bodySmall)
        }
    }
}

/**
 * One row is one checkbox for the keyboard and a screen reader. Each text takes one line, and group, size and reason are
 * texts of their own, so that a right-to-left name cannot move them.
 */
@Composable
private fun PickRowView(
    row: PickRow,
    ticked: Boolean,
    grouped: Boolean,
    sized: Boolean,
    modifier: Modifier,
    onTick: (Boolean) -> Unit,
) {
    val size = row.size?.let { formatSize(it) }
    val description = (listOfNotNull(row.cells.firstOrNull(), size, row.blocked) + row.cells.drop(1)).joinToString(", ")
    val style = MaterialTheme.typography.bodySmall
    Row(
        modifier
            .fillMaxWidth()
            // a blocked row takes the focus too, so that its full text can be read with the keyboard
            .focusable(enabled = row.blocked != null)
            .toggleable(value = ticked, enabled = row.blocked == null, role = Role.Checkbox, onValueChange = onTick)
            .semantics { contentDescription = description }
            .padding(vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // the row takes the click and the focus, not the box
        Checkbox(ticked, onCheckedChange = null, enabled = row.blocked == null)
        if (grouped) MiddleLine(row.group.orEmpty(), style, Modifier.width(64.dp))
        row.cells.firstOrNull()?.let { MiddleLine(it, style, Modifier.weight(1f)) }
        if (sized) Text(size.orEmpty(), Modifier.width(72.dp), style = style, textAlign = TextAlign.End, maxLines = 1)
        // the last text is most often a path
        for (cell in row.cells.drop(1)) MiddleLine(cell, style, Modifier.weight(2f))
        row.blocked?.let { MiddleLine(it, style, Modifier.weight(1f)) }
    }
}
