package dev.dock.cross.desktop

import java.nio.file.Files
import kotlin.io.path.deleteExisting
import kotlin.test.Test
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class DiskTest {
    // Bug caught: the numbers are swapped or in another unit, or a path that is not there throws and ends the screen.
    @Test
    fun aFolderGivesTheNumbersOfItsDiskAndAMissingOneNone() {
        val folder = Files.createTempDirectory("disk")
        try {
            val space = assertNotNull(diskSpace(folder))
            assertTrue(space.free in 1..<space.total, space.toString())
            assertTrue(space.total > 1_000_000_000, space.toString())
            assertNull(diskSpace(folder.resolve("missing")))
        } finally {
            folder.deleteExisting()
        }
    }
}
