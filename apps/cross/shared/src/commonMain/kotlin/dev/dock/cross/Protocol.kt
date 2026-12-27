package dev.dock.cross

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

sealed interface ServerFrame {
    data class Welcome(
        val version: Int,
        val server: String,
        /** The server lets a run read files picked anywhere: it was started with `--pick-files`. */
        val pickFiles: Boolean = false,
    ) : ServerFrame

    data class Plugins(
        val id: String?,
        val plugins: List<PluginInfo>,
    ) : ServerFrame

    data class Ui(
        val run: String,
        val method: String,
        val params: JsonObject,
    ) : ServerFrame

    data class Ask(
        val run: String,
        val ask: Int,
        val method: String,
        val params: JsonObject,
    ) : ServerFrame

    data class Done(
        val run: String,
        val code: Int,
        val error: String?,
        val files: List<ResultFile> = emptyList(),
        val more: Boolean = false,
    ) : ServerFrame

    data class Error(
        val id: String?,
        val code: String,
        val message: String,
    ) : ServerFrame

    data class Unknown(
        val raw: String,
    ) : ServerFrame
}

/** A file a run made: its absolute [path] on the server's machine, which is this one, and its [size] in bytes. */
data class ResultFile(
    val path: String,
    val size: Long,
) {
    val name: String get() = path.substring(path.lastIndexOfAny(charArrayOf('/', '\\')) + 1)
}

data class PluginInfo(
    val id: String,
    val commands: List<CommandInfo>,
    /** Null when the server does not say. */
    val version: String? = null,
    val description: String = "",
)

/** `inputs` is null when the command declares none (it takes whatever it is given); empty means it takes none. */
data class CommandInfo(
    val name: String,
    val summary: String,
    val inputs: List<InputInfo>?,
    val ui: CommandUi? = null,
    /** Extra words the search matches. */
    val keywords: List<String> = emptyList(),
)

/** How the manifest asks for a command's form to be drawn; [fields] is by input name. Every part is optional. */
data class CommandUi(
    val title: String? = null,
    val submit: String? = null,
    val fields: Map<String, FieldUi> = emptyMap(),
)

data class FieldUi(
    val label: String? = null,
    val help: String? = null,
    val group: String? = null,
    val widget: String? = null,
    val min: Long? = null,
    val max: Long? = null,
    val step: Long? = null,
    val choices: List<String>? = null,
    /** The extensions, without a dot, that a file of the widget `file` may have. */
    val accept: List<String>? = null,
)

data class InputInfo(
    val name: String,
    val type: String,
    val required: Boolean,
    val default: JsonElement?,
)

object Protocol {
    const val VERSION = 2
    private val EXTENSION = Regex("[A-Za-z0-9]{1,10}")

    /** The frame in [text]; anything malformed or of an unknown type is [ServerFrame.Unknown]. Never throws. */
    fun decode(text: String): ServerFrame =
        try {
            val o = Json.parseToJsonElement(text).jsonObject
            when (o.str("type")) {
                "welcome" -> ServerFrame.Welcome(o.int("version"), o.str("server"), o.isTrue("pick_files"))
                "plugins" -> ServerFrame.Plugins(o.strOrNull("id"), o.array("plugins").map { plugin(it.jsonObject) })
                "ui" -> ServerFrame.Ui(o.str("run"), o.str("method"), o.obj("params"))
                "ask" -> ServerFrame.Ask(o.str("run"), o.int("ask"), o.str("method"), o.obj("params"))
                "done" -> done(o)
                "error" -> ServerFrame.Error(o.strOrNull("id"), o.str("code"), o.str("message"))
                else -> ServerFrame.Unknown(text)
            }
        } catch (_: Exception) {
            ServerFrame.Unknown(text)
        }

    /** `files` and `more` are read leniently: a `done` that is not understood would leave the run open for good. */
    private fun done(o: JsonObject) =
        ServerFrame.Done(
            o.str("run"),
            o.int("code"),
            o.strOrNull("error"),
            (o["files"] as? JsonArray).orEmpty().mapNotNull(::resultFile),
            o.isTrue("more"),
        )

    /** Only the JSON `true` is true: not the text, not a number. */
    private fun JsonObject.isTrue(key: String): Boolean = (get(key) as? JsonPrimitive)?.takeUnless { it.isString }?.booleanOrNull == true

