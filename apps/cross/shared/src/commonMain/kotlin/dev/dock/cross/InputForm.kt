package dev.dock.cross

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** [Lines] is a list of strings, typed one per line; [Multiline] is one string over several lines. */
enum class FieldKind { Text, Number, Checkbox, Lines, Multiline, Slider, Choice, File }

/** One form field. [initial] is the declared default as text (`true`/`false` for a checkbox). */
data class Field(
    val name: String,
    val kind: FieldKind,
    val required: Boolean,
    val initial: String,
    val label: String = name,
    val help: String? = null,
    val group: String? = null,
    val min: Long? = null,
    val max: Long? = null,
    val step: Long = 1,
    val choices: List<String> = emptyList(),
    /** A [FieldKind.File] field that takes several files. */
    val many: Boolean = false,
    val accept: List<String> = emptyList(),
    /** Said under the field, apart from the manifest's [help]. */
    val note: String? = null,
)

/** The fields shown under one heading; [name] is null for those without a group. */
data class FieldGroup(
    val name: String?,
    val fields: List<Field>,
)

class InputError(
    val field: String,
    message: String,
) : IllegalArgumentException(message)

object InputForm {
    /** The most that the server takes for one run, over all file fields together. */
    private const val MAX_PICKED = 100
    private val INT = Regex("-?[0-9]+")
    private const val NO_PICKER = "Files are read from the server's in folder. To choose any file, start the server with --pick-files."

    /**
     * One field per input. A hint of [ui] wins over the input's type only where it fits, so every widget can work. With
     * [pick], which the server's welcome says, a text or list with the widget `file` is a file picker.
     */
    fun fields(
        inputs: List<InputInfo>,
        ui: CommandUi? = null,
        pick: Boolean = false,
    ): List<Field> = inputs.map { field(it, ui?.fields?.get(it.name), pick) }

    private fun field(
        i: InputInfo,
        hint: FieldUi?,
        pick: Boolean,
    ): Field {
        val default = (i.default as? JsonPrimitive)?.content
        val plain =
            when (i.type) {
                "int" -> Field(i.name, FieldKind.Number, i.required, default ?: "")
                "bool" -> Field(i.name, FieldKind.Checkbox, i.required, ((i.default as? JsonPrimitive)?.booleanOrNull ?: false).toString())
                "list" -> Field(i.name, FieldKind.Lines, i.required, "")
                else -> Field(i.name, FieldKind.Text, i.required, default ?: "")
            }
        if (hint == null) return plain
        val field = plain.copy(label = hint.label ?: i.name, help = hint.help, group = hint.group)
        if (hint.widget == "file" && (i.type == "string" || i.type == "list")) return filed(field, hint, i.type == "list", pick)
        return when (i.type) {
            "int" -> ranged(field, hint)
            "string" -> worded(field, hint)
            else -> field
        }
    }

    private fun filed(
        field: Field,
        hint: FieldUi,
        many: Boolean,
        pick: Boolean,
    ): Field =
        if (pick) {
            field.copy(kind = FieldKind.File, initial = "", many = many, accept = hint.accept.orEmpty())
        } else {
            field.copy(note = NO_PICKER)
        }

    /** Whether [path] may be picked for a field with [accept]: any path when it is empty. Case is ignored. */
    fun accepts(
        path: String,
        accept: List<String>,
    ): Boolean {
        val extension = path.substringAfterLast('/').substringAfterLast('.', "")
        return accept.isEmpty() || accept.any { it.equals(extension, ignoreCase = true) }
    }

    private fun ranged(
        field: Field,
        hint: FieldUi,
    ): Field {
        // a range that no value fits is no range
        val empty = hint.min != null && hint.max != null && hint.min >= hint.max
        val number = if (empty) field else field.copy(min = hint.min, max = hint.max)
        val min = number.min ?: return number
        val max = number.max ?: return number
        val start = field.initial.toLongOrNull() ?: return number
        if (hint.widget != "slider" || start !in min..max) return number
        return number.copy(kind = FieldKind.Slider, step = hint.step?.takeIf { it > 0 } ?: 1)
    }

