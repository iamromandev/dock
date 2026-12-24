package dev.dock.cross

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlin.time.measureTime

class ChecklistTest {
    private fun row(
        key: String,
        group: String?,
        size: Long?,
        blocked: String? = null,
    ) = PickRow(key, listOf("item $key"), group, size, false, blocked)

    private val list =
        Checklist(
            columns = listOf("name"),
            rows =
                listOf(
                    row("1", "apps", 400),
                    row("2", "dev", 300),
                    row("3", "brew", 200),
                    row("4", "apps", 100, blocked = "in use by X"),
                    row("5", "apps", 50),
                ),
            ticked = setOf("2", "3"),
            filter = null,
        )

    private fun keys(rows: List<PickRow>) = rows.map { it.key }

    // Bug caught: filtering drops the hidden ticks, or a second click on the same category keeps the filter.
    @Test
    fun filteringKeepsTheTicksAndTheSameGroupClearsIt() {
        val apps = list.filterBy("apps")
        assertEquals(listOf("1", "4", "5"), keys(apps.shown))
        assertEquals(listOf("2", "3"), keys(apps.chosen))
        assertEquals(500, apps.chosenSize)
        assertEquals(listOf("1", "2", "3", "4", "5"), keys(apps.filterBy("apps").shown))
        assertEquals(listOf("2"), keys(apps.filterBy("dev").shown))
    }

    // Bug caught: "tick all" ticks hidden or blocked rows, or "untick all" clears the ticks outside the filter.
    @Test
    fun tickShownChangesOnlyTheFreeRowsThatAreShown() {
        val all = list.filterBy("apps").tickShown(true)
        assertEquals(setOf("1", "2", "3", "5"), all.ticked)
        assertEquals(setOf("2", "3"), all.tickShown(false).ticked)
    }

    // Bug caught: a blocked or unknown key gets into the answer.
    @Test
    fun aBlockedOrUnknownKeyCannotBeTicked() {
        assertEquals(list, list.tick("4", true))
        assertEquals(list, list.tick("9", true))
        assertEquals(listOf("1", "3"), keys(list.tick("1", true).tick("2", false).chosen))
        assertEquals(listOf("2", "3"), keys(list.copy(ticked = list.ticked + "4").chosen))
    }

    // Bug caught: the totals of a category leave out blocked rows, follow the filter, or count ticks of another one.
    @Test
    fun groupTotalsCountEveryRowAndTheTickedSize() {
        assertEquals(
            listOf(GroupTotal("apps", 550, 3, 0), GroupTotal("dev", 300, 1, 300), GroupTotal("brew", 200, 1, 200)),
            list.filterBy("dev").groups,
        )
        assertEquals(emptyList(), Checklist(listOf("name"), listOf(row("1", null, null)), emptySet(), null).groups)
    }

    // Bug caught: a lookup per row makes filtering, totals or "tick all" quadratic and the screen stutters.
    @Test
    fun aThousandRowsAreHandledInUnder50Milliseconds() {
        val big = Checklist(listOf("name"), List(1000) { row("$it", "g${it % 4}", 1) }, emptySet(), null)

        fun work(): Long {
            val ticked =
                big
                    .filterBy("g1")
                    .tickShown(true)
                    .filterBy("g1")
                    .tickShown(true)
            return ticked.shown.size + ticked.chosen.size + ticked.chosenSize + ticked.groups.sumOf { it.tickedSize }
        }
        repeat(20) { work() }
        var result = 0L
        val took = measureTime { result = work() }
        assertEquals(4000, result)
        assertTrue(took.inWholeMilliseconds < 50, "took $took")
    }
}
