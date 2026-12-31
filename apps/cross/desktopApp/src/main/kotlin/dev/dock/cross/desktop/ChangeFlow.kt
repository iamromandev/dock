package dev.dock.cross.desktop

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import dev.dock.cross.Answer
import dev.dock.cross.ChangeEnd
import dev.dock.cross.ChangeKind
import dev.dock.cross.ClientState
import dev.dock.cross.DockClient
import dev.dock.cross.Next
import dev.dock.cross.ProgramInfo
import dev.dock.cross.Question
import dev.dock.cross.Wanted
import dev.dock.cross.answered
import dev.dock.cross.firstQuestion
import dev.dock.cross.now
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/**
 * A question on the screen. A yes to it sends [wanted], which is what it shows, whatever lists arrive meanwhile.
 * [atStart]: its buttons are at the start of the row, else at its end. They are never where the button was that brought
 * the question, so that a double click on that one cannot answer it.
 */
internal class Asked(
    val wanted: Wanted,
    val question: Question,
    val atStart: Boolean,
    /** Asked again, because the plugin was not what the last question showed. */
    val again: Boolean = false,
)

/**
 * The one change of the installed plugins that the user is asked about or that is under way. Every member is used on the
 * thread of the UI, [scope] included, so that a second click finds what the first one did. [opened] is the plugin that is
 * on the screen; [forget] gets the one that was removed, to drop what the user entered for it.
 */
