package dev.dock.cross.desktop

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.VerticalScrollbar
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.rememberScrollbarAdapter
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import dev.dock.cross.Answer
import dev.dock.cross.ChangeKind
import dev.dock.cross.ChangeState
import dev.dock.cross.ProgramInfo
import dev.dock.cross.Question
import dev.dock.cross.Wanted
import dev.dock.cross.grantText

private const val LINE = 40f
private const val SCROLL_DOWN = "Scroll down to read it all"

/** A button that starts a change, or its first question. Off while another change is under way. */
@Composable
internal fun ChangeButton(
    text: String,
    spoken: String,
    wanted: Wanted,
    changes: ChangeFlow,
    modifier: Modifier = Modifier,
) {
    val focus = remember { FocusRequester() }
    Button(
        onClick = { changes.start(wanted) },
        enabled = changes.underWay == null,
        modifier = modifier.focusRequester(focus).semantics { contentDescription = spoken },
    ) { Text(text) }
    LaunchedEffect(Unit) { if (changes.takesFocus(wanted)) focus.requestFocus() }
}

/** Takes no click while [deaf]. */
internal fun Modifier.deafWhile(deaf: Boolean): Modifier =
    if (!deaf) {
        this
    } else {
        pointerInput(Unit) {
            awaitPointerEventScope {
                while (true) awaitPointerEvent(PointerEventPass.Initial).changes.forEach { it.consume() }
            }
        }
    }

/** What is under way or became of it, above whatever is open. */
@Composable
internal fun ChangeStatus(
    changes: ChangeFlow,
    last: ChangeState?,
) {
    changes.underWay?.let { Text("${it.kind.doing(it.plugin)}…") }
    lostText(last, connected = true)?.let { Said(it, changes::dismiss) }
    changes.said?.let { Said(it, changes::dismiss) }
}

@Composable
private fun Said(
    text: String,
    dismiss: () -> Unit,
) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        // a reason may be long
        Column(Modifier.weight(1f).heightIn(max = 96.dp).verticalScroll(rememberScrollState())) {
            Text(text, color = MaterialTheme.colorScheme.error)
        }
        TextButton(onClick = dismiss, modifier = Modifier.semantics { contentDescription = "Dismiss: $text" }) { Text("Dismiss") }
    }
}

/**
 * What the plugin gets, or what its removal means, asked before anything is sent. Its text scrolls and its answers stay
 * in sight below it. Cancel has the focus at first, and Escape cancels.
 */
