package dev.dock.cross.desktop

import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.rememberTextMeasurer

/**
 * [text] with every character that cannot be seen replaced, so that it stays in its own order and, unless [keep] holds
 * the newline, on one line.
 */
internal fun visible(
    text: String,
    keep: String = "",
): String =
    buildString {
        for (c in text) {
            val hidden =
                when (c.category) {
                    CharCategory.CONTROL, CharCategory.FORMAT, CharCategory.LINE_SEPARATOR, CharCategory.PARAGRAPH_SEPARATOR -> true
                    else -> false
                }
            append(if (hidden && c !in keep) '\uFFFD' else c)
        }
    }

/** The longest form of [text] that [fits], with its middle left out if it must; the start and the end stay. */
internal fun cutMiddle(
    text: String,
    fits: (String) -> Boolean,
): String {
    if (fits(text)) return text

    fun cut(keep: Int): String {
        var head = (keep + 1) / 2
        var tail = text.length - keep / 2
        // never half of a character that takes two
        if (head > 0 && text[head - 1].isHighSurrogate()) head--
        if (tail < text.length && text[tail].isLowSurrogate()) tail++
        return text.take(head) + "…" + text.substring(tail)
    }
    var most = 0
    var tooMany = text.length
    while (tooMany - most > 1) {
        val keep = (most + tooMany) / 2
        if (fits(cut(keep))) most = keep else tooMany = keep
    }
    return cut(most)
}

/** One line of text that loses its middle when there is no room. Compose's own middle ellipsis cuts the end on the desktop. */
@Composable
internal fun MiddleLine(
    text: String,
    style: TextStyle,
    modifier: Modifier = Modifier,
) {
    val measurer = rememberTextMeasurer()
    val whole = remember(text) { visible(text) }
    BoxWithConstraints(modifier) {
        val room = constraints.maxWidth
        val shown =
            remember(whole, room, style, measurer) {
                cutMiddle(whole) { measurer.measure(it, style, softWrap = false, maxLines = 1).size.width <= room }
            }
        Text(shown, style = style, maxLines = 1, softWrap = false)
    }
}