internal class ChangeFlow(
    private val client: DockClient,
    private val scope: CoroutineScope,
    private val forget: (String) -> Unit = {},
    private val opened: () -> String?,
) {
    var asked by mutableStateOf<Asked?>(null)
        private set
    var underWay by mutableStateOf<Wanted?>(null)
        private set

    /** What became of the last question or change, when nothing else on the screen says it. */
    var said by mutableStateOf<String?>(null)
        private set

    /** Something was clicked here since the user last chose a plugin, so a run must not move up under the pointer. */
    var held by mutableStateOf(false)
        private set

    /** Shortly after such a click: a second one ends a double click, and is not for what has come up in its place. */
    var justClicked by mutableStateOf(false)
        private set
    private var settling: Job? = null

    /** What a question that was canceled was about: its button takes the keyboard back. */
    private var canceled: Wanted? = null

    /** What is being removed, or was, until a list no longer has it. */
    private var removing: String? = null

    fun start(wanted: Wanted) {
        if (asked != null || underWay != null) return
        clicked()
        dismiss()
        // the buttons that start a change are at the start of their row
        ask(wanted, firstQuestion(wanted), atStart = false)
    }

    fun answer(
        to: Asked,
        answer: Answer,
    ) {
        if (asked !== to) return
        clicked()
        asked = null
        when (val next = to.wanted.answered(to.question, answer)) {
            is Next.Ask -> ask(to.wanted, next.question, !to.atStart)
            is Next.Send -> send(to.wanted, next.program, to.atStart)
            Next.Stop -> canceled = to.wanted
        }
    }

    private fun clicked() {
        held = true
        justClicked = true
        settling?.cancel()
        settling =
            scope.launch {
                delay(DOUBLE_CLICK_MS)
                justClicked = false
            }
    }

    /** The user went on to something else. */
    fun drop() {
        held = false
        asked = null
        canceled = null
    }

    fun dismiss() {
        said = null
        client.clearChange()
    }

    /** Whether the button for [wanted] has to take the keyboard, once. */
    fun takesFocus(wanted: Wanted): Boolean {
        val back = canceled?.let { it.kind == wanted.kind && it.plugin == wanted.plugin } == true
        if (back) canceled = null
        return back
    }

    /** The plugin that was removed here, told once, by the first list without it. */
    fun removed(state: ClientState): String? = removing?.takeIf { it !in state.installed }?.also { removing = null }

    /** Closes a question that is no longer true: with other contents the click under way could be a yes to them. */
    fun listed(state: ClientState) {
        val old = asked?.wanted ?: return
        val now = old.now(state)
        val gone = now?.needsMissing.orEmpty() - old.needsMissing.toSet()
        val same = now?.copy(needsMissing = old.needsMissing) == old
        if (same && gone.isEmpty()) return
        asked = null
        said =
            if (now == null) {
                noLonger(old, state)
            } else if (same) {
                val are = if (gone.size == 1) "is" else "are"
                "${old.plugin} also needs ${gone.joinToString()}, which $are not installed now, so nothing was sent."
            } else {
                "${old.plugin} has changed while you were asked, so nothing was sent." +
                    if (old.kind == ChangeKind.Remove) "" else " See what it asks for now."
            }
    }

    private fun ask(
        wanted: Wanted,
        question: Question?,
        atStart: Boolean,
    ) {
        if (question == null) send(wanted, null, atStart = true) else asked = Asked(wanted, question, atStart)
    }

    private fun send(
        wanted: Wanted,
        program: ProgramInfo?,
        atStart: Boolean, // where the button for it was
    ) {
        underWay = wanted
        val removes = wanted.kind == ChangeKind.Remove
        if (removes) removing = wanted.plugin
        scope.launch {
            var done = false
            try {
                val id = request(wanted, program) ?: return@launch
                val change = client.state.map { it.change }.first { it?.id != id || it.end != null }
                when (val end = change?.takeIf { it.id == id }?.end) {
                    is ChangeEnd.Done -> {
                        done = true
                        if (removes) forget(wanted.plugin)
                        if (relist() == null) said = "${wanted.kind.doing(wanted.plugin)} worked, but the list $UNREAD."
                    }

                    is ChangeEnd.Refused -> {
                        if (end.code == STALE) askAgain(wanted, !atStart) else refused(wanted, end)
                    }

                    // the client keeps a lost one, which is said also after connecting again
                    ChangeEnd.Lost, null -> {}
                }
            } finally {
                underWay = null
                if (removes && !done) removing = null
            }
        }
    }

    private fun refused(
        wanted: Wanted,
        end: ChangeEnd.Refused,
    ) {
        said = "${wanted.kind.doing(wanted.plugin)} failed: ${end.message}"
    }

    /**
     * Waits for the list as it is now, so that no button offers the change that was just made. Null when there is none; the
     * caller says so, in the place of the error.
     */
    private suspend fun relist(): ClientState? {
        val id = client.list(catalog = true)
        val state = client.state.first { id !in it.listing }
        if (id in state.listed) return state
        client.clearError(id)
        return null
    }

    private suspend fun askAgain(
        old: Wanted,
        atStart: Boolean,
    ) {
        val not = if (old.kind == ChangeKind.Install) "it was not installed" else "nothing was done"
        val state = relist()
        val now = state?.let { old.now(it) }
        if (state == null) {
            said = "${old.plugin} has changed, so $not. The list $UNREAD to see what it asks for now."
        } else if (now == null) {
            said = noLonger(old, state)
        } else if (opened() == old.plugin) {
            asked = Asked(now, firstQuestion(now, again = true) ?: Question.Grants, atStart, again = true)
        } else {
            said = "${old.plugin} has changed, so $not. Open it to see what it asks for now."
        }
    }

    private suspend fun request(
        wanted: Wanted,
        program: ProgramInfo?,
    ): String? =
        when (wanted.kind) {
            ChangeKind.Approve -> program?.let { client.approve(wanted.plugin, it) }
            ChangeKind.Remove -> client.remove(wanted.plugin)
            else -> client.install(wanted.plugin, wanted.version, wanted.grants, program, wanted.kind)
        }
}

private const val STALE = "stale"
private const val UNREAD = "could not be read. Press Refresh"
internal const val DOUBLE_CLICK_MS = 500L

/** Why the list has nothing to ask about any more. */
private fun noLonger(
    old: Wanted,
    state: ClientState,
): String {
    val installed = old.plugin in state.installed
    return when {
        old.kind == ChangeKind.Install -> "${old.plugin} is ${if (installed) "installed already" else "no longer offered"}."
        !installed -> "${old.plugin} is no longer installed."
        old.kind == ChangeKind.Remove -> "${old.plugin} no longer loads. Remove it in a terminal: ${removeCommand(old.plugin)}"
        old.kind == ChangeKind.Update -> "The update of ${old.plugin} to ${old.version} is no longer offered."
        else -> "There is nothing to allow for ${old.plugin} any more." // allowed elsewhere, or it no longer loads
    }
}

/** What is under way, for a sentence about it. */
internal fun ChangeKind.doing(plugin: String): String =
    when (this) {
        ChangeKind.Install -> "Installing $plugin"
        ChangeKind.Update -> "Updating $plugin"
        ChangeKind.Approve -> "Allowing the program of $plugin"
        ChangeKind.Remove -> "Removing $plugin"
    }
