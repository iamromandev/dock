package dev.dock.cross.desktop

import androidx.compose.ui.graphics.asSkiaBitmap
import dev.dock.cross.ResultFile
import java.awt.Color
import java.awt.image.BufferedImage
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.io.RandomAccessFile
import java.nio.file.Path
import java.util.Base64
import java.util.zip.CRC32
import javax.imageio.IIOImage
import javax.imageio.ImageIO
import javax.imageio.ImageWriteParam
import kotlin.io.path.ExperimentalPathApi
import kotlin.io.path.createTempDirectory
import kotlin.io.path.deleteRecursively
import kotlin.io.path.fileSize
import kotlin.io.path.readBytes
import kotlin.io.path.writeBytes
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertTrue

/** A picture of [width] x [height] in [format], as a file in [dir]. */
internal fun picture(
    dir: Path,
    name: String,
    width: Int = 6,
    height: Int = 4,
    format: String = "png",
): Path {
    val path = dir.resolve(name)
    check(ImageIO.write(BufferedImage(width, height, BufferedImage.TYPE_INT_RGB), format, path.toFile()))
    return path
}

/** A PNG that is only a signature and a header which claims 50000 x 50000 pixels. */
private fun hugeHeader(): ByteArray {
    val header = ByteArrayOutputStream()
    DataOutputStream(header).apply {
        writeBytes("IHDR")
        writeInt(50_000)
        writeInt(50_000)
        write(byteArrayOf(8, 2, 0, 0, 0))
    }
    val crc = CRC32().apply { update(header.toByteArray()) }
    val out = ByteArrayOutputStream()
    DataOutputStream(out).apply {
        write(byteArrayOf(-119, 80, 78, 71, 13, 10, 26, 10))
        writeInt(13)
        write(header.toByteArray())
        writeInt(crc.value.toInt())
        // the start of the pixels, so that the header is read as that of a whole file
        writeInt(0)
        writeBytes("IDAT")
        writeInt(CRC32().apply { update("IDAT".toByteArray()) }.value.toInt())
    }
    return out.toByteArray()
}

/** A JPEG, red on its left half and blue on its right, which is progressive if asked for. */
private fun jpeg(progressive: Boolean = false): ByteArray {
    val image = BufferedImage(64, 32, BufferedImage.TYPE_INT_RGB)
    for (y in 0 until 32) for (x in 0 until 64) image.setRGB(x, y, (if (x < 32) Color.RED else Color.BLUE).rgb)
    val out = ByteArrayOutputStream()
    val writer = ImageIO.getImageWritersByFormatName("jpg").next()
    ImageIO.createImageOutputStream(out).use {
        writer.output = it
        val how = writer.defaultWriteParam
        if (progressive) how.progressiveMode = ImageWriteParam.MODE_DEFAULT
        writer.write(null, IIOImage(image, null, null), how)
    }
    writer.dispose()
    return out.toByteArray()
}

/** [jpeg] with an EXIF block which says that it has to be turned by 90 degrees clockwise. */
private fun turned(jpeg: ByteArray): ByteArray {
    val exif = ByteArrayOutputStream()
    DataOutputStream(exif).apply {
        writeShort(0xFFE1)
        writeShort(34)
        writeBytes("Exif\u0000\u0000MM")
        writeShort(42)
        writeInt(8)
        // one entry: the orientation (0x0112), a short, one value, 6
        for (short in listOf(1, 0x0112, 3, 0, 1, 6, 0, 0, 0)) writeShort(short)
    }
    return jpeg.copyOf(2) + exif.toByteArray() + jpeg.drop(2)
}

private const val WEBP = "UklGRhwAAABXRUJQVlA4TA8AAAAvBcAAAAcQ5Y/+ByKi/wEA"

@OptIn(ExperimentalPathApi::class)
class PreviewTest {
    private val dir = createTempDirectory("preview")

    @AfterTest
    fun end() = dir.deleteRecursively()

    private fun preview(path: Path) = loadPreview(ResultFile(path.toString(), 0))

    private fun preview(
        name: String,
        bytes: ByteArray,
    ) = preview(dir.resolve(name).also { it.writeBytes(bytes) })

    private fun words(bytes: ByteArray) = assertIs<Preview.Words>(preview("a.txt", bytes))

    private fun reason(of: Preview) = assertIs<Preview.Failed>(of).reason

    // R6. Bug caught: a format is not decoded, or the picture comes out with another size.
    @Test
    fun picturesAreDecoded() {
        dir.resolve("a.webp").writeBytes(Base64.getDecoder().decode(WEBP))
        for (format in listOf("png", "jpg", "gif", "bmp")) {
            picture(dir, "a.$format", format = format)
        }
        for (format in listOf("png", "jpg", "gif", "bmp", "webp")) {
            val shown = assertIs<Preview.Picture>(preview(dir.resolve("a.$format")), format)
            assertEquals(6 to 4, shown.bitmap.width to shown.bitmap.height, format)
        }
    }