    private fun worded(
        field: Field,
        hint: FieldUi,
    ): Field {
        if (hint.widget == "multiline") return field.copy(kind = FieldKind.Multiline)
        if (hint.widget != "choice") return field
        val choices = hint.choices.orEmpty().distinct()
        val fits = choices.isNotEmpty() && (field.initial.isEmpty() || field.initial in choices)
        return if (fits) field.copy(kind = FieldKind.Choice, choices = choices) else field
    }

    /** The ungrouped fields first, then the groups in the order they first appear. */
    fun groups(fields: List<Field>): List<FieldGroup> =
        fields
            .groupBy { it.group }
            .map { (name, grouped) -> FieldGroup(name, grouped) }
            .sortedBy { it.name != null }

    /**
     * What keeps the form's [values] and picked [files] from being sent, at most one message a field, in the order of the
     * inputs.
     */
    fun problems(
        inputs: List<InputInfo>,
        values: Map<String, String>,
        ui: CommandUi? = null,
        files: Map<String, List<String>> = emptyMap(),
        pick: Boolean = false,
    ): List<InputError> {
        var picked = 0
        return fields(inputs, ui, pick).mapNotNull { f ->
            val wrong =
                if (f.kind == FieldKind.File) {
                    val paths = files[f.name].orEmpty()
                    val before = picked
                    picked += paths.size
                    // said once, by the field that goes over
                    if (before <= MAX_PICKED && picked > MAX_PICKED) {
                        "brings the run over $MAX_PICKED files, the most that can be picked"
                    } else {
                        wrongFiles(f, paths)
                    }
                } else {
                    problem(f, values[f.name].orEmpty())
                }
            wrong?.let { InputError(f.name, "${f.label} $it") }
        }
    }

    private fun wrongFiles(
        f: Field,
        paths: List<String>,
    ): String? =
        when {
            paths.isEmpty() -> if (f.required) "is required" else null
            paths.all { accepts(it, f.accept) } -> null
            else -> "must be one of: ${f.accept.joinToString()}"
        }

    private fun problem(
        f: Field,
        raw: String,
    ): String? {
        if (f.kind == FieldKind.Checkbox) return null
        if (raw.isBlank()) return if (f.required) "is required" else null
        if (f.kind != FieldKind.Number && f.kind != FieldKind.Slider) return null
        val value = whole(raw) ?: return "must be a whole number"
        val low = f.min
        val high = f.max
        return when {
            (low == null || value >= low) && (high == null || value <= high) -> null
            low == null -> "must be at most $high"
            high == null -> "must be at least $low"
            else -> "must be from $low to $high"
        }
    }

    private fun whole(text: String): Long? = text.trim().takeIf { INT.matches(it) }?.toLongOrNull()

    private fun entries(text: String): List<JsonPrimitive> =
        text.lines().mapNotNull { line -> line.trim().takeIf { it.isNotEmpty() }?.let(::JsonPrimitive) }

    /**
     * The `inputs` object for `run` from the form's [values] (by field name). Blank optional values, and bools left at their declared default, are left out so the
     * server fills its defaults. Fails with the first of the [problems], whose message names the field. A file field is never
     * in it: its [files] go into the message's `picked`.
     */
    fun toJson(
        inputs: List<InputInfo>,
        values: Map<String, String>,
        ui: CommandUi? = null,
        files: Map<String, List<String>> = emptyMap(),
        pick: Boolean = false,
    ): Result<JsonObject> =
        runCatching {
            problems(inputs, values, ui, files, pick).firstOrNull()?.let { throw it }
            val picked = fields(inputs, ui, pick).filter { it.kind == FieldKind.File }.map { it.name }.toSet()
            buildJsonObject {
                for (i in inputs.filterNot { it.name in picked }) {
                    val raw = values[i.name].orEmpty()
                    if (i.type == "bool") {
                        val value = raw == "true"
                        val declared = (i.default as? JsonPrimitive)?.booleanOrNull
                        if (value != declared) put(i.name, value)
                        continue
                    }
                    if (raw.isBlank()) continue
                    when (i.type) {
                        "int" -> put(i.name, whole(raw))
                        "list" -> put(i.name, JsonArray(entries(raw)))
                        else -> put(i.name, raw)
                    }
                }
            }
        }
}
