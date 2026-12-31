package dev.dock.cross

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs

class AskInfoTest {
    private fun obj(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

    // The uiprobe fixture's `ask` command, as the host forwards it.
    private val settings =
        obj(
            """{"title":"Settings","fields":[
              {"name":"name","label":"Your name","type":"text","default":"Ada"},
              {"name":"token","label":"Token","type":"text","secret":true},
              {"name":"ok","label":"Overwrite?","type":"confirm","default":false},
              {"name":"mirror","label":"Mirror","type":"choice","choices":["eu","us","asia"],"default":"eu"}]}""",
        )

    // Bug caught: the prompt text is lost, or a prompt is parsed as a form.
    @Test
    fun promptParsesItsText() {
        assertEquals(AskInfo.Prompt("Name?"), AskInfo.parse("prompt_user", obj("""{"prompt":"Name?"}""")))
    }

    // Bug caught: the mark of a yes or no question is lost, or another kind counts as one.
    @Test
    fun onlyTheKindConfirmMakesAPromptAYesOrNoQuestion() {
        fun parse(kind: String) = AskInfo.parse("prompt_user", obj("""{"prompt":"Go on?","kind":$kind}"""))
        assertEquals(AskInfo.Prompt("Go on?", confirm = true), parse("\"confirm\""))
        for (other in listOf("\"password\"", "null", "true")) assertEquals(AskInfo.Prompt("Go on?"), parse(other))
    }

    // Bug caught: a field type loses its default, secret flag or choices.
    @Test
    fun formParsesEveryFieldType() {
        val form = assertIs<AskInfo.Form>(AskInfo.parse("form", settings))
        assertEquals("Settings", form.title)
        assertEquals(
            listOf(
                FormField.Text("name", "Your name", "Ada", false),
                FormField.Text("token", "Token", null, true),
                FormField.Confirm("ok", "Overwrite?", false),
                FormField.Choice("mirror", "Mirror", listOf("eu", "us", "asia"), "eu"),
            ),
            form.fields,
        )
    }

    // Bug caught: the server's normalised form (empty title, null defaults, no raw values) parses to a blank dialog title.
    @Test
    fun serverNormalisedFormHasNoBlankTitle() {
        val form =
            assertIs<AskInfo.Form>(
                AskInfo.parse(
                    "form",
                    obj(
                        """{"title":"","fields":[{"name":"m","label":"M","type":"choice","default":null,"secret":false,
                          "choices":["eu�1","us"]}]}""",
                    ),
                ),
            )
        assertEquals(null, form.title)
        assertEquals(listOf(FormField.Choice("m", "M", listOf("eu�1", "us"), null)), form.fields)
    }

    // Bug caught: an unknown field type or malformed params throws, or is dropped silently so the UI cannot answer eof.
    @Test
    fun unknownFieldTypeAndMalformedParamsAreKeptRaw() {
        val field = obj("""{"name":"n","label":"L","type":"date"}""")
        val form =
            assertIs<AskInfo.Form>(
                AskInfo.parse("form", buildJsonObject { put("fields", kotlinx.serialization.json.JsonArray(listOf(field))) }),
            )
        assertEquals(listOf(FormField.Unknown("n", field)), form.fields)
        assertEquals(true, form.hasUnknown)
        assertEquals(AskInfo.Raw("other", JsonObject(emptyMap())), AskInfo.parse("other", JsonObject(emptyMap())))
        assertIs<AskInfo.Raw>(AskInfo.parse("form", obj("""{"fields":"nope"}""")))
    }

    // Bug caught: answers are not in the shape the host expects ({text}, {values}, {eof}).
    @Test
    fun answersHaveTheHostShapes() {
        assertEquals(obj("""{"text":"Ada"}"""), AskAnswer.prompt("Ada"))
        assertEquals(
            obj("""{"values":{"name":"Bob","ok":true}}"""),
            AskAnswer.form(mapOf("name" to JsonPrimitive("Bob"), "ok" to JsonPrimitive(true))),
        )
        assertEquals(obj("""{"eof":true}"""), AskAnswer.eof())
    }

    // Bug caught: a row loses its group, size, tick or reason, or the server's nulls and empty texts are taken as values.
    @Test
    fun pickParsesItsRows() {
        val params =
            obj(
                """{"title":"","columns":["name","path"],"rows":[
                  {"key":"1","cells":["Go","~/go"],"group":"dev","size":1100000000,"ticked":true,"blocked":null},
                  {"key":"2","cells":["uv","~/uv"],"group":"","size":null,"ticked":false,"blocked":"in use by uv"},
                  {"key":"3","cells":["a","b"]}]}""",
            )
        assertEquals(
            AskInfo.Pick(
                null,
                listOf("name", "path"),
                listOf(
                    PickRow("1", listOf("Go", "~/go"), "dev", 1_100_000_000, true, null),
                    PickRow("2", listOf("uv", "~/uv"), null, null, false, "in use by uv"),
                    PickRow("3", listOf("a", "b"), null, null, false, null),
                ),
            ),
            AskInfo.parse("pick", params),
        )
    }

    // Bug caught: a list that does not fit is shown anyway: rows go missing, a repeated key crashes the lazy list, or a row
    // with a reason that is no text can be ticked.
    @Test
    fun aPickThatDoesNotFitStaysRaw() {
        val bad =
            listOf(
                """{"rows":[]}""",
                """{"columns":["a"]}""",
                """{"columns":[],"rows":[]}""",
                """{"columns":["a"],"rows":["x"]}""",
                """{"columns":["a"],"rows":[{"cells":["x"]}]}""",
                """{"columns":["a"],"rows":[{"key":"1","cells":["x","y"]}]}""",
                """{"columns":["a"],"rows":[{"key":"1","cells":[2]}]}""",
                """{"columns":["a"],"rows":[{"key":"1","cells":["x"],"size":"5"}]}""",
                """{"columns":["a"],"rows":[{"key":"1","cells":["x"],"ticked":"true"}]}""",
                """{"columns":["a"],"rows":[{"key":"1","cells":["x"],"blocked":true}]}""",
                """{"columns":["a"],"rows":[{"key":"1","cells":["x"],"group":["dev"]}]}""",
                """{"columns":["a"],"rows":[{"key":"1","cells":["x"]},{"key":"1","cells":["y"]}]}""",
            )
        for (params in bad) assertEquals(AskInfo.Raw("pick", obj(params)), AskInfo.parse("pick", obj(params)), params)
    }

    // Bug caught: the chosen keys are not sent as the list the host checks, or an empty choice turns into end of input.
    @Test
    fun aPickAnswerListsTheKeys() {
        assertEquals(obj("""{"keys":["1","3"]}"""), AskAnswer.pick(listOf("1", "3")))
        assertEquals(obj("""{"keys":[]}"""), AskAnswer.pick(emptyList()))
    }

    // Bug caught: the parsed ask is not attached to the run's state.
    @Test
    fun askFrameCarriesParsedInfoInRunState() {
        val s = runStarted(ClientState(), "r1", "p", "c")
        val ask = reduce(s, ServerFrame.Ask("r1", 1, "form", settings)).run!!.ask!!
        assertIs<AskInfo.Form>(ask.info)
    }

    // R24, R26. Bug caught: the button, its clock or its texts are lost, or a wrong part still gives a button.
    @Test
    fun theKindButtonCarriesItsButton() {
        fun button(more: String) = assertIs<AskInfo.Prompt>(AskInfo.parse("prompt_user", obj("""{"prompt":"p",$more}"""))).button
        assertEquals(
            ButtonAsk("Stop", "Recording", 2.5, "Kept for 7 days."),
            button(""""kind":"button","label":"Stop","message":"Recording","elapsed":2.5,"cancel":"Kept for 7 days.""""),
        )
        assertEquals(ButtonAsk("Start"), button(""""kind":"button","label":"Start""""))
        val wrong =
            listOf(
                """"label":"Start"""",
                """"kind":"button"""",
                """"kind":"button","label":" """",
                """"kind":"button","label":"Stop","elapsed":-1""",
                """"kind":"button","label":"Stop","elapsed":"3"""",
                """"kind":"button","label":"Stop","elapsed":true""",
            )
        for (more in wrong) assertEquals(null, button(more), more)
    }
}
