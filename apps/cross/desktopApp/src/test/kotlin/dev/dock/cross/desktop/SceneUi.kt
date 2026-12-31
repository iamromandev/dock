package dev.dock.cross.desktop

import androidx.compose.runtime.Composable
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.InternalComposeUiApi
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getAllSemanticsNodes
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.state.ToggleableState
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.toSize
import dev.dock.cross.Connection
import dev.dock.cross.Transport
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Runnable
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.receiveAsFlow
import java.util.concurrent.ConcurrentLinkedQueue
import kotlin.coroutines.CoroutineContext

/** Keeps work, which a timer may hand in from its own thread, until the test's thread does it. */
private class Queue : CoroutineDispatcher() {
    private val work = ConcurrentLinkedQueue<Runnable>()

    override fun dispatch(
        context: CoroutineContext,
        block: Runnable,
    ) {
        work += block
    }

    fun drain() {
        while (true) (work.poll() ?: return).run()
    }
}

/**
 * A compose scene that is read through its semantics and driven with the pointer and the keyboard, without a window. All
 * its effects run on the thread of the test, inside [frames].
 */
@OptIn(InternalComposeUiApi::class)
class SceneUi(
    width: Int = 900,
    height: Int = 700,
    content: @Composable () -> Unit,
) : AutoCloseable {
    private val queue = Queue()
    private val scene = ImageComposeScene(width, height, Density(1f), coroutineContext = queue, content = content)
    private var time = 0L

    init {
        frames()
    }

    /** Draws what changed since the last event. */
    fun frames() {
        repeat(5) {
            queue.drain()
            scene.render(time.also { time += 100_000_000 })
        }
        queue.drain()
    }

    private val nodes: List<SemanticsNode> get() = scene.semanticsOwners.flatMap { it.getAllSemanticsNodes(mergingEnabled = true) }

    private fun SemanticsNode.texts() = config.getOrNull(SemanticsProperties.Text).orEmpty().map { it.text }

    val texts: List<String> get() = nodes.flatMap { it.texts() }

    /** The content descriptions, which is how a picture is read, but for those of the plugin list. */
    val descriptions: List<String> get() =
        nodes.filterNot { it.tag == ROW_TAG }.flatMap { it.config.getOrNull(SemanticsProperties.ContentDescription).orEmpty() }

    /** What a screen reader says of each row of the plugin list, from top to bottom. */
    val pluginRows: List<String> get() = nodes.filter { it.tag == ROW_TAG }.sortedBy { it.boundsInRoot.top }.mapNotNull { it.spoken }

    private val SemanticsNode.tag: String? get() = config.getOrNull(SemanticsProperties.TestTag)

    val rows: List<SemanticsNode> get() =
        nodes.filter { SemanticsProperties.ToggleableState in it.config && it.config.getOrNull(SemanticsProperties.Role) == Role.Checkbox }

    fun isOn(text: String): Boolean = node(text).config.getOrNull(SemanticsProperties.ToggleableState) == ToggleableState.On

    val ticks: List<Boolean> get() = rows.map { it.config[SemanticsProperties.ToggleableState] == ToggleableState.On }

    val names: List<String> get() = rows.map { it.config[SemanticsProperties.ContentDescription].joinToString() }

    /** The one that a screen reader calls [description]. */
    fun described(description: String): SemanticsNode = nodes.single { it.spoken == description }

    /** The text fields, from top to bottom, but for the search field above the list. */
    val fields: List<SemanticsNode> get() = nodes.filter { SemanticsActions.SetText in it.config && !it.isSearch }

    /** The search field above the plugin list. */
    val search: SemanticsNode get() = nodes.single { it.isSearch }

    val SemanticsNode.isSearch: Boolean get() = tag == SEARCH_TAG

    /** The field whose label is [label]. */
    fun field(label: String): SemanticsNode = fields.single { label in it.texts() }

    /** The sliders, from top to bottom. */
    val sliders: List<SemanticsNode> get() = nodes.filter { SemanticsActions.SetProgress in it.config }

    /** What has the keyboard; a menu that is open comes after what opened it. */
    val focused: SemanticsNode? get() = nodes.lastOrNull { it.config.getOrNull(SemanticsProperties.Focused) == true }

    /** What a screen reader says: the desktop reads no state description, so a value has to be in it. */
    val SemanticsNode.spoken: String? get() = config.getOrNull(SemanticsProperties.ContentDescription)?.joinToString()

    /** Whether all of it is in sight: not cut off by the window or by what scrolls. */
    val SemanticsNode.isWhole: Boolean get() = size.height > 0 && size.width > 0 && boundsInRoot.size == size.toSize()

    /** How a text was laid out, as one that is cut off says so only here. */
    val SemanticsNode.layout: TextLayoutResult get() =
        mutableListOf<TextLayoutResult>().also { config[SemanticsActions.GetTextLayoutResult].action?.invoke(it) }.single()

    val SemanticsNode.isSelected: Boolean get() = config.getOrNull(SemanticsProperties.Selected) == true

    /** Presses Tab until what has the keyboard fits. */
    fun tabTo(
        what: String,
        fits: SceneUi.(SemanticsNode) -> Boolean,
    ) {
        repeat(40) {
            focused?.let { if (fits(it)) return }
            press(Key.Tab)
        }
        error("Tab never reached $what")
    }

    fun SemanticsNode.shows(text: String): Boolean = text in texts()

    /** Moves a slider as a screen reader or a pointer does, to [to] of its way. */
    fun slide(
        slider: SemanticsNode,
        to: Float,
    ) {
        val range = slider.config[SemanticsProperties.ProgressBarRangeInfo].range
        slider.config[SemanticsActions.SetProgress].action?.invoke(range.start + to * (range.endInclusive - range.start))
        frames()
    }

    val SemanticsNode.typed: String get() = config[SemanticsProperties.EditableText].text

    /** Replaces the text of a field, as an input method does. */
    fun type(
        field: SemanticsNode,
        text: String,
    ) {
        field.config[SemanticsActions.SetText].action?.invoke(AnnotatedString(text))
        frames()
    }

    fun node(text: String): SemanticsNode = nodes.single { text in it.texts() }

    /** All that show [text], from top to bottom. */
    fun nodes(text: String): List<SemanticsNode> = nodes.filter { text in it.texts() }

    fun isOff(text: String): Boolean = SemanticsProperties.Disabled in node(text).config

    fun isFocused(text: String): Boolean = node(text).config.getOrNull(SemanticsProperties.Focused) == true

    fun click(node: SemanticsNode) = click(node.boundsInRoot.center)

    fun click(text: String) = click(node(text))

    fun click(at: Offset) {
        scene.sendPointerEvent(PointerEventType.Move, at)
        scene.sendPointerEvent(PointerEventType.Press, at)
        frames()
        scene.sendPointerEvent(PointerEventType.Release, at)
        frames()
    }

    /** Turns the wheel over [at]: down for a positive [by]. */
    fun scroll(
        at: Offset,
        by: Float,
    ) {
        scene.sendPointerEvent(PointerEventType.Move, at)
        scene.sendPointerEvent(PointerEventType.Scroll, at, scrollDelta = Offset(0f, by))
        frames()
    }

    /** Presses at [from] and lets go at [to]. */
    fun drag(
        from: Offset,
        to: Offset,
    ) {
        scene.sendPointerEvent(PointerEventType.Move, from)
        scene.sendPointerEvent(PointerEventType.Press, from)
        frames()
        scene.sendPointerEvent(PointerEventType.Move, to)
        frames()
        scene.sendPointerEvent(PointerEventType.Release, to)
        frames()
    }

    fun hover(node: SemanticsNode) {
        scene.sendPointerEvent(PointerEventType.Move, node.boundsInRoot.center)
        frames()
    }

    /** For what shows after a delay of its own, such as a tooltip. */
    fun waitFor(text: String) {
        val end = System.nanoTime() + 5_000_000_000
        while (text !in texts) {
            check(System.nanoTime() < end) { "$text did not show: $texts" }
            Thread.sleep(20)
            frames()
        }
    }

    fun press(
        key: Key,
        shift: Boolean = false,
    ) {
        scene.sendKeyEvent(KeyEvent(key, KeyEventType.KeyDown, isShiftPressed = shift))
        frames()
        scene.sendKeyEvent(KeyEvent(key, KeyEventType.KeyUp, isShiftPressed = shift))
        frames()
    }

    /** One half of a [press], for a key that is held while something else appears. */
    fun key(
        key: Key,
        type: KeyEventType,
    ) {
        scene.sendKeyEvent(KeyEvent(key, type))
        frames()
    }

    /** Waits for as long as a button that has just appeared takes no click. */
    fun settle() {
        Thread.sleep(700)
        frames()
    }

    override fun close() {
        scene.close()
        queue.drain()
    }
}

/** Welcomes the client, records what it sends and answers through [push]. */
class FakeServer(
    private val pickFiles: Boolean = false,
    private val allowInstall: Boolean = false,
) : Transport,
    Connection {
    private val frames = Channel<String>(Channel.UNLIMITED)
    val sent = mutableListOf<String>()

    override val incoming = frames.receiveAsFlow()

    override suspend fun connect(url: String): Connection = this

    override suspend fun send(text: String) {
        sent += text
        if (sent.size == 1) {
            push("""{"type":"welcome","version":2,"server":"fake","pick_files":$pickFiles,"allow_install":$allowInstall}""")
        }
    }

    override fun close() {
        frames.close()
    }

    fun push(text: String) {
        frames.trySend(text)
    }
}
