package dev.dock.cross.desktop

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import dev.dock.cross.AskAnswer
import dev.dock.cross.AskInfo
import dev.dock.cross.AskState
import dev.dock.cross.Checklist
import dev.dock.cross.DockClient
import dev.dock.cross.FormField
import dev.dock.cross.checklist
import dev.dock.cross.formatSize
import dev.dock.cross.pick
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** Less when the window is narrower. */
private val LIST_WIDTH = 860.dp

/**
 * Closing the dialog, or an ask this client cannot show, answers end-of-input; closing a question that one button answers
 * cancels the run. [run] is the one that asks: the button answers only while that run still waits for this [ask].
 */
@Composable
fun AskDialog(
    ask: AskState,
    client: DockClient,
    scope: CoroutineScope,
    run: String? = null,
) {
    val once = remember { AnswerOnce() }

    fun send(result: JsonObject) {
        if (once.first(ask.ask)) scope.launch { client.answer(ask.ask, result) }
    }
    when (val info = ask.info) {
        is AskInfo.Prompt -> {
            val button = info.button
            if (button != null) {
                key(run, ask.ask) {
                    YesOrNo(
                        text = button.message ?: info.text,
                        yes = button.label,
                        no = "Cancel",
                        onYes = {
                            if (once.first(ask.ask)) {
                                scope.launch {
                                    val result = AskAnswer.prompt("")
                                    if (run != null) client.answerRun(run, ask.ask, result) else client.answer(ask.ask, result)
                                }
                            }
                        },
                        onNo = { scope.launch { client.cancel(run) } },
                        onDismiss = { scope.launch { client.cancel(run) } },
                    )
                }
                return
            }
            if (info.confirm) {
                key(run, ask.ask) {
                    YesOrNo(
                        text =
                            info.text
                                .trimEnd()
                                .removeSuffix("[y/N]")
                                .trimEnd(),
                        yes = "Yes",
                        no = "No",
                        onYes = { send(AskAnswer.prompt("y")) },
                        onNo = { send(AskAnswer.prompt("n")) },
                        onDismiss = { send(AskAnswer.eof()) },
                    )
                }
                return
            }
            var text by remember(ask.ask) { mutableStateOf("") }
            AlertDialog(
                onDismissRequest = { send(AskAnswer.eof()) },
                title = { Text(info.text) },
                text = { OutlinedTextField(text, { text = it }, singleLine = true, modifier = Modifier.fillMaxWidth()) },
                confirmButton = { TextButton(onClick = { send(AskAnswer.prompt(text)) }) { Text("OK") } },
            )
        }

        is AskInfo.Form -> {
            var values by remember(ask.ask) { mutableStateOf(formDefaults(info.fields)) }
            AlertDialog(
                onDismissRequest = { send(AskAnswer.eof()) },
                title = { Text(info.title ?: "Input") },
                text = {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        for (f in info.fields) FieldView(f, values) { name, v -> values = values + (name to v) }
                    }
                },
                confirmButton = {
                    if (!info.hasUnknown) TextButton(onClick = { send(AskAnswer.form(values)) }) { Text("OK") }
                },
                dismissButton = { if (info.hasUnknown) TextButton(onClick = { send(AskAnswer.eof()) }) { Text("Close") } },
            )
        }

        is AskInfo.Pick -> {
            var list by remember(ask.ask) { mutableStateOf(info.checklist()) }
            AlertDialog(
                onDismissRequest = { send(AskAnswer.eof()) },
                // a message's width leaves no room for paths
                modifier = Modifier.width(LIST_WIDTH),
                properties = DialogProperties(usePlatformDefaultWidth = false),
                title = { Text(info.title ?: "Choose") },
                text = {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        PickList(list, { key, on -> list = list.tick(key, on) }, Modifier.heightIn(max = 420.dp))
                        Text(chosenText(list))
                    }
                },
                confirmButton = { TextButton(onClick = { send(AskAnswer.pick(list.chosen.map { it.key })) }) { Text("OK") } },
                dismissButton = { TextButton(onClick = { scope.launch { client.cancel() } }) { Text("Cancel run") } },
            )
        }

        is AskInfo.Raw -> {
            AlertDialog(
                onDismissRequest = { send(AskAnswer.eof()) },
                title = { Text("Unsupported request: ${info.method}") },
                confirmButton = { TextButton(onClick = { send(AskAnswer.eof()) }) { Text("Close") } },
            )
        }
    }
}

/**
 * Whether a button that has just appeared under [shown] still takes no click: the click that brought it, or the second
 * one of a double click on that, must not press it.
 */
@Composable
internal fun settling(shown: Any?): Boolean {
    var settling by remember(shown) { mutableStateOf(true) }
    LaunchedEffect(shown) {
        delay(DOUBLE_CLICK_MS)
        settling = false
    }
    return settling
}

/**
 * A question with a button that goes on and one that does not. The second has the keyboard at first, so that no Enter
 * goes on by accident, and Escape and a close answer as [onDismiss]. A click outside does nothing: it may be the second
 * one of a double click on what brought the question.
 */
@Composable
internal fun YesOrNo(
    text: String,
    yes: String,
    no: String,
    onYes: () -> Unit,
    onNo: () -> Unit,
    onDismiss: () -> Unit,
) {
    val deaf = settling(Unit)
    val focus = remember { FocusRequester() }
    AlertDialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(dismissOnClickOutside = false),
        text = { Text(text, Modifier.verticalScroll(rememberScrollState())) },
        confirmButton = { TextButton(onClick = onYes, modifier = Modifier.deafWhile(deaf)) { Text(yes) } },
        dismissButton = {
            TextButton(onClick = onNo, modifier = Modifier.focusRequester(focus)) { Text(no) }
            LaunchedEffect(Unit) { focus.requestFocus() }
        },
    )
}

/** The count of the ticked rows, and their size when the list has sizes. */
private fun chosenText(list: Checklist): String {
    val items = itemCount(list.chosen.size)
    return if (list.rows.any { it.size != null }) "$items, ${formatSize(list.chosenSize)}" else items
}

@Composable
private fun FieldView(
    f: FormField,
    values: Map<String, JsonElement>,
    set: (String, JsonElement) -> Unit,
) {
    val current = (values[f.name] as? JsonPrimitive)?.content.orEmpty()
    when (f) {
        is FormField.Text -> {
            val hide: VisualTransformation = if (f.secret) PasswordVisualTransformation() else VisualTransformation.None
            OutlinedTextField(
                current,
                { set(f.name, JsonPrimitive(it)) },
                label = { Text(f.label) },
                singleLine = true,
                visualTransformation = hide,
                modifier = Modifier.fillMaxWidth(),
            )
        }

        is FormField.Confirm -> {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(current == "true", { set(f.name, JsonPrimitive(it)) })
                Text(f.label)
            }
        }

        is FormField.Choice -> {
            Column {
                Text(f.label)
                for (c in f.choices) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        RadioButton(current == c, { set(f.name, JsonPrimitive(c)) })
                        Text(c)
                    }
                }
            }
        }

        is FormField.Unknown -> {
            Text("${f.name}: unsupported field type")
        }
    }
}
