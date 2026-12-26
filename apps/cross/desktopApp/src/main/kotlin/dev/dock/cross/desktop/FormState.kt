package dev.dock.cross.desktop

import dev.dock.cross.CommandInfo
import dev.dock.cross.Field
import dev.dock.cross.FieldKind
import dev.dock.cross.InputError
import dev.dock.cross.InputForm
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject

/** The form for one command: [fields] from its declared inputs, or a raw JSON box when it declares none. */
data class FormState(
    val fields: List<Field>?,
    val values: Map<String, String>,
    val raw: String,
    /** The full paths of the chosen files, by input name. */
    val files: Map<String, List<String>> = emptyMap(),
) {
    val isRaw: Boolean get() = fields == null

    fun with(
        name: String,
        value: String,
    ): FormState = copy(values = values + (name to value))

    fun withRaw(text: String): FormState = copy(raw = text)

    /** The server picks files: only then has [InputForm.fields] made a file field. */
    private val pick: Boolean get() = fields.orEmpty().any { it.kind == FieldKind.File }

    /** A new choice for a file field: added to those of a list, each path once, else in place of the one there was. */
    fun addFiles(
        name: String,
        chosen: List<String>,
    ): FormState {
        val field = fields?.firstOrNull { it.name == name }
        if (field == null || chosen.isEmpty()) return this
        val now = if (field.many) (files[name].orEmpty() + chosen).distinct() else chosen.take(1)
        return copy(files = files + (name to now))
    }

    fun removeFile(
        name: String,
        path: String,
    ): FormState = copy(files = files + (name to files[name].orEmpty() - path))

    /** The `picked` for `run`. */
    fun picked(): Map<String, List<String>> = files.filterValues { it.isNotEmpty() }

    /** What keeps the values from being sent; a raw box is only checked by [build]. */
    fun problems(command: CommandInfo): List<InputError> =
        command.inputs?.let { InputForm.problems(it, values, command.ui, files, pick) }.orEmpty()

    /** The `inputs` for `run`: null (send none) for a blank raw box; a failure carries the message to show. */
    fun build(command: CommandInfo): Result<JsonObject?> {
        val inputs = command.inputs
        if (inputs != null) return InputForm.toJson(inputs, values, command.ui, files, pick)
        if (raw.isBlank()) return Result.success(null)
        return runCatching { Json.parseToJsonElement(raw) }
            .fold(
                { if (it is JsonObject) Result.success(it) else Result.failure(IllegalArgumentException("inputs must be a JSON object")) },
                { Result.failure(IllegalArgumentException("invalid JSON: ${it.message?.lineSequence()?.firstOrNull().orEmpty()}")) },
            )
    }

    companion object {
        fun initial(
            command: CommandInfo,
            pick: Boolean = false,
        ): FormState {
            val fields = command.inputs?.let { InputForm.fields(it, command.ui, pick) }
            return FormState(fields, fields.orEmpty().associate { it.name to it.initial }, "")
        }
    }
}