@Composable
internal fun ChangeQuestion(
    asked: Asked,
    onAnswer: (Answer) -> Unit,
    modifier: Modifier = Modifier,
) {
    val cancel = remember { FocusRequester() }
    val scroll = rememberScrollState()
    Column(
        modifier.fillMaxWidth().onPreviewKeyEvent { event ->
            val down = event.type == KeyEventType.KeyDown
            val by = scroll.step(event.key)
            if (down && by != null) scroll.dispatchRawDelta(by)
            if (down && event.key == Key.Escape) onAnswer(Answer.Cancel)
            by != null || event.key == Key.Escape
        },
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Box(Modifier.weight(1f, fill = false)) {
            Column(
                Modifier.fillMaxWidth().verticalScroll(scroll).padding(end = 12.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                if (asked.again) {
                    Text("The plugin has changed. This is what it asks for now.", color = MaterialTheme.colorScheme.error)
                }
                when (asked.question) {
                    Question.Grants -> GrantsText(asked.wanted)
                    Question.Program -> asked.wanted.program?.let { ProgramQuestion(asked.wanted, it) }
                    Question.Remove -> RemoveText(asked.wanted)
                }
            }
            // text that goes on below would else pass for all of it
            Box(Modifier.matchParentSize()) {
                VerticalScrollbar(rememberScrollbarAdapter(scroll), Modifier.align(Alignment.CenterEnd).fillMaxHeight())
            }
        }
        // always takes its room, so that the answers do not move when it goes
        Text(
            SCROLL_DOWN,
            if (scroll.canScrollForward) Modifier else Modifier.alpha(0f).clearAndSetSemantics {},
            style = MaterialTheme.typography.bodySmall,
        )
        Answers(asked, onAnswer, cancel)
    }
    LaunchedEffect(Unit) { cancel.requestFocus() }
}

/** How far a key moves the text; the buttons are the only things in the question that take the keyboard. */
private fun ScrollState.step(key: Key): Float? =
    when (key) {
        Key.DirectionDown -> LINE
        Key.DirectionUp -> -LINE
        Key.PageDown -> viewportSize - LINE
        Key.PageUp -> LINE - viewportSize
        else -> null
    }

@Composable
private fun Title(text: String) = Text(text, Modifier.semantics { heading() }, style = MaterialTheme.typography.titleMedium)

/** What the server sent, set in, so that it cannot pass for a sentence of the app. */
@Composable
private fun Listed(text: String) = Text(text, Modifier.padding(start = 12.dp))

@Composable
private fun GrantsText(wanted: Wanted) {
    val update = wanted.kind == ChangeKind.Update
    Title(if (update) "Update ${wanted.plugin} to ${wanted.version}?" else "Install ${wanted.plugin} ${wanted.version}?")
    if (wanted.grants.isEmpty()) {
        Text(if (update) "It asks for nothing new." else "It asks for nothing.")
    } else {
        Text(if (update) "It adds:" else "It asks for:")
        wanted.grants.forEach { Listed(grantText(it)) }
    }
    if (wanted.program != null) Text("It also wants to start a program on this Mac. That is the next question.")
    MissingNeeds(wanted)
}

@Composable
private fun ProgramQuestion(
    wanted: Wanted,
    program: ProgramInfo,
) {
    Title("Allow ${wanted.plugin} ${wanted.version} to start a program on this Mac?")
    Text("It runs outside the container, as you, and can do what you can do. It is started with this port and command:")
    // before the command, which may be long
    Listed("Port ${program.port}")
    Text(program.command, Modifier.padding(start = 12.dp), fontFamily = FontFamily.Monospace)
    // the first question has named them already
    if (wanted.grants.isEmpty() && wanted.kind == ChangeKind.Update) MissingNeeds(wanted)
}

@Composable
private fun RemoveText(wanted: Wanted) {
    Title("Remove ${wanted.plugin} ${wanted.version}?")
    Text("Queued and scheduled flows that use it will fail.")
    Text("The files it made and its downloaded models stay.")
    Text(
        if (wanted.inCatalog) {
            "It can be installed again from the catalog."
        } else {
            "The catalog does not have it, so it cannot be installed again from there."
        },
    )
}

@Composable
private fun MissingNeeds(wanted: Wanted) {
    if (wanted.needsMissing.isEmpty()) return
    Text("It needs these plugins, which are not installed. They are not installed with it:")
    wanted.needsMissing.forEach { Listed(it) }
}

@Composable
private fun Answers(
    asked: Asked,
    onAnswer: (Answer) -> Unit,
    cancel: FocusRequester,
) {
    val (kind, plugin, version) = asked.wanted
    val spacing = Arrangement.spacedBy(8.dp, if (asked.atStart) Alignment.Start else Alignment.End)
    val stop: @Composable () -> Unit = {
        val spoken = "Cancel ${kind.doing(plugin).replaceFirstChar { it.lowercase() }}"
        OutlinedButton(
            onClick = { onAnswer(Answer.Cancel) },
            modifier = Modifier.focusRequester(cancel).semantics { contentDescription = spoken },
        ) { Text("Cancel") }
    }

    @Composable
    fun Yes(
        text: String,
        spoken: String,
    ) = Button(onClick = { onAnswer(Answer.Yes) }, modifier = Modifier.semantics { contentDescription = spoken }) { Text(text) }

    val verb = if (kind == ChangeKind.Update) "update" else "install"
    val title = verb.replaceFirstChar { it.uppercase() }
    FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = spacing) {
        if (asked.question == Question.Grants) {
            stop()
            Yes(title, if (kind == ChangeKind.Update) "Update $plugin to $version" else "Install $plugin $version")
        } else if (asked.question == Question.Remove) {
            stop()
            Yes("Remove", "Remove $plugin $version")
        } else if (kind == ChangeKind.Approve) {
            stop()
            Yes("Allow", "Allow the program of $plugin $version")
        } else {
            Yes("Allow and $verb", "Allow the program and $verb $plugin")
            OutlinedButton(
                onClick = { onAnswer(Answer.Without) },
                modifier = Modifier.semantics { contentDescription = "$title $plugin without its program" },
            ) { Text("$title without it") }
        }
    }
    // three in a row would reach under the button that brought the question
    if (asked.question == Question.Program && kind != ChangeKind.Approve) {
        FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = spacing) { stop() }
    }
}