    // NFR3. Bug caught: a picture is kept at its full size, or its proportions are lost.
    @Test
    fun aLargePictureIsKeptSmaller() {
        val shown = assertIs<Preview.Picture>(preview(picture(dir, "large.png", 3000, 1500)))
        assertEquals(2048 to 1024, shown.bitmap.width to shown.bitmap.height)
    }

    // R6. Bug caught: a photo that says how it has to be turned is shown lying on its side.
    @Test
    fun aTurnedPictureIsShownUpright() {
        val shown = assertIs<Preview.Picture>(preview("a.jpg", turned(jpeg()))).bitmap
        assertEquals(32 to 64, shown.width to shown.height)
        val (top, bottom) = listOf(8, 56).map { Color(shown.asSkiaBitmap().getColor(16, it)) }
        assertTrue(top.red > 200 && top.blue < 50 && bottom.blue > 200 && bottom.red < 50, "$top $bottom")
    }

    // AC6, NFR3. Bug caught: the whole of a long file is read into the screen, or the note is missing.
    @Test
    fun aLongTextIsCutAfter256KiB() {
        val shown = assertIs<Preview.Words>(preview("a.md", "a b\n".repeat(75 * 1024).toByteArray()))
        assertEquals(256 * 1024 to true, shown.text.length to shown.cut)
        assertEquals(false, words("a b\n".repeat(64 * 1024).toByteArray()).cut)
    }

    // R7. Bug caught: the cut leaves a broken character at the end.
    @Test
    fun aCharacterCutInHalfIsDropped() {
        for (character in listOf("é", "€", "😀", "\r\n")) {
            val start = "a b ".repeat(64 * 1024).dropLast(1)
            assertEquals(start, words((start + character + "tail").toByteArray()).text, character)
        }
    }

    // R7. Bug caught: a bidi or control character reorders the text, newlines are lost, or bad UTF-8 fails the preview.
    @Test
    fun hiddenCharactersAreReplacedAndLinesStay() {
        val bytes = "\uFEFFa\u202Eb\u0007\tc\r\nd\n".toByteArray() + byteArrayOf(-1)
        assertEquals("a\uFFFDb\uFFFD\tc\nd\n\uFFFD", words(bytes).text)
    }

    // R7. Bug caught: emoji and Persian or Indic words fall apart, because what joins them is taken for a hidden character.
    @Test
    fun joinersAreKeptInTextAndNotInNames() {
        val joined = "👩\u200D💻 می\u200Cخواهم"
        assertEquals(joined, words(joined.toByteArray()).text)
        assertEquals("a\uFFFDb", visible("a\u200Db"))
    }

    // R7. Bug caught: a long text without a place to break a line, which stops the window for seconds, is shown whole.
    @Test
    fun aVeryLongStretchWithoutABreakIsShortened() {
        val shown = words("start ${"x".repeat(5000)} \n${"😀\u200D".repeat(3000)}\nend".toByteArray())
        val (first, second, last) = shown.text.split('\n')
        assertEquals("start ${"x".repeat(1000)}… ", first)
        // 1000 would be in the middle of an emoji
        assertTrue(second.length in 900..1001 && second.endsWith("…") && !second[second.length - 2].isHighSurrogate(), second)
        assertEquals("end" to true, last to shown.shortened)
    }

    // R7. Bug caught: a paragraph on one line, which is how a story comes, is shortened as if it could not be broken.
    @Test
    fun aLongParagraphOnOneLineStaysWhole() {
        for (sentence in listOf("Once upon a time there was a fox. ", "昔々あるところに狐がいました。", "x".repeat(1000) + " ")) {
            val paragraph = sentence.repeat(20_000 / sentence.length)
            assertEquals(Preview.Words(paragraph, cut = false, shortened = false), words(paragraph.toByteArray()))
        }
    }

    // AC8. Bug caught: a deleted or damaged picture throws, or leaves an empty space without a reason.
    @Test
    fun aMissingOrDamagedPictureGivesAReason() {
        assertEquals("The file is no longer there.", reason(preview(dir.resolve("gone.png"))))
        val whole = picture(dir, "whole.png", 200, 200)
        for (bytes in listOf("not a picture".toByteArray(), whole.readBytes().copyOf(whole.fileSize().toInt() / 2))) {
            assertEquals("The file could not be shown.", reason(preview("bad.png", bytes)))
        }
        // its scans each cover the whole picture, so half of them still give one, only a poor one
        val scans = jpeg(progressive = true)
        assertIs<Preview.Picture>(preview("good.jpg", scans + ByteArray(9)))
        assertEquals("The file could not be shown.", reason(preview("bad.jpg", scans.copyOf(scans.size * 3 / 4))))
    }

    // AC8, NFR3. Bug caught: a huge picture is read or decoded and takes the app's memory.
    @Test
    fun anOversizedPictureIsNotDecoded() {
        val big = dir.resolve("big.png")
        RandomAccessFile(big.toFile(), "rw").use { it.setLength(60L * 1024 * 1024) }
        assertTrue("50 MB" in reason(preview(big)))
        assertTrue("64 megapixels" in reason(preview("huge.png", hugeHeader())))
    }
}
