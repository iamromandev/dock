package dev.dock.cross

/**
 * The rows of a `pick` with the user's ticks and the group the list is filtered to. Immutable: each change returns a new
 * one. Ticks of rows the filter hides are kept, and a blocked row is never [chosen].
 */
data class Checklist(
    val columns: List<String>,
    val rows: List<PickRow>,
    val ticked: Set<String>,
    val filter: String?,
) {
    val shown: List<PickRow> by lazy { if (filter == null) rows else rows.filter { it.group == filter } }

    /** The ticked rows in list order, the hidden ones included. */
    val chosen: List<PickRow> by lazy { rows.filter { it.blocked == null && it.key in ticked } }

    val chosenSize: Long by lazy { chosen.sumOf { it.size ?: 0 } }

    /** One total per group, in the order the groups first appear; rows without a group are in none. */
    val groups: List<GroupTotal> by lazy {
        rows
            .filter { it.group != null }
            .groupBy { it.group.orEmpty() }
            .map { (name, members) ->
                GroupTotal(
                    name = name,
                    size = members.sumOf { it.size ?: 0 },
                    count = members.size,
                    tickedSize = members.filter { it.blocked == null && it.key in ticked }.sumOf { it.size ?: 0 },
                )
            }
    }

    /** A blocked or unknown key changes nothing. */
    fun tick(
        key: String,
        on: Boolean,
    ): Checklist {
        if (rows.none { it.key == key && it.blocked == null }) return this
        return copy(ticked = if (on) ticked + key else ticked - key)
    }

    /** Ticks or unticks the free rows that are shown. */
    fun tickShown(on: Boolean): Checklist {
        val keys = shown.filter { it.blocked == null }.map { it.key }.toSet()
        return copy(ticked = if (on) ticked + keys else ticked - keys)
    }

    /** The same group again clears the filter. */
    fun filterBy(group: String): Checklist = copy(filter = if (filter == group) null else group)
}

/** The list as the plugin sent it, with its ticks and no filter. */
fun AskInfo.Pick.checklist(): Checklist =
    Checklist(columns, rows, rows.filter { it.ticked && it.blocked == null }.map { it.key }.toSet(), null)

data class GroupTotal(
    val name: String,
    val size: Long,
    val count: Int,
    val tickedSize: Long,
)
