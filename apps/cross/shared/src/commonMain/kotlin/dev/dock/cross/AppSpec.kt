package dev.dock.cross

import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * The list screen that a plugin declares in `[app]`, as the server sends it after checking it. A run is written as inputs
 * of [command]; its texts may hold `{names}`, which [fillRun] replaces.
 */
data class AppSpec(
    val title: String,
    val command: String,
    /** Table id -> its column names. */
    val tables: Map<String, List<String>>,
    val start: JsonObject?,
    val search: SearchSpec?,
    /** By name, in the order of the manifest. */
    val filters: Map<String, FilterSpec>,
    val tabs: List<TabSpec>,
    val status: StatusSpec?,
) {
    companion object {
        /** The whole section or null: a screen with a part missing would mislead, and the form can do everything. */
        fun parse(e: JsonElement?): AppSpec? =
            try {
                e?.let { app(it.jsonObject) }
            } catch (_: IllegalArgumentException) {
                null
            } catch (_: NoSuchElementException) {
                null
            }
    }
}

data class SearchSpec(
    val label: String,
    val run: JsonObject,
)

data class FilterSpec(
    val label: String,
    val suggest: SuggestSpec?,
)

data class SuggestSpec(
    val table: String,
    val column: String,
    val run: JsonObject,
)

data class TabSpec(
    val title: String,
    val table: String,
    val line: String,
    val detail: String?,
    val hint: String?,
    val empty: String?,
    val openRun: JsonObject?,
    val click: RowAction?,
    /** The buttons of each row. */
    val buttons: List<RowButton>,
    /** The buttons for the whole list. */
    val actions: List<RunButton>,
)

data class StatusSpec(
    val table: String,
    val line: String,
    val empty: String,
    val button: RunButton?,
)

sealed interface RowAction {
    data class Run(
        val inputs: JsonObject,
    ) : RowAction

    data class Open(
        val column: String,
    ) : RowAction
}

data class RowButton(
    val label: String,
    val action: RowAction,
)

data class RunButton(
    val label: String,
    val run: RowAction.Run,
)

sealed interface Filled {
    data class Ready(
        val inputs: JsonObject,
    ) : Filled

    /** A required input would be left out, or a name has no value. */
    data object Missing : Filled

    data class NotANumber(
        val input: String,
    ) : Filled
}

private val PLACEHOLDER = Regex("""\{([^{}]+)\}""")
private val INT = Regex("-?[0-9]+")

/** [template] with each `{name}` replaced by its value, in one pass; null when a name has no value. */
fun fill(
    template: String,
    values: Map<String, String>,
): String? {
    var unknown = false
    val filled =
        PLACEHOLDER.replace(template) { match ->
            values[match.groupValues[1]] ?: "".also { unknown = true }
        }
    return filled.takeUnless { unknown }
}

/** The inputs of one run. With [drop], an input whose text would be empty is left out. */
fun fillRun(
    run: JsonObject,
    values: Map<String, String>,
    command: CommandInfo,
    drop: Boolean,
): Filled {
    val declared = command.inputs.orEmpty().associateBy { it.name }
    val inputs = mutableMapOf<String, JsonElement>()
    for ((name, value) in run) {
        val template = (value as? JsonPrimitive)?.takeIf { it.isString }?.content
        if (template == null) {
            inputs[name] = value
            continue
        }
        val text = fill(template, values) ?: return Filled.Missing
        if (drop && text.isBlank()) {
            if (declared[name]?.required == true) return Filled.Missing
            continue
        }
        inputs[name] =
            if (declared[name]?.type == "int") {
                val number = text.trim().takeIf(INT::matches)?.toLongOrNull() ?: return Filled.NotANumber(name)
                JsonPrimitive(number)
            } else {
                JsonPrimitive(text)
            }
    }
    return Filled.Ready(JsonObject(inputs))
}

/** Throws [IllegalArgumentException] or [NoSuchElementException] for any part that does not fit. */
private fun app(o: JsonObject): AppSpec {
    require(o.string("screen") == "list")
    val tables = o.obj("tables").mapValues { (_, columns) -> columns.jsonArray.map { it.string() } }

    fun table(holder: JsonObject): String = holder.string("table").also { require(it in tables) }

    fun action(
        holder: JsonObject,
        table: String,
    ): RowAction =
        if ("open" in holder) {
            RowAction.Open(holder.string("open").also { require(it in tables.getValue(table)) })
        } else {
            RowAction.Run(holder.obj("run"))
        }

    fun button(holder: JsonObject) = RunButton(holder.string("label"), RowAction.Run(holder.obj("run")))

    fun filter(o: JsonObject): FilterSpec {
        val suggest =
            o.optional("suggest")?.jsonObject?.let { s ->
                val table = table(s)
                val column = s.string("column").also { require(it in tables.getValue(table)) }
                SuggestSpec(table, column, s.obj("run"))
            }
        return FilterSpec(o.string("label"), suggest)
    }

    fun tab(t: JsonObject): TabSpec {
        val table = table(t)
        return TabSpec(
            t.string("title"),
            table,
            t.string("line"),
            t.optional("detail")?.string(),
            t.optional("hint")?.string(),
            t.optional("empty")?.string(),
            t.optional("open_run")?.jsonObject,
            t.optional("click")?.let { action(it.jsonObject, table) },
            t.list("buttons").map { RowButton(it.string("label"), action(it, table)) },
            t.list("actions").map(::button),
        )
    }

    val search = o.optional("search")?.jsonObject?.let { SearchSpec(it.string("label"), it.obj("run")) }
    val status =
        o.optional("status")?.jsonObject?.let {
            StatusSpec(table(it), it.string("line"), it.string("empty"), it.optional("button")?.let { b -> button(b.jsonObject) })
        }
    return AppSpec(
        o.string("title"),
        o.string("command"),
        tables,
        o.optional("start")?.jsonObject,
        search,
        o
            .optional("filters")
            ?.jsonObject
            .orEmpty()
            .mapValues { filter(it.value.jsonObject) },
        o.list("tabs").map(::tab).also { require(it.isNotEmpty()) },
        status,
    )
}

private fun JsonElement.string(): String = jsonPrimitive.also { require(it.isString) }.content

private fun JsonObject.string(key: String): String = getValue(key).string()

private fun JsonObject.obj(key: String): JsonObject = getValue(key).jsonObject

private fun JsonObject.optional(key: String): JsonElement? = get(key)?.takeIf { it !is JsonNull }

/** The objects under [key]; none when it is absent. */
private fun JsonObject.list(key: String): List<JsonObject> = optional(key)?.jsonArray?.map { it.jsonObject }.orEmpty()
