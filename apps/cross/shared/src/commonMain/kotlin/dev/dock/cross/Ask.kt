package dev.dock.cross

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/** Ten days, in seconds: the most that the server passes on. */
private const val MAX_ELAPSED = 864_000.0

/** What the plugin is asking, parsed from an `ask` frame's `method` and `params`. */
sealed interface AskInfo {
    /** `prompt_user`: one line of text is the answer; `y` or `n` for a yes or no question ([confirm]). */
    data class Prompt(
        val text: String,
        val confirm: Boolean = false,
        /** Set for a question that one button answers, with an empty text. */
        val button: ButtonAsk? = null,
    ) : AskInfo

    /** `form`: one value per field. */
    data class Form(
        val title: String?,
        val fields: List<FormField>,
    ) : AskInfo {
        /** True when a field has a type this client does not know; the UI should answer [AskAnswer.eof] for such a form. */
        val hasUnknown: Boolean get() = fields.any { it is FormField.Unknown }
    }

    /** `pick`: any number of [rows] is the answer. */
    data class Pick(
        val title: String?,
        val columns: List<String>,
        val rows: List<PickRow>,
    ) : AskInfo

    /** An unknown method or params that do not fit; the UI answers [AskAnswer.eof]. */
    data class Raw(
        val method: String,
        val params: JsonObject,
    ) : AskInfo

    companion object {
        fun parse(
            method: String,
            params: JsonObject,
        ): AskInfo =
            when (method) {
                "prompt_user" -> prompt(params) ?: Raw(method, params)
                "form" -> form(params) ?: Raw(method, params)
                "pick" -> pick(params) ?: Raw(method, params)
                else -> Raw(method, params)
            }

        private fun prompt(p: JsonObject): Prompt? {
            val text = p.text("prompt") ?: return null
            val kind = p.text("kind")
            return Prompt(text, kind == "confirm", if (kind == "button") button(p) else null)
        }

        /** Null, which leaves a plain question, when the label or the seconds do not fit; a wrong text is left out. */
        private fun button(p: JsonObject): ButtonAsk? {
            val label = p.text("label")?.takeIf { it.isNotBlank() } ?: return null
            val elapsed =
                p.value("elapsed")?.let { e ->
                    val number = (e as? JsonPrimitive)?.takeUnless { it.isString }?.doubleOrNull
                    number?.takeIf { it >= 0 && it <= MAX_ELAPSED } ?: return null
                }
            return ButtonAsk(label, p.text("message"), elapsed, p.text("cancel"))
        }

        private fun form(p: JsonObject): Form? {
            val fields = (p["fields"] as? JsonArray) ?: return null
            val parsed = fields.map { f -> (f as? JsonObject)?.let { field(it) } ?: return null }
            return Form(p.text("title")?.takeIf { it.isNotEmpty() }, parsed)
        }

        private fun pick(p: JsonObject): Pick? {
            val columns = strings(p["columns"])?.takeIf { it.isNotEmpty() } ?: return null
            val rows = (p["rows"] as? JsonArray) ?: return null
            val parsed = rows.map { r -> (r as? JsonObject)?.let { row(it, columns.size) } ?: return null }
            if (parsed.distinctBy { it.key }.size != parsed.size) return null
            return Pick(p.text("title")?.takeIf { it.isNotEmpty() }, columns, parsed)
        }

        private fun row(
            r: JsonObject,
            width: Int,
        ): PickRow? {
            val key = r.text("key") ?: return null
            val cells = strings(r["cells"])?.takeIf { it.size == width } ?: return null
            val size = r.value("size")?.let { (it as? JsonPrimitive)?.takeIf { p -> !p.isString }?.longOrNull ?: return null }
            val ticked = r.value("ticked")?.let { (it as? JsonPrimitive)?.takeIf { p -> !p.isString }?.booleanOrNull ?: return null }
            // a reason that cannot be read must not leave a row that can be ticked
            val group = r.value("group")?.let { r.text("group") ?: return null }
            val blocked = r.value("blocked")?.let { r.text("blocked") ?: return null }
            return PickRow(key, cells, group?.takeIf { it.isNotEmpty() }, size, ticked ?: false, blocked?.takeIf { it.isNotEmpty() })
        }

        private fun strings(e: JsonElement?): List<String>? =
            (e as? JsonArray)?.map { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content ?: return null }

        /** The value under [key], with a JSON null counted as absent. */
        private fun JsonObject.value(key: String): JsonElement? = this[key]?.takeIf { it !is JsonNull }

        private fun field(f: JsonObject): FormField? {
            val name = f.text("name") ?: return null
            val label = f.text("label") ?: name
            val default = f["default"]
            return when (f.text("type")) {
                "text" -> {
                    FormField.Text(name, label, f.text("default"), (f["secret"] as? JsonPrimitive)?.booleanOrNull ?: false)
                }

                "confirm" -> {
                    FormField.Confirm(name, label, (default as? JsonPrimitive)?.booleanOrNull)
                }

                "choice" -> {
                    val choices =
                        (f["choices"] as? JsonArray)?.map {
                            (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content
                                ?: return null
                        }
                    if (choices == null) null else FormField.Choice(name, label, choices, f.text("default"))
                }

                else -> {
                    FormField.Unknown(name, f)
                }
            }
        }

        private fun JsonObject.text(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content
    }
}

/**
 * A question of the kind `button`. [message] is shown in place of the prompt, [elapsed] are the seconds that have already
 * passed, and [cancel] says what Cancel does.
 */
data class ButtonAsk(
    val label: String,
    val message: String? = null,
    val elapsed: Double? = null,
    val cancel: String? = null,
)

/** One row of a [AskInfo.Pick]; [size] is in bytes, and a row with a [blocked] reason cannot be chosen. */
data class PickRow(
    val key: String,
    val cells: List<String>,
    val group: String?,
    val size: Long?,
    val ticked: Boolean,
    val blocked: String?,
)

sealed interface FormField {
    val name: String

    data class Text(
        override val name: String,
        val label: String,
        val default: String?,
        val secret: Boolean,
    ) : FormField

    data class Confirm(
        override val name: String,
        val label: String,
        val default: Boolean?,
    ) : FormField

    data class Choice(
        override val name: String,
        val label: String,
        val choices: List<String>,
        val default: String?,
    ) : FormField

    /** A field type this client does not know, kept as sent. */
    data class Unknown(
        override val name: String,
        val raw: JsonObject,
    ) : FormField
}

/** The `result` objects an `answer` carries, in the shapes protocol/PROTOCOL.md defines for the host. */
object AskAnswer {
    fun prompt(text: String): JsonObject = buildJsonObject { put("text", text) }

    /** [values] by field name: a string for text and choice, a boolean for confirm. */
    fun form(values: Map<String, JsonElement>): JsonObject = buildJsonObject { put("values", JsonObject(values)) }

    /** Input has ended (or the UI cannot answer): the plugin sees `{"eof": true}`. */
    fun eof(): JsonObject = buildJsonObject { put("eof", true) }
}

/** The rows chosen from a `pick`; an empty [keys] is a valid choice, not end of input. */
fun AskAnswer.pick(keys: List<String>): JsonObject = buildJsonObject { put("keys", JsonArray(keys.map { JsonPrimitive(it) })) }
