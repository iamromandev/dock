package dev.dock.cross.desktop

import dev.dock.cross.InputForm
import java.awt.FileDialog
import java.awt.Frame

/** Asks for files: the dialog's title, whether several can be chosen and the extensions to offer (any when empty). */
typealias ChooseFiles = (title: String, many: Boolean, accept: List<String>) -> List<String>

/** The system's chooser for files, over the window [owner]. */
fun fileChooser(owner: Frame?): ChooseFiles = { title, many, accept -> chooseFiles(owner, title, many, accept) }

/** Opens the chooser and waits for it: the full paths of the chosen files, or none. */
private fun chooseFiles(
    owner: Frame?,
    title: String,
    many: Boolean,
    accept: List<String>,
): List<String> {
    val dialog = FileDialog(owner, title, FileDialog.LOAD)
    try {
        dialog.isMultipleMode = many
        // macOS greys out what the filter refuses; other systems may not ask it, so the form checks the names too
        if (accept.isNotEmpty()) dialog.setFilenameFilter { _, name -> InputForm.accepts(name, accept) }
        dialog.isVisible = true
        return dialog.files.map { it.absolutePath }
    } finally {
        dialog.dispose()
    }
}
