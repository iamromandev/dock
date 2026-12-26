package dev.dock.cross.desktop

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.isMetaPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.collapse
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.expand
import androidx.compose.ui.semantics.hideFromAccessibility
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.setProgress
import androidx.compose.ui.unit.dp
import dev.dock.cross.Field
import dev.dock.cross.FieldKind
import java.io.File
import java.math.BigInteger
import java.math.RoundingMode

/** More choices than this are a drop-down menu. */
private const val RADIOS = 6
private const val DEFAULT_CHOICE = "Default"

/** One field with its help below it; [value] and [set] are its text. */
@Composable
internal fun FormField(
    f: Field,
    value: String,
    set: (String) -> Unit,
) {
    val label = if (f.required) "${f.label} *" else f.label
    Column {
        when (f.kind) {
            FieldKind.Checkbox -> {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(value == "true", { set(it.toString()) })
                    Text(label)
                }
            }

            FieldKind.Lines -> {
                Multiline("$label (one per line)", value, set, minLines = 2)
            }

            FieldKind.Text, FieldKind.Number -> {
                OutlinedTextField(value, set, label = { Text(label) }, singleLine = true, modifier = Modifier.fillMaxWidth())
            }

            FieldKind.Multiline -> {
                Multiline(label, value, set, minLines = 3, maxLines = 8)
            }

            FieldKind.Slider -> {
                LongSlider(label, f, value, set)
            }

            FieldKind.Choice -> {
                Choice(label, f, value, set)
            }

            // drawn by FileField
            FieldKind.File -> {}
        }
        Notes(f)
    }
}

/** What is said under a field: the manifest's help and the app's own note. */
@Composable
private fun Notes(f: Field) {
    f.help?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
    f.note?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
}

/** A field whose files are chosen in the system's dialog: a button for it, and a row for each of the chosen [paths]. */
@Composable
internal fun FileField(
    f: Field,
    paths: List<String>,
    choose: () -> Unit,
    remove: (String) -> Unit,
) {
    val button = remember { FocusRequester() }
    val removers = remember { mutableMapOf<String, FocusRequester>() }
    val names = paths.map { File(it).name }
    Column {
        Text(if (f.required) "${f.label} *" else f.label)
        OutlinedButton(
            onClick = choose,
            modifier = Modifier.focusRequester(button).semantics { contentDescription = "${f.label}: choose file" },
        ) { Text(if (f.many) "Choose files…" else "Choose file…") }
        for ((at, path) in paths.withIndex()) {
            val file = File(path)
            val name = file.name
            val folder = file.parent.orEmpty()
            // two files of one name are told apart by their folder
            val told = if (names.count { it == name } > 1) "$name, in $folder" else name
            key(path) {
                val remover = remember { FocusRequester().also { removers[path] = it } }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        MiddleLine(name, MaterialTheme.typography.bodyMedium)
                        MiddleLine(folder, MaterialTheme.typography.bodySmall)
                    }
                    TextButton(
                        onClick = {
                            // the button leaves with its row, and would take the keyboard with it: the next row's
                            // takes it over, or the one before, and the choose button when no row is left
                            val neighbour = paths.getOrNull(at + 1) ?: paths.getOrNull(at - 1)
                            (neighbour?.let(removers::getValue) ?: button).requestFocus()
                            remove(path)
                        },
                        modifier = Modifier.focusRequester(remover).semantics { contentDescription = "Remove ${visible(told)}" },
                    ) { Text("Remove") }
                }
            }
        }
        Notes(f)
    }
}

/** A box of several lines. Tab moves on as everywhere else: a tab typed into the box would keep the keyboard in it. */
@Composable
private fun Multiline(
    label: String,
    value: String,
    set: (String) -> Unit,
    minLines: Int,
    maxLines: Int = Int.MAX_VALUE,
) {
    val focus = LocalFocusManager.current
    OutlinedTextField(
        value,
        set,
        label = { Text(label) },
        minLines = minLines,
        maxLines = maxLines,
        modifier =
            Modifier.fillMaxWidth().onPreviewKeyEvent {
                val tab = it.key == Key.Tab && !it.isCtrlPressed && !it.isAltPressed && !it.isMetaPressed
                if (tab && it.type == KeyEventType.KeyDown) {
                    focus.moveFocus(if (it.isShiftPressed) FocusDirection.Previous else FocusDirection.Next)
                }
                tab
            },
    )
}

/**
 * A slider over the whole numbers `min + k * step`, and `max` at its end. The value is a [Long] throughout: the Material
 * slider only shows how far along it is, as a float cannot hold a large integer. The desktop hands a screen reader the
 * description and the range, but no state description, so the exact value is part of the description.
 */
