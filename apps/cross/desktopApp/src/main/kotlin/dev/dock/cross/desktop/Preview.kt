package dev.dock.cross.desktop

import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asComposeImageBitmap
import dev.dock.cross.ResultFile
import org.jetbrains.skia.Bitmap
import org.jetbrains.skia.BreakIterator
import org.jetbrains.skia.Canvas
import org.jetbrains.skia.Codec
import org.jetbrains.skia.Color
import org.jetbrains.skia.ColorAlphaType
import org.jetbrains.skia.ColorSpace
import org.jetbrains.skia.Data
import org.jetbrains.skia.EncodedOrigin
import org.jetbrains.skia.FilterMipmap
import org.jetbrains.skia.FilterMode
import org.jetbrains.skia.Image
import org.jetbrains.skia.ImageInfo
import org.jetbrains.skia.MipmapMode
import org.jetbrains.skia.Rect
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.Path
import kotlin.io.path.inputStream
import kotlin.math.roundToInt

sealed interface Preview {
    data class Picture(
        val bitmap: ImageBitmap,
    ) : Preview

    /** [cut]: the file goes on after [text]. [shortened]: long stretches of it are not whole. */
    data class Words(
        val text: String,
        val cut: Boolean,
        val shortened: Boolean = false,
    ) : Preview

    data class Failed(
        val reason: String,
    ) : Preview

    data object None : Preview
}

typealias PreviewLoader = suspend (ResultFile) -> Preview

private const val MAX_PICTURE_BYTES = 50L * 1024 * 1024
private const val MAX_PIXELS = 64_000_000L
private const val MAX_TEXT_BYTES = 256 * 1024

/** The longest side of a picture that is kept, which is more than it is ever shown at. */
private const val MAX_SIDE = 2048

/**
 * The most characters in a row without a place to break the line. The time to lay out a stretch grows with the square of
 * its length: 256 KiB of letters take about 2 s, on the UI thread.
 */
private const val MAX_STRETCH = 1000

/** Kept in text, as the host does: they join emoji and the letters of Persian and Indic words, and hide nothing. */
private const val JOINERS = "\u200C\u200D"

internal const val GONE = "The file is no longer there."
private const val NOT_SHOWN = "The file could not be shown."

/** The preview of [file], read from disk: it blocks, so it is not for the UI thread. Never throws an exception. */
fun loadPreview(file: ResultFile): Preview {
    val kind = fileKind(file.name)
    if (kind != FileKind.Image && kind != FileKind.Text) return Preview.None
    return try {
        // the server sends the real path, so a link here is not the file it checked
        val path = Path.of(file.path)
        if (!Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)) {
            Preview.Failed(GONE)
        } else if (kind == FileKind.Image) {
            picture(path)
        } else {
            words(path)
        }
    } catch (_: Exception) {
        Preview.Failed(NOT_SHOWN)
    }
}

/** A picture is decoded only when its bytes and the pixels its header claims are within bounds. */
private fun picture(path: Path): Preview {
    if (Files.size(path) > MAX_PICTURE_BYTES) return Preview.Failed("The picture is larger than 50 MB.")
    val bytes = Files.readAllBytes(path)
    if (endsEarly(bytes)) return Preview.Failed(NOT_SHOWN)
    Data.makeFromBytes(bytes).use { data ->
        Codec.makeFromData(data).use { codec ->
            if (codec.width.toLong() * codec.height > MAX_PIXELS) return Preview.Failed("The picture has more than 64 megapixels.")
            Bitmap().use { whole ->
                val info = codec.imageInfo
                val opaque = info.colorAlphaType == ColorAlphaType.OPAQUE
                check(whole.allocPixels(if (opaque) info else info.withColorAlphaType(ColorAlphaType.PREMUL)))
                // throws for a damaged file, which Image would decode as far as it goes without a word
                codec.readPixels(whole)
                // immutable, so that the image shares its pixels
                return Image.makeFromBitmap(whole.setImmutable()).use { Preview.Picture(upright(it, codec.encodedOrigin)) }
            }
        }
    }
}

