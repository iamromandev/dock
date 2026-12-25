package dev.dock.cross.desktop

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.awt.Desktop
import java.io.File
import java.nio.file.Files
import java.nio.file.LinkOption

interface FileActions {
    val revealLabel: String

    /** Returns the message to show, or null. */
    suspend fun open(path: String): String?

    /** Returns the message to show, or null. */
    suspend fun reveal(path: String): String?
}

/** The system's way to show a folder with one file selected, or null where it has none. */
private fun systemSelect(): ((File) -> Unit)? {
    if (!Desktop.isDesktopSupported()) return null
    val desktop = Desktop.getDesktop()
    return if (desktop.isSupported(Desktop.Action.BROWSE_FILE_DIR)) desktop::browseFileDirectory else null
}

class DesktopFileActions(
    os: String = System.getProperty("os.name").orEmpty(),
    private val openFile: (File) -> Unit = { Desktop.getDesktop().open(it) },
    private val select: ((File) -> Unit)? = systemSelect(),
) : FileActions {
    override val revealLabel = if (os.startsWith("Mac")) "Show in Finder" else "Show in folder"

    override suspend fun open(path: String): String? {
        if (!canOpen(File(path).name)) return "This type of file is not opened from here."
        return onFile(path, "The file could not be opened.", openFile)
    }

    override suspend fun reveal(path: String): String? =
        onFile(path, "The folder could not be opened.") { file ->
            select?.invoke(file) ?: openFile(file.absoluteFile.parentFile)
        }

    /** Runs [action] on the file if it is still there: it may have been changed since the run ended. */
    private suspend fun onFile(
        path: String,
        failed: String,
        action: (File) -> Unit,
    ): String? =
        withContext(Dispatchers.IO) {
            try {
                val file = File(path)
                if (!Files.isRegularFile(file.toPath(), LinkOption.NOFOLLOW_LINKS)) {
                    GONE
                } else {
                    action(file)
                    null
                }
            } catch (_: Exception) {
                failed
            }
        }
}
