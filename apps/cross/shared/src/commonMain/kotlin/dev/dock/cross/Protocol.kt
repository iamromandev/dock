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
import kotlinx.serialization.json.intOrNull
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
        /** The server installs, updates, approves and removes plugins: it was started with `--allow-install`. */
        val allowInstall: Boolean = false,
    ) : ServerFrame

    /** A change of the installed plugins was made; [version] is the installed one, null after a removal. */
    data class Changed(
        val id: String,
        val plugin: String,
        val version: String?,
    ) : ServerFrame

    data class Plugins(
        val id: String?,
        val plugins: List<PluginInfo>,
        /** The catalog's plugins that are not installed; empty when the list did not ask for them. */
        val available: List<AvailablePlugin> = emptyList(),
        /** The ids of all installed plugins, also of those that do not load; null when the server does not say. */
        val installed: Set<String>? = null,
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
    /** The ids of the other plugins that a run of it starts. */
    val needs: List<String> = emptyList(),
    val program: ProgramInfo? = null,
    /** Null when there is no newer version, or the list did not ask for the catalog. */
    val update: UpdateInfo? = null,
    /** The catalog holds the plugin, in whatever version. */
    val inCatalog: Boolean = false,
    /** The list screen; null for a plugin that is drawn as a form. */
    val app: AppSpec? = null,
)

/** A plugin's own program, which dock starts on the server's machine; [approved] once the user allowed it. */
data class ProgramInfo(
    val command: String,
    val port: Int,
    val approved: Boolean = false,
)

/** A newer version in the catalog: [adds] are its new grants, [program] is there while it still needs a yes. */
data class UpdateInfo(
    val version: String,
    val adds: List<String>,
    val program: ProgramInfo?,
    val several: Boolean,
    /** The ids of the other plugins that a run of the new version starts. */
    val needs: List<String> = emptyList(),
)

/** A catalog plugin that is not installed. With [several] it cannot be installed by its id. */
data class AvailablePlugin(
    val id: String,
    val version: String,
    val description: String,
    val grants: List<String>,
    val needs: List<String>,
    val program: ProgramInfo?,
    val several: Boolean,
    val commands: List<CommandInfo>,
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
                "welcome" -> ServerFrame.Welcome(o.int("version"), o.str("server"), o.isTrue("pick_files"), o.isTrue("allow_install"))
                "plugins" -> plugins(o)
                "ui" -> ServerFrame.Ui(o.str("run"), o.str("method"), o.obj("params"))
                "ask" -> ServerFrame.Ask(o.str("run"), o.int("ask"), o.str("method"), o.obj("params"))
                "done" -> done(o)
                "changed" -> ServerFrame.Changed(o.str("id"), o.str("plugin"), o.text("version"))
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

    private fun plugins(o: JsonObject) =
        ServerFrame.Plugins(
            o.strOrNull("id"),
            o.array("plugins").map { plugin(it.jsonObject) },
            (o["available"] as? JsonArray).orEmpty().mapNotNull(::available),
            strings(o["installed"])?.toSet(),
        )

    /**
     * `version`, `description`, `keywords` and what the catalog adds are read leniently: an old server sends none of
     * them.
     */
    private fun plugin(o: JsonObject): PluginInfo {
        val commands = o.array("commands").map { command(it.jsonObject) }
        return PluginInfo(
            o.str("id"),
            commands,
            o.text("version"),
            o.text("description").orEmpty(),
            strings(o["needs"]).orEmpty(),
            program(o["program"]),
            update(o["update"]),
            o.isTrue("in_catalog"),
            AppSpec.parse(o["app"])?.takeIf { app -> commands.any { it.name == app.command } },
        )
    }

    /** The whole entry or nothing: with a part of its grants or program the user would be shown less than is asked for. */
    private fun available(e: JsonElement): AvailablePlugin? {
        val o = e as? JsonObject ?: return null
        val program = program(o["program"])
        if (program == null && o.has("program")) return null
        return AvailablePlugin(
            o.text("id") ?: return null,
            o.text("version") ?: return null,
            o.text("description").orEmpty(),
            strings(o["grants"]) ?: return null,
            strings(o["needs"]).orEmpty(),
            program,
            o.isTrue("several"),
            (o["commands"] as? JsonArray ?: return null).mapNotNull(::offered),
        )
    }

    /** Whole or nothing, as [available]. */
    private fun update(e: JsonElement?): UpdateInfo? {
        val o = e as? JsonObject ?: return null
        val program = program(o["program"])
        if (program == null && o.has("program")) return null
        return UpdateInfo(
            o.text("version") ?: return null,
            strings(o["adds"]) ?: return null,
            program,
            o.isTrue("several"),
            strings(o["needs"]).orEmpty(),
        )
    }

    private fun program(e: JsonElement?): ProgramInfo? {
        val o = e as? JsonObject ?: return null
        val port = (o["port"] as? JsonPrimitive)?.takeUnless { it.isString }?.intOrNull ?: return null
        return ProgramInfo(o.text("command") ?: return null, port, o.isTrue("approved"))
    }

    /** A command of a plugin that is not installed: it has no form, only a title for its row. */
    private fun offered(e: JsonElement): CommandInfo? {
        val o = e as? JsonObject ?: return null
        val keywords = (o["keywords"] as? JsonArray).orEmpty().mapNotNull { it.text() }
        val title = o.text("title")?.let { CommandUi(title = it) }
        return CommandInfo(o.text("name") ?: return null, o.text("summary").orEmpty(), null, title, keywords)
    }

    /** A list that holds only strings, else null. */
    private fun strings(e: JsonElement?): List<String>? {
        val all = e as? JsonArray ?: return null
        val good = all.mapNotNull { (it as? JsonPrimitive)?.takeIf(JsonPrimitive::isString)?.content }
        return good.takeIf { it.size == all.size }
    }

    private fun JsonObject.has(key: String): Boolean = get(key).let { it != null && it !is JsonNull }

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

    fun list(
        id: String,
        catalog: Boolean = false,
    ): String =
        buildJsonObject {
            put("type", "list")
            put("id", id)
            if (catalog) put("catalog", true)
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

    /** [program] only when the user allowed it. */
    fun install(
        id: String,
        plugin: String,
        version: String,
        grants: List<String>,
        program: ProgramInfo?,
    ): String =
        buildJsonObject {
            put("type", "install")
            put("id", id)
            put("plugin", plugin)
            put("version", version)
            put("grants", JsonArray(grants.map(::JsonPrimitive)))
            if (program != null) put("program", wire(program))
        }.toString()

    fun approve(
        id: String,
        plugin: String,
        program: ProgramInfo,
    ): String =
        buildJsonObject {
            put("type", "approve")
            put("id", id)
            put("plugin", plugin)
            put("program", wire(program))
        }.toString()

    fun remove(
        id: String,
        plugin: String,
    ): String =
        buildJsonObject {
            put("type", "remove")
            put("id", id)
            put("plugin", plugin)
        }.toString()

    private fun wire(program: ProgramInfo) =
        buildJsonObject {
            put("command", program.command)
            put("port", program.port)
        }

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
