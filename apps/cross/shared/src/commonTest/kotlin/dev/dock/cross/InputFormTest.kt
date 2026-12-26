package dev.dock.cross

import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class InputFormTest {
    private val exitcode = listOf(InputInfo("code", "int", true, null))
    private val fetch =
        listOf(
            InputInfo("url", "string", true, null),
            InputInfo("retries", "int", false, JsonPrimitive(3)),
            InputInfo("quiet", "bool", false, null),
            InputInfo("output", "string", false, null),
        )

    // AC5. Bug caught: the probe's required int `code` renders as a text or optional field.
    @Test
    fun requiredIntIsARequiredNumberField() {
        assertEquals(listOf(Field("code", FieldKind.Number, true, "")), InputForm.fields(exitcode))
    }

    // Bug caught: types map to the wrong widget, or declared defaults are not pre-filled.
    @Test
    fun typesMapToWidgetsAndDefaultsAreFilled() {
        assertEquals(
            listOf(
                Field("url", FieldKind.Text, true, ""),
                Field("retries", FieldKind.Number, false, "3"),
                Field("quiet", FieldKind.Checkbox, false, "false"),
                Field("output", FieldKind.Text, false, ""),
            ),
            InputForm.fields(fetch),
        )
    }

    // AC5. Bug caught: the int is sent as a string, or empty optional fields override the server's defaults.
    @Test
    fun valuesBecomeTypedJsonAndBlankOptionalsAreOmitted() {
        assertEquals(buildJsonObject { put("code", 3) }, InputForm.toJson(exitcode, mapOf("code" to " 3 ")).getOrThrow())
        val json = InputForm.toJson(fetch, mapOf("url" to "u", "retries" to "", "quiet" to "true", "output" to "")).getOrThrow()
        assertEquals(
            buildJsonObject {
                put("url", "u")
                put("quiet", true)
            },
            json,
        )
    }

    // AC5. Bug caught: a missing required value or non-numeric int is sent to the server instead of caught in the form.
    @Test
    fun missingRequiredOrBadIntFails() {
        assertTrue(InputForm.toJson(exitcode, mapOf("code" to "")).isFailure)
        assertTrue(InputForm.toJson(exitcode, emptyMap()).isFailure)
        assertTrue(InputForm.toJson(exitcode, mapOf("code" to "abc")).isFailure)
        assertTrue(InputForm.toJson(fetch, mapOf("url" to "u", "retries" to "x")).isFailure)
        assertTrue(InputForm.toJson(exitcode, mapOf("code" to "+5")).isFailure, "a leading plus is not accepted")
        assertEquals(buildJsonObject { put("code", -5) }, InputForm.toJson(exitcode, mapOf("code" to "-5")).getOrThrow())
    }

    // Bug caught: a bool left at its default is sent anyway, overriding the server's default (a default-true bool sent false).
    @Test
    fun boolAtItsDefaultIsOmitted() {
        val flags = listOf(InputInfo("on", "bool", false, JsonPrimitive(true)), InputInfo("off", "bool", false, null))
        assertEquals(
            buildJsonObject { put("off", false) },
            InputForm.toJson(flags, mapOf("on" to "true", "off" to "false")).getOrThrow(),
            "a bool with no declared default is always sent",
        )
        assertEquals(
            buildJsonObject {
                put("on", false)
                put("off", true)
            },
            InputForm.toJson(flags, mapOf("on" to "false", "off" to "true")).getOrThrow(),
        )
    }

    // Bug caught: a list is sent as one string, which the server refuses, or a path with spaces or commas is split.
    @Test
    fun aListTakesOneEntryPerLineAndIsSentAsAnArray() {
        val files = listOf(InputInfo("files", "list", true, null))
        assertEquals(listOf(Field("files", FieldKind.Lines, true, "")), InputForm.fields(files))
        assertEquals(
            buildJsonObject {
                putJsonArray("files") {
                    add("/a b, c.pdf")
                    add("d.pdf")
                }
            },
            InputForm.toJson(files, mapOf("files" to " /a b, c.pdf \r\n\n  \nd.pdf\n")).getOrThrow(),
        )
    }

    // Bug caught: a list of blank lines passes as filled in, or an empty optional list is sent.
    @Test
    fun aBlankListIsMissingWhenRequiredAndOmittedWhenOptional() {
        val blank = mapOf("files" to " \n\n")
        assertTrue(InputForm.toJson(listOf(InputInfo("files", "list", true, null)), blank).isFailure)
        assertEquals(buildJsonObject {}, InputForm.toJson(listOf(InputInfo("files", "list", false, null)), blank).getOrThrow())
    }

    private val image =
        listOf(
            InputInfo("prompt", "string", true, null),
            InputInfo("width", "int", false, JsonPrimitive(512)),
            InputInfo("steps", "int", false, null),
            InputInfo("seed", "int", false, null),
            InputInfo("mode", "string", false, null),
        )
    private val ui =
        CommandUi(
            "Create image",
            "Generate",
            mapOf(
                "prompt" to FieldUi(label = "Prompt", help = "What to draw", widget = "multiline"),
                "width" to FieldUi(label = "Width", widget = "slider", min = 256, max = 2048, step = 16),
                "steps" to FieldUi(label = "Steps", group = "Advanced", min = 1, max = 50),
                "seed" to FieldUi(group = "Advanced"),
                "mode" to FieldUi(widget = "choice", choices = listOf("a", "b")),
            ),
        )

    // AC13, AC15, AC16, R15-R18. Bug caught: a hint is not applied, or an optional choice starts on an entry.
    @Test
    fun hintsGiveTheFieldItsWidgetAndTexts() {
        assertEquals(
            listOf(
                Field("prompt", FieldKind.Multiline, true, "", label = "Prompt", help = "What to draw"),
                Field("width", FieldKind.Slider, false, "512", label = "Width", min = 256, max = 2048, step = 16),
                Field("steps", FieldKind.Number, false, "", label = "Steps", group = "Advanced", min = 1, max = 50),
                Field("seed", FieldKind.Number, false, "", group = "Advanced"),
                Field("mode", FieldKind.Choice, false, "", choices = listOf("a", "b")),
            ),
            InputForm.fields(image, ui),
        )
    }

    // NFR5, R20. Bug caught: a hint that does not fit its input gives a widget that cannot work, such as an empty range.
    @Test
    fun aHintThatDoesNotFitFallsBackToTheInputsType() {
        val number = InputInfo("n", "int", false, JsonPrimitive(5))
        val text = InputInfo("s", "string", false, JsonPrimitive("z"))
        val cases =
            listOf(
                number to FieldUi(widget = "multiline"),
                number to FieldUi(widget = "choice", choices = listOf("5")),
                number to FieldUi(widget = "slider", min = 1),
                number to FieldUi(widget = "slider", max = 9),
                number to FieldUi(widget = "slider", min = 9, max = 1),
                number to FieldUi(widget = "slider", min = 6, max = 9),
                number.copy(default = null) to FieldUi(widget = "slider", min = 1, max = 9),
                number.copy(default = JsonPrimitive("x")) to FieldUi(widget = "slider", min = 1, max = 9),
                text to FieldUi(widget = "slider", min = 1, max = 9),
                text to FieldUi(widget = "choice"),
                text to FieldUi(widget = "choice", choices = emptyList()),
                text to FieldUi(widget = "choice", choices = listOf("a")),
                text to FieldUi(widget = "dial"),
                InputInfo("b", "bool", false, null) to FieldUi(widget = "multiline"),
                InputInfo("l", "list", false, null) to FieldUi(widget = "multiline"),
            )
        for ((input, hint) in cases) {
            assertEquals(
                InputForm.fields(listOf(input)).single().kind,
                InputForm.fields(listOf(input), CommandUi(fields = mapOf(input.name to hint))).single().kind,
                "${input.type} $hint",
            )
        }
        val step = CommandUi(fields = mapOf("n" to FieldUi(widget = "slider", min = 1, max = 9, step = 0)))
        assertEquals(1, InputForm.fields(listOf(number), step).single().step)
    }

    // AC13, AC17, R19. Bug caught: the message names the input, a value out of range is sent, or `step` is enforced.
    @Test
    fun aValueOutOfRangeOrMissingIsRefusedByItsLabel() {
        fun messages(vararg values: Pair<String, String>) =
            InputForm.problems(image, mapOf("prompt" to "p") + values, ui).map { it.field to it.message }

        assertEquals(listOf("prompt" to "Prompt is required"), messages("prompt" to " "))
        for (value in listOf("99", "0")) {
            assertEquals(listOf("steps" to "Steps must be from 1 to 50"), messages("steps" to value))
        }
        assertEquals(listOf("steps" to "Steps must be a whole number"), messages("steps" to "x"))
        assertEquals(emptyList(), messages("steps" to "1", "width" to "257"))
        assertEquals(
            "Steps must be from 1 to 50",
            InputForm.toJson(image, mapOf("prompt" to "p", "steps" to "99"), ui).exceptionOrNull()?.message,
        )
        val oneSided = CommandUi(fields = mapOf("steps" to FieldUi(min = 1), "seed" to FieldUi(max = 9)))
        assertEquals(
            listOf("steps must be at least 1", "seed must be at most 9"),
            InputForm.problems(image, mapOf("prompt" to "p", "steps" to "0", "seed" to "10"), oneSided).map { it.message },
        )
    }

    private val media =
        listOf(
            InputInfo("video", "string", true, null),
            InputInfo("subs", "list", false, null),
            InputInfo("n", "int", false, null),
        )
    private val pickers =
        CommandUi(
            fields =
                mapOf(
                    "video" to FieldUi(label = "Video", widget = "file"),
                    "subs" to FieldUi(label = "Subtitles", widget = "file", accept = listOf("srt", "vtt")),
                    "n" to FieldUi(widget = "file"),
                ),
        )

    // file-picker AC18, R19. Bug caught: a list input's widget is not looked at, an int gets a file field, or the note is
    // missing without the option.
    @Test
    fun aFileWidgetIsAPickerOnlyWhenTheServerPicksAndElseATextBoxWithANote() {
        assertEquals(
            listOf(
                Field("video", FieldKind.File, true, "", label = "Video"),
                Field("subs", FieldKind.File, false, "", label = "Subtitles", many = true, accept = listOf("srt", "vtt")),
                Field("n", FieldKind.Number, false, ""),
            ),
            InputForm.fields(media, pickers, pick = true),
        )
        val note = "Files are read from the server's in folder. To choose any file, start the server with --pick-files."
        assertEquals(
            listOf(
                Field("video", FieldKind.Text, true, "", label = "Video", note = note),
                Field("subs", FieldKind.Lines, false, "", label = "Subtitles", note = note),
                Field("n", FieldKind.Number, false, ""),
            ),
            InputForm.fields(media, pickers),
        )
    }

    // file-picker AC17, AC18, R18. Bug caught: a picked file's field reaches `inputs`, a typed text stands in for a file, or
    // the text of the box without the option is not sent.
    @Test
    fun aPickedFileIsNeverInInputsAndARequiredOneMustBeChosen() {
        val values = mapOf("video" to "typed.mp4", "subs" to "a.srt", "n" to "1")
        assertEquals(
            listOf("video" to "Video is required"),
            InputForm.problems(media, values, pickers, pick = true).map { it.field to it.message },
        )
        val files = mapOf("video" to listOf("/m/film.mp4"))
        assertEquals(buildJsonObject { put("n", 1) }, InputForm.toJson(media, values, pickers, files, pick = true).getOrThrow())
        assertEquals(
            buildJsonObject {
                put("video", "typed.mp4")
                putJsonArray("subs") { add("a.srt") }
                put("n", 1)
            },
            InputForm.toJson(media, values, pickers).getOrThrow(),
        )
    }

    // file-picker AC16, R17. Bug caught: case counts, only the first file is looked at, or a name without an extension or
    // a folder with a dot passes.
    @Test
    fun aPickedFileMustHaveAnAcceptedExtension() {
        fun messages(vararg subs: String) =
            InputForm
                .problems(media, emptyMap(), pickers, mapOf("video" to listOf("/v.any"), "subs" to subs.toList()), pick = true)
                .map { it.message }

        assertEquals(emptyList(), messages("/m/film.SRT", "/m/a, b.Vtt"))
        for (wrong in listOf("/m/film.txt", "/m/srt", "/m.srt/film", "/m/film.srt.bak")) {
            assertEquals(listOf("Subtitles must be one of: srt, vtt"), messages("/m/ok.srt", wrong), wrong)
        }
    }

    // file-picker R17. Bug caught: the limit is counted for each field and not for the run, or 100 is already refused.
    @Test
    fun atMostAHundredFilesArePickedForOneRun() {
        fun messages(
            videos: Int,
            subs: Int,
        ): List<String?> {
            val files = mapOf("video" to List(videos) { "/v$it" }, "subs" to List(subs) { "/s$it.srt" })
            val inputs = if (videos == 0) media.drop(1) else media
            return InputForm.problems(inputs, emptyMap(), pickers, files, pick = true).map { it.message }
        }
        val over = listOf("Subtitles brings the run over 100 files, the most that can be picked")

        assertEquals(emptyList(), messages(videos = 0, subs = 100))
        assertEquals(emptyList(), messages(videos = 1, subs = 99))
        assertEquals(over, messages(videos = 0, subs = 101))
        assertEquals(over, messages(videos = 1, subs = 100))
    }

    // AC14, R17. Bug caught: a group splits, comes above the ungrouped fields, or takes another order than declared.
    @Test
    fun groupsFollowTheUngroupedFieldsInTheOrderTheyAppear() {
        fun field(
            name: String,
            group: String? = null,
        ) = Field(name, FieldKind.Text, false, "", group = group)
        val (a, b, c, d, e) = listOf(field("a", "Y"), field("b"), field("c", "X"), field("d", "Y"), field("e"))
        assertEquals(
            listOf(FieldGroup(null, listOf(b, e)), FieldGroup("Y", listOf(a, d)), FieldGroup("X", listOf(c))),
            InputForm.groups(listOf(a, b, c, d, e)),
        )
        assertEquals(listOf(FieldGroup("X", listOf(c))), InputForm.groups(listOf(c)))
    }
}
