package dev.dock.cross

data class RowKey(
    val plugin: String,
    val command: String,
)

enum class RowState(
    val words: String,
) {
    Installed("installed"),
}

/** One command in the list. [name] is the title of its form where it has one, else the command's name. */
data class PluginRow(
    val key: RowKey,
    val name: String,
    val summary: String,
    val version: String?,
    val state: RowState,
    val command: CommandInfo,
) {
    /** What the search looks through, lower cased once. */
    internal val searched: List<String> =
        (listOf(name, command.name, summary, key.plugin) + command.keywords).map { it.lowercase() }
}

/** One row per command, sorted by name ignoring case, then by plugin id. */
fun installedRows(plugins: List<PluginInfo>): List<PluginRow> =
    plugins
        .flatMap { plugin ->
            plugin.commands.map {
                PluginRow(RowKey(plugin.id, it.name), it.ui?.title ?: it.name, it.summary, plugin.version, RowState.Installed, it)
            }
        }.sortedWith(compareBy({ it.name.lowercase() }, { it.key.plugin }))

private val SPACE = Regex("\\s+")

/** The rows in which every word of [query] occurs, ignoring case; all of them for a blank one. */
fun List<PluginRow>.matching(query: String): List<PluginRow> {
    val words = query.lowercase().split(SPACE).filter { it.isNotEmpty() }
    return filter { row -> words.all { word -> row.searched.any { word in it } } }
}

/** What a new list means for the chosen command. */
sealed interface Kept {
    data class Same(
        val command: CommandInfo,
    ) : Kept

    data class Changed(
        val command: CommandInfo,
    ) : Kept

    data object Gone : Kept
}

/** The command is the same for its form while its inputs and `ui` section are. */
fun keep(
    plugin: String,
    command: CommandInfo,
    plugins: List<PluginInfo>,
): Kept {
    val now = plugins.firstOrNull { it.id == plugin }?.commands?.firstOrNull { it.name == command.name } ?: return Kept.Gone
    return if (now.inputs == command.inputs && now.ui == command.ui) Kept.Same(now) else Kept.Changed(now)
}
