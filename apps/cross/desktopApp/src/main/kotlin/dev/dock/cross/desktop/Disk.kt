package dev.dock.cross.desktop

import dev.dock.cross.DiskSpace
import java.io.IOException
import java.nio.file.Files
import java.nio.file.Path

/** The size and the usable space of the disk that holds [home], or null when it cannot be read. */
fun diskSpace(home: Path): DiskSpace? =
    try {
        val store = Files.getFileStore(home)
        DiskSpace(store.totalSpace, store.usableSpace)
    } catch (_: IOException) {
        null
    }
