package dev.dock.cross.desktop

/** What the app can do with a result file, from its extension. [Media] is opened outside the app: audio, video, PDF. */
enum class FileKind { Image, Text, Media, Other }

private val IMAGE = setOf("png", "jpg", "jpeg", "webp", "gif", "bmp")
private val TEXT = setOf("txt", "md", "srt", "vtt", "json", "csv")
private val MEDIA = setOf("pdf", "wav", "mp3", "m4a", "aac", "flac", "ogg", "opus", "mp4", "mov", "mkv", "webm")

fun fileKind(name: String): FileKind =
    when (name.substringAfterLast('.', "").lowercase()) {
        in IMAGE -> FileKind.Image
        in TEXT -> FileKind.Text
        in MEDIA -> FileKind.Media
        else -> FileKind.Other
    }

/** Whether the file may be handed to the system to open: nothing that could run as a program or a page. */
fun canOpen(name: String): Boolean = fileKind(name) != FileKind.Other
