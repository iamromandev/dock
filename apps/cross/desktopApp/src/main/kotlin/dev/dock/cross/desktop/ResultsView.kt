package dev.dock.cross.desktop

import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.asSkiaBitmap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.painter.Painter
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import dev.dock.cross.ResultFile
import dev.dock.cross.formatSize
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** One picture at a time: at 64 megapixels each takes 256 MB while it is decoded. */
private val pictures = Dispatchers.IO.limitedParallelism(1)

/**
 * How the results are read and opened; tests pass fakes. [keep] is how many bytes the pictures of a run may take before
 * those out of view are given up.
 */
class ResultTools(
    read: (ResultFile) -> Preview = ::loadPreview,
    val actions: FileActions = DesktopFileActions(),
    val keep: Long = 96L * 1024 * 1024,
    val load: PreviewLoader = { file ->
        withContext(if (fileKind(file.name) == FileKind.Image) pictures else Dispatchers.IO) { read(file) }
    },
)

/** What is shown of one result. It outlives the result's item in the list, which is dropped when it leaves the view. */
internal class ResultState(
    val file: ResultFile,
) {
    /** Null until it is loaded, and again when its picture is given up. */
    var preview by mutableStateOf<Preview?>(null)

    /** The size of the picture, which holds its place while it is loaded again. */
    var size by mutableStateOf<Size?>(null)
    var message by mutableStateOf<String?>(null)
    var inView = false
}

/** The results of one run. For the UI thread only. */
internal class ResultStates(
    private val tools: ResultTools,
    private val scope: CoroutineScope,
) {
    // in the order they were last asked for
    private val states = LinkedHashMap<ResultFile, ResultState>(16, 0.75f, true)
    private var dropped = false

    fun of(file: ResultFile): ResultState = states.getOrPut(file) { ResultState(file) }

    suspend fun load(state: ResultState) {
        if (state.preview != null) return
        val preview = tools.load(state.file)
        state.preview = preview
        if (preview is Preview.Picture) state.size = Size(preview.bitmap.width.toFloat(), preview.bitmap.height.toFloat())
        giveUp()
    }

    fun act(
        state: ResultState,
        action: suspend (String) -> String?,
    ) {
        state.message = null
        scope.launch { state.message = action(state.file.path) }
    }

    /** The item of [state] is gone from the list. */
    fun leave(state: ResultState) {
        state.inView = false
        // later, as an item leaves in the middle of a layout; but nothing runs later once the results are dropped
        if (dropped) giveUp() else scope.launch { giveUp() }
    }

    /** Another run is shown, or none: no picture is needed any more. */
    fun drop() {
        dropped = true
        giveUp()
    }

    /** Frees pictures out of view, those not asked for for longest first, until the rest are within the bound. */
    private fun giveUp() {
        val keep = if (dropped) 0 else tools.keep
        var held = states.values.sumOf { it.bytes }
        for (state in states.values) {
            if (held <= keep) return
            val picture = state.preview as? Preview.Picture
            if (picture == null || state.inView) continue
            held -= state.bytes
            state.preview = null
            // now, not when the collector gets to it: it does not see how large the pixels are
            picture.bitmap.asSkiaBitmap().close()
        }
    }

    private val ResultState.bytes: Long
        get() = (preview as? Preview.Picture)?.bitmap?.let { it.width * 4L * it.height } ?: 0
}

/** The states of the results of the run [run], which are dropped when another run is shown. */
@Composable
internal fun rememberResultStates(
    run: String,
    tools: ResultTools,
): ResultStates {
    val scope = rememberCoroutineScope()
    val states = remember(run) { ResultStates(tools, scope) }
    DisposableEffect(states) { onDispose { states.drop() } }
    return states
}

/** One result file: its name and size, a preview where there is one, and what can be done with it. */
@Composable
internal fun ResultView(
    file: ResultFile,
    states: ResultStates,
    actions: FileActions,
) {
    val state = remember(states, file) { states.of(file) }
    DisposableEffect(state) {
        state.inView = true
        onDispose { states.leave(state) }
    }
    LaunchedEffect(state) { states.load(state) }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            MiddleLine(file.name, MaterialTheme.typography.titleSmall, Modifier.weight(1f))
            Text(formatSize(file.size), style = MaterialTheme.typography.bodySmall)
        }
        PreviewView(state.preview, state.size, visible(file.name))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (canOpen(file.name)) TextButton(onClick = { states.act(state, actions::open) }) { Text("Open") }
            TextButton(onClick = { states.act(state, actions::reveal) }) { Text(actions.revealLabel) }
        }
        state.message?.let { Text(it, color = MaterialTheme.colorScheme.error) }
    }
}

/** Nothing, in the place of a picture of this size. */
private class Blank(
    override val intrinsicSize: Size,
) : Painter() {
    override fun DrawScope.onDraw() = Unit
}

private val pictureModifier = Modifier.heightIn(max = 420.dp)

@Composable
private fun PreviewView(
    preview: Preview?,
    size: Size?,
    name: String,
) {
    when (preview) {
        is Preview.Picture -> {
            Image(preview.bitmap, name, pictureModifier, contentScale = ContentScale.Fit)
        }

        is Preview.Words -> {
            Box(Modifier.fillMaxWidth().heightIn(max = 320.dp).verticalScroll(rememberScrollState())) {
                SelectionContainer {
                    Text(preview.text, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
                }
            }
            if (preview.cut) Text("Only the first 256 KiB is shown.", style = MaterialTheme.typography.labelMedium)
            if (preview.shortened) Text("Very long lines are shortened.", style = MaterialTheme.typography.labelMedium)
        }

        is Preview.Failed -> {
            Text(preview.reason, color = MaterialTheme.colorScheme.error)
        }

        Preview.None -> {}

        null -> {
            if (size != null) Image(Blank(size), null, pictureModifier, contentScale = ContentScale.Fit)
        }
    }
}
