package dev.dock.cross

private const val STEP = 1000.0

/** The bits kept behind the point: enough for every double from 0.5 up, and ten times the fraction still fits in a Long. */
private const val BITS = 56

/**
 * Bytes as the Finder writes them (1 kB is 1000 bytes): the same text as plugins/mac/src/text/units.py gives for up to
 * 2^53 bytes, since it divides the same double in the same steps and rounds it by its exact value, as Python does.
 */
fun formatSize(bytes: Long): String {
    if (bytes < STEP) return "$bytes B"
    var value = bytes / STEP
    var unit = "kB"
    for (larger in listOf("MB", "GB", "TB")) {
        if (value < 999.95) break // what is rounded to 1000.0 goes to the next unit
        value /= STEP
        unit = larger
    }
    return "${oneDecimal(value)} $unit"
}

/** [value] with one decimal, rounded by its exact value; one exactly between two tenths goes to the even one. */
private fun oneDecimal(value: Double): String {
    val whole = value.toLong()
    val tenfold = ((value - whole) * (1L shl BITS)).toLong() * 10
    val rest = tenfold and ((1L shl BITS) - 1)
    val half = 1L shl (BITS - 1)
    var tenths = whole * 10 + (tenfold shr BITS)
    if (rest > half || (rest == half && tenths % 2 == 1L)) tenths++
    return "${tenths / 10}.${tenths % 10}"
}