/** A copy of [image] turned as its file says, and no larger than it has to be. */
private fun upright(
    image: Image,
    origin: EncodedOrigin,
): ImageBitmap {
    val width = if (origin.swapsWidthHeight()) image.height else image.width
    val height = if (origin.swapsWidthHeight()) image.width else image.height
    val scale = minOf(1f, MAX_SIDE.toFloat() / maxOf(width, height))
    val across = (width * scale).roundToInt().coerceAtLeast(1)
    val down = (height * scale).roundToInt().coerceAtLeast(1)
    val copy = Bitmap()
    check(copy.allocPixels(ImageInfo.makeN32(across, down, ColorAlphaType.PREMUL, ColorSpace.sRGB)))
    Canvas(copy).use { canvas ->
        canvas.clear(Color.TRANSPARENT)
        canvas.scale(across.toFloat() / width, down.toFloat() / height)
        canvas.concat(origin.toMatrix(width, height))
        val all = Rect.makeWH(image.width.toFloat(), image.height.toFloat())
        canvas.drawImageRect(image, all, all, FilterMipmap(FilterMode.LINEAR, MipmapMode.LINEAR), null, true)
    }
    return copy.setImmutable().asComposeImageBitmap()
}

/**
 * Whether [bytes] are a JPEG without its end marker. The decoder says so itself, except for a progressive one, which it
 * shows with what there is.
 */
private fun endsEarly(bytes: ByteArray): Boolean {
    fun at(i: Int) = bytes[i].toInt() and 0xFF
    if (bytes.size < 2 || at(0) != 0xFF || at(1) != 0xD8) return false
    var i = 2
    while (i + 1 < bytes.size) {
        val marker = at(i + 1)
        when {
            // the pixels between the markers, where an FF is followed by 00 or by a restart marker, or fill bytes
            at(i) != 0xFF || marker == 0xFF -> i++

            marker <= 0x01 || marker in 0xD0..0xD8 -> i += 2

            marker == 0xD9 -> return false

            // a segment: its length is skipped, as it may hold a small picture with an end of its own
            i + 3 < bytes.size -> i += 2 + (at(i + 2) shl 8 or at(i + 3))

            else -> return true
        }
    }
    return true
}

private fun words(path: Path): Preview {
    val bytes = path.inputStream().use { it.readNBytes(MAX_TEXT_BYTES + 1) }
    val cut = bytes.size > MAX_TEXT_BYTES
    val length = if (cut) wholeCharacters(bytes, MAX_TEXT_BYTES) else bytes.size
    val text = String(bytes, 0, length, Charsets.UTF_8).removePrefix("\uFEFF").replace("\r\n", "\n")
    val seen = visible(text, keep = "\n\t$JOINERS")
    val shown = shortenStretches(seen)
    return Preview.Words(shown, cut, shortened = shown != seen)
}

/** [text] with only the start of every stretch over [MAX_STRETCH] in which the layout finds no place to break the line. */
private fun shortenStretches(text: String): String =
    buildString {
        // the rules the layout itself uses, so prose in a script without spaces stays whole
        BreakIterator.makeLineInstance().use { breaks ->
            breaks.setText(text)
            var start = 0
            while (true) {
                val end = breaks.next()
                if (end == BreakIterator.DONE) break
                // the spaces and the newline after a word belong to its stretch
                val stretch = text.substring(start, end)
                val word = stretch.trimEnd(' ', '\t', '\n')
                if (word.length > MAX_STRETCH) {
                    val half = word[MAX_STRETCH - 1].isHighSurrogate()
                    append(word, 0, if (half) MAX_STRETCH - 1 else MAX_STRETCH).append('…').append(stretch, word.length, stretch.length)
                } else {
                    append(stretch)
                }
                start = end
            }
        }
    }

/** The length of the first [limit] bytes of UTF-8 without a character, or a CR LF, that the limit cuts in half. */
private fun wholeCharacters(
    bytes: ByteArray,
    limit: Int,
): Int {
    if (bytes[limit - 1] == '\r'.code.toByte() && bytes[limit] == '\n'.code.toByte()) return limit - 1
    var start = limit
    // back over the continuation bytes (10xxxxxx) to the first byte of the character at the limit
    while (start > 0 && limit - start < 3 && bytes[start].toInt() and 0xC0 == 0x80) start--
    return start
}