    private fun resultFile(e: JsonElement): ResultFile? {
        val o = e as? JsonObject ?: return null
        val path = (o["path"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return null
        val size = (o["size"] as? JsonPrimitive)?.takeUnless { it.isString }?.longOrNull ?: return null
        return ResultFile(path, size)
    }

    /** `version`, `description` and `keywords` are read leniently: an old server sends none of them. */
    private fun plugin(o: JsonObject) =
        PluginInfo(
            o.str("id"),
            o.array("commands").map { command(it.jsonObject) },
            o.text("version"),
            o.text("description").orEmpty(),
        )

    private fun command(o: JsonObject): CommandInfo {
        val inputs = o["inputs"]?.takeIf { it !is JsonNull }?.jsonArray?.map { input(it.jsonObject) }
        val keywords = (o["keywords"] as? JsonArray).orEmpty().mapNotNull { it.text() }
        return CommandInfo(o.str("name"), o.strOrNull("summary") ?: "", inputs, ui(o["ui"]), keywords)
    }

    /** `ui` is read leniently: a wrong part is dropped, so that one manifest never costs the whole plugin list. */
    private fun ui(e: JsonElement?): CommandUi? {
        val o = e as? JsonObject ?: return null
        val fields =
            (o["fields"] as? JsonObject)
                .orEmpty()
                .entries
                .mapNotNull { (name, field) -> (field as? JsonObject)?.let { name to fieldUi(it) } }
                .toMap()
        return CommandUi(o.text("title"), o.text("submit"), fields)
    }

    private fun fieldUi(o: JsonObject) =
        FieldUi(
            o.text("label"),
            o.text("help"),
            o.text("group"),
            o.text("widget"),
            o.long("min"),
            o.long("max"),
            o.long("step"),
            (o["choices"] as? JsonArray)?.let { all -> all.mapNotNull { it.text() }.takeIf { it.size == all.size } },
            accept(o["accept"]),
        )

    /** The whole list or nothing: a part of it would refuse files that the plugin takes. */
    private fun accept(e: JsonElement?): List<String>? {
        val all = e as? JsonArray ?: return null
        val good = all.mapNotNull { it.text()?.takeIf(EXTENSION::matches) }
        return good.takeIf { it.isNotEmpty() && it.size == all.size }
    }

    /** A string that is not blank, else null. */
    private fun JsonElement.text(): String? = (this as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.isNotBlank() }

    private fun JsonObject.text(key: String): String? = get(key)?.text()

    private fun JsonObject.long(key: String): Long? = (get(key) as? JsonPrimitive)?.takeUnless { it.isString }?.longOrNull

    private fun input(o: JsonObject) =
        InputInfo(
            o.str("name"),
            o.str("type"),
            o["required"]?.jsonPrimitive?.boolean ?: false,
            o["default"]?.takeIf { it !is JsonNull },
        )

    private fun JsonObject.str(key: String): String = getValue(key).jsonPrimitive.also { require(it.isString) }.content

    private fun JsonObject.strOrNull(key: String): String? = get(key)?.jsonPrimitive?.contentOrNull

    private fun JsonObject.int(key: String): Int = getValue(key).jsonPrimitive.int

    private fun JsonObject.obj(key: String): JsonObject = getValue(key).jsonObject

    private fun JsonObject.array(key: String) = getValue(key).jsonArray
}

/** The client's messages as JSON text, in the shapes docs/SERVER_PROTOCOL.md defines (apps/server). */
object ClientFrame {
    fun hello(token: String): String =
        buildJsonObject {
            put("type", "hello")
            put("version", Protocol.VERSION)
            put("token", token)
        }.toString()

    fun list(id: String): String =
        buildJsonObject {
            put("type", "list")
            put("id", id)
        }.toString()

    fun run(
        id: String,
        plugin: String,
        command: String,
        inputs: JsonObject?,
        picked: Map<String, List<String>> = emptyMap(),
    ): String =
        buildJsonObject {
            put("type", "run")
            put("id", id)
            put("plugin", plugin)
            put("command", command)
            if (inputs != null) put("inputs", inputs)
            if (picked.isNotEmpty()) {
                put("picked", JsonObject(picked.mapValues { (_, paths) -> JsonArray(paths.map(::JsonPrimitive)) }))
            }
        }.toString()

    fun answer(
        ask: Int,
        result: JsonObject,
    ): String =
        buildJsonObject {
            put("type", "answer")
            put("ask", ask)
            put("result", result)
        }.toString()

    fun cancel(run: String): String =
        buildJsonObject {
            put("type", "cancel")
            put("run", run)
        }.toString()
}
