package dev.dock.cross

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** [Lines] is a list of strings, typed one per line; [Multiline] is one string over several lines. */
enum class FieldKind { Text, Number, Checkbox, Lines, Multiline, Slider, Choice }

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
    private val INT = Regex("-?[0-9]+")

    /** One field per input. A hint of [ui] wins over the input's type only where it fits, so every widget can work. */
    fun fields(
        inputs: List<InputInfo>,
        ui: CommandUi? = null,
    ): List<Field> = inputs.map { field(it, ui?.fields?.get(it.name)) }

    private fun field(
        i: InputInfo,
        hint: FieldUi?,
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
        return when (i.type) {
            "int" -> ranged(field, hint)
            "string" -> worded(field, hint)
            else -> field
        }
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

    /** What keeps the form's [values] from being sent, at most one message a field, in the order of the inputs. */
    fun problems(
        inputs: List<InputInfo>,
        values: Map<String, String>,
        ui: CommandUi? = null,
    ): List<InputError> =
        fields(inputs, ui).mapNotNull { f ->
            problem(f, values[f.name].orEmpty())?.let { InputError(f.name, "${f.label} $it") }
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
     * server fills its defaults. Fails with the first of the [problems], whose message names the field.
     */
    fun toJson(
        inputs: List<InputInfo>,
        values: Map<String, String>,
        ui: CommandUi? = null,
    ): Result<JsonObject> =
        runCatching {
            problems(inputs, values, ui).firstOrNull()?.let { throw it }
            buildJsonObject {
                for (i in inputs) {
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
