package dev.dock.cross

data class RowKey(
    val plugin: String,
    val command: String,
)

enum class RowState(
    val words: String,
) {
    Installed("installed"),
    UpdateAvailable("update available"),
    NotInstalled("not installed"),
}

/** One command in the list. [name] is the title of its form where it has one, else the command's name. */
data class PluginRow(
    val key: RowKey,
    val name: String,
    val summary: String,
    val version: String?,
    val state: RowState,
    /** Null for an installed plugin that no longer loads, which has an update only. */
    val command: CommandInfo?,
    /** The newer version that the catalog has. */
    val update: String? = null,
) {
    /** What the search looks through, lower cased once. */
    internal val searched: List<String> =
        (listOfNotNull(name, command?.name, summary, key.plugin) + command?.keywords.orEmpty()).map { it.lowercase() }
}

/**
 * One row per command, sorted by name ignoring case, then by plugin id. A plugin that no longer loads has no commands:
 * when it has an update it gets one row under its id.
 */
fun installedRows(plugins: List<PluginInfo>): List<PluginRow> =
    plugins
        .flatMap { plugin ->
            val update = plugin.update?.version
            val state = if (update == null) RowState.Installed else RowState.UpdateAvailable
            if (plugin.commands.isEmpty() && update != null) {
                val key = RowKey(plugin.id, "") // no command has an empty name
                listOf(PluginRow(key, plugin.id, "It no longer loads.", plugin.version, state, null, update))
            } else {
                plugin.commands.map { command ->
                    row(plugin.id, command, plugin.version, state, update, plugin.app?.takeIf { it.command == command.name }?.title)
                }
            }
        }.sorted()

/** The rows of the plugins that are not installed, sorted as [installedRows]. */
fun availableRows(available: List<AvailablePlugin>): List<PluginRow> =
    available
        .flatMap { plugin -> plugin.commands.map { row(plugin.id, it, plugin.version, RowState.NotInstalled, null) } }
        .sorted()

private fun row(
    plugin: String,
    command: CommandInfo,
    version: String?,
    state: RowState,
    update: String?,
    title: String? = null,
): PluginRow {
    val name = title ?: command.ui?.title ?: command.name
    return PluginRow(RowKey(plugin, command.name), name, command.summary, version, state, command, update)
}

private fun List<PluginRow>.sorted(): List<PluginRow> = sortedWith(compareBy({ it.name.lowercase() }, { it.key.plugin }))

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
