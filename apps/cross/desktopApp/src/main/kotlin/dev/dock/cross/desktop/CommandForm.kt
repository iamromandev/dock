package dev.dock.cross.desktop

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import dev.dock.cross.ClientState
import dev.dock.cross.DockClient
import dev.dock.cross.Field
import dev.dock.cross.FieldKind
import dev.dock.cross.InputForm
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** What was typed, chosen and opened in a form. It lives above the form, so that a question can take its place meanwhile. */
internal class FormMemory(
    val scroll: ScrollState,
    val form: MutableState<FormState>,
    val error: MutableState<String?>,
    val open: MutableState<Set<String>>,
)

@Composable
internal fun rememberForm(
    sel: Selected,
    pick: Boolean,
): FormMemory {
    val shape = sel.shape
    val scroll = remember(sel.plugin, sel.command.name) { ScrollState(0) } // another command starts at its top
    val form = remember(shape, pick) { mutableStateOf(FormState.initial(sel.command, pick)) }
    val error = remember(shape) { mutableStateOf<String?>(null) }
    val open = remember(shape) { mutableStateOf(emptySet<String>()) }
    return remember(scroll, form, error, open) { FormMemory(scroll, form, error, open) }
}

/** What the fields depend on: a new summary, version or keyword must not empty them. */
private val Selected.shape get() = listOf(plugin, command.name, command.inputs, command.ui)

/**
 * The form of the chosen command, drawn by the rules of its `ui` section where it has one. Its fields scroll
 * within [modifier], below what is [above] them; what is wrong and the button stay in sight below them. While the plugin
 * is [changing] the server runs nothing of it, so the button is off.
 */
@Composable
internal fun CommandForm(
    sel: Selected,
    memory: FormMemory,
    client: DockClient,
    state: ClientState,
    scope: CoroutineScope,
    ownRun: String?,
    modifier: Modifier,
    chooseFiles: ChooseFiles,
    changing: Boolean = false,
    above: @Composable () -> Unit = {},
    onRun: (String?) -> Unit,
) {
    val shape = sel.shape
    var form by memory.form
    var localError by memory.error
    var open by memory.open
    val active = state.run?.let { it.done == null } ?: false
    val ui = sel.command.ui

    val fields = form.fields
    val refused = splitErrors(state.errors, ownRun).first

    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Column(
            Modifier.weight(1f, fill = false).verticalScroll(memory.scroll),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            above()
            Text(ui?.title ?: "${sel.plugin} ${sel.command.name}", style = MaterialTheme.typography.titleMedium)
            if (fields == null) {
                OutlinedTextField(
                    form.raw,
                    { form = form.withRaw(it) },
                    label = { Text("Inputs (JSON object, optional)") },
                    minLines = 3,
                    modifier = Modifier.fillMaxWidth(),
                )
            } else {
                val draw: @Composable (Field) -> Unit = { f ->
                    key(shape, f.name) {
                        if (f.kind == FieldKind.File) {
                            FileField(
                                f,
                                form.files[f.name].orEmpty(),
                                choose = {
                                    // the form is read after the dialog closed, not before it opened
                                    val chosen = chooseFiles(f.label, f.many, f.accept)
                                    form = form.addFiles(f.name, chosen)
                                },
                                remove = { form = form.removeFile(f.name, it) },
                            )
                        } else {
                            FormField(f, form.values[f.name].orEmpty()) { form = form.with(f.name, it) }
                        }
                    }
                }
                for (group in InputForm.groups(fields)) {
                    val name = group.name
                    if (name == null) {
                        group.fields.forEach { draw(it) }
                    } else {
                        GroupHeader(name, name in open) { open = if (name in open) open - name else open + name }
                        if (name in open) group.fields.forEach { draw(it) }
                    }
                }
            }
        }
        if (localError != null || refused.isNotEmpty()) {
            // bounded, so that long errors do not push the button out
            Column(Modifier.heightIn(max = 96.dp).verticalScroll(rememberScrollState())) {
                localError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                ErrorList(refused, client)
            }
        }
        Button(
            enabled = !active && !changing,
            onClick = {
                // what is wrong must not stay hidden in a closed group
                val wrong = form.problems(sel.command).map { it.field }.toSet()
                open = open + fields.orEmpty().filter { it.name in wrong }.mapNotNull { it.group }
                form.build(sel.command).fold(
                    {
                        localError = null
                        val picked = form.picked()
                        scope.launch { onRun(client.run(sel.plugin, sel.command.name, it, picked)) }
                    },
                    { localError = it.message },
                )
            },
        ) { Text(ui?.submit ?: "Run") }
    }
}
