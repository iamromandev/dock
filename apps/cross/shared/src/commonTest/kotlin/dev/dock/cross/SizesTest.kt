package dev.dock.cross

import kotlin.test.Test
import kotlin.test.assertEquals

class SizesTest {
    // Bug caught: the app shows another size than mac does: 1024-based units, or "1000.0 kB" instead of the next unit.
    @Test
    fun sizesAreInTheUnitsOfTheFinder() {
        val cases =
            listOf(
                0L to "0 B",
                999L to "999 B",
                1500L to "1.5 kB",
                999_999L to "1.0 MB",
                2_400_000_000L to "2.4 GB",
                10_000_000_000_000_000L to "10000.0 TB",
            )
        assertEquals(cases.map { it.second }, cases.map { formatSize(it.first) })
    }

    // Bug caught: a size between two tenths is rounded by its decimal digits, while mac rounds the double it has. The
    // expected texts are what plugins/mac/src/text/units.py gives.
    @Test
    fun aSizeBetweenTwoTenthsIsRoundedLikeInMac() {
        val cases =
            listOf(
                1050L to "1.1 kB",
                1150L to "1.1 kB",
                1250L to "1.2 kB",
                1350L to "1.4 kB",
                999_949L to "999.9 kB",
                999_950L to "1.0 MB",
                1_050_000L to "1.1 MB",
                2_250_000_000L to "2.2 GB",
            )
        assertEquals(cases.map { it.second }, cases.map { formatSize(it.first) })
    }
}