@Composable
private fun LongSlider(
    label: String,
    f: Field,
    value: String,
    set: (String) -> Unit,
) {
    // a slider field has both, and a value: see InputForm.fields
    val min = BigInteger.valueOf(f.min ?: return)
    val max = BigInteger.valueOf(f.max ?: return)
    val step = BigInteger.valueOf(f.step)
    val now = BigInteger.valueOf(value.toLongOrNull() ?: return)
    val span = (max - min).toBigDecimal()

    fun move(to: BigInteger) = set(to.coerceIn(min, max).toString())

    fun byKey(event: KeyEvent): Boolean {
        // a tenth of the way in whole steps, and never none: a slider with few steps would stay where it is.
        // Page Down goes up, as it does on the Material slider
        val page = ((max - min) / BigInteger.TEN / step).max(BigInteger.ONE)
        val by =
            when (event.key) {
                Key.DirectionRight, Key.DirectionUp -> BigInteger.ONE
                Key.DirectionLeft, Key.DirectionDown -> -BigInteger.ONE
                Key.PageDown -> page
                Key.PageUp -> -page
                else -> return false
            }
        if (event.type == KeyEventType.KeyDown) {
            // counted from the step at or before the value on the way up, at or after it on the way down
            val past = now - min
            val steps = (if (by.signum() > 0) past / step else (past + step - BigInteger.ONE) / step) + by
            move(min + steps * step)
        }
        return true
    }

    /** To the step nearest to [part] of the way, or to [max] where that is nearer. */
    fun slideTo(part: Float) {
        val past = span.multiply(part.toBigDecimal())
        val below = past.toBigInteger() / step * step
        val above = (below + step).min(max - min)
        move(min + if (past - below.toBigDecimal() < above.toBigDecimal() - past) below else above)
    }

    val low = min.toFloat()
    val high = max.toFloat()
    Column {
        // the slider says both
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(label, Modifier.weight(1f, fill = false).semantics { hideFromAccessibility() })
            Text(value, Modifier.semantics { hideFromAccessibility() })
        }
        Slider(
            value = (now - min).toBigDecimal().divide(span, 6, RoundingMode.HALF_UP).toFloat(),
            onValueChange = ::slideTo,
            modifier =
                Modifier.fillMaxWidth().onPreviewKeyEvent(::byKey).semantics {
                    contentDescription = "$label: $value"
                    // in place of the slider's own, which are parts of 1
                    progressBarRangeInfo = ProgressBarRangeInfo(now.toFloat(), low..high)
                    setProgress { to ->
                        // two neighbours far from 0 are the same float
                        if (high > low) slideTo(((to - low) / (high - low)).coerceIn(0f, 1f))
                        high > low
                    }
                },
        )
    }
}

/** One of the field's choices; an optional field without a default also offers none of them. */
@Composable
private fun Choice(
    label: String,
    f: Field,
    value: String,
    set: (String) -> Unit,
) {
    // the value to send and what is shown for it
    val none = if (!f.required && f.initial.isEmpty()) listOf("" to unset(f.choices)) else emptyList()
    val entries = none + f.choices.map { it to it }
    if (f.choices.size <= RADIOS) {
        Column(Modifier.selectableGroup().semantics { contentDescription = label }) {
            Text(label)
            for ((choice, shown) in entries) {
                Row(
                    Modifier.selectable(value == choice, role = Role.RadioButton) { set(choice) }.padding(end = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RadioButton(value == choice, onClick = null, modifier = Modifier.padding(8.dp))
                    Text(shown)
                }
            }
        }
    } else {
        var open by remember { mutableStateOf(false) }
        val current = entries.firstOrNull { it.first == value }?.second ?: "Choose"
        Column {
            Text(label, modifier = Modifier.clearAndSetSemantics {})
            Box {
                OutlinedButton(
                    onClick = { open = true },
                    modifier = Modifier.semantics { contentDescription = "$label: $current" },
                ) { Text(current) }
                DropdownMenu(open, onDismissRequest = { open = false }) {
                    for ((choice, shown) in entries) {
                        DropdownMenuItem(
                            text = { Text(shown) },
                            onClick = {
                                set(choice)
                                open = false
                            },
                            modifier = Modifier.semantics { selected = value == choice },
                        )
                    }
                }
            }
        }
    }
}

/** The entry that leaves an input unset, by a name that none of [choices] has. */
private fun unset(choices: List<String>): String =
    generateSequence(DEFAULT_CHOICE) { "$it (not set)" }.first { name -> choices.none { it.trim().equals(name, ignoreCase = true) } }

/** The heading of a group of fields, which opens and closes it. */
@Composable
internal fun GroupHeader(
    name: String,
    open: Boolean,
    toggle: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .clickable(role = Role.Button, onClick = toggle)
            .semantics {
                contentDescription = "$name, ${if (open) "expanded" else "collapsed"}"
                if (open) {
                    collapse {
                        toggle()
                        true
                    }
                } else {
                    expand {
                        toggle()
                        true
                    }
                }
            }.padding(vertical = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(if (open) "▾" else "▸", modifier = Modifier.clearAndSetSemantics {})
        Text(name, style = MaterialTheme.typography.titleSmall)
    }
}
