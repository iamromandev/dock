package dev.dock.cross.desktop

import java.awt.FileDialog
import java.awt.Frame

private const val FOLDERS_ONLY = "apple.awt.fileDialogForDirectories"

/** Opens the system's chooser for folders and waits for it: the full paths of the chosen ones, or none. macOS only. */
fun chooseFolders(): List<String> {
    val before: String? = System.getProperty(FOLDERS_ONLY)
    // it changes every file dialog of the app, so only while this one is open
    System.setProperty(FOLDERS_ONLY, "true")
    val dialog = FileDialog(null as Frame?, "Choose folders", FileDialog.LOAD)
    try {
        dialog.isMultipleMode = true
        dialog.isVisible = true
        return dialog.files.map { it.absolutePath }
    } finally {
        dialog.dispose()
        if (before == null) System.clearProperty(FOLDERS_ONLY) else System.setProperty(FOLDERS_ONLY, before)
    }
}
