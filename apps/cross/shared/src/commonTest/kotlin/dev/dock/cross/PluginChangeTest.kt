package dev.dock.cross

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

private val PROGRAM = ProgramInfo("serve", 2000)
private val YES = Next.Send(PROGRAM)
private val PLAIN = Next.Send(null)

class PluginChangeTest {
    private fun wanted(
        kind: ChangeKind,
        grants: List<String>,
        program: ProgramInfo?,
    ) = Wanted(kind, "p", "1.1.0", grants, program, emptyList())

    // AC15, AC16, AC17, R17, R18. Bug caught: something is installed that the user was not asked about, the program is allowed
    // with the grants or by "without it", a Cancel still sends, or an update without news asks.
    @Test
    fun theQuestionsComeInOrderAndOnlyAYesToTheProgramAllowsIt() {
        val ask = Next.Ask(Question.Program)
        // kind, grants, program -> first question, what a yes to the grants leads to
        for ((given, expected) in listOf(
            Triple(ChangeKind.Install, emptyList<String>(), null) to (Question.Grants to PLAIN),
            Triple(ChangeKind.Install, listOf("perm:llm"), null) to (Question.Grants to PLAIN),
            Triple(ChangeKind.Install, emptyList<String>(), PROGRAM) to (Question.Grants to ask),
            Triple(ChangeKind.Update, listOf("perm:llm"), PROGRAM) to (Question.Grants to ask),
            Triple(ChangeKind.Update, listOf("perm:llm"), null) to (Question.Grants to PLAIN),
            Triple(ChangeKind.Update, emptyList<String>(), PROGRAM) to (Question.Program to ask),
            Triple(ChangeKind.Update, emptyList<String>(), null) to (null to PLAIN),
            Triple(ChangeKind.Approve, emptyList<String>(), PROGRAM) to (Question.Program to ask),
        )) {
            val w = wanted(given.first, given.second, given.third)
            assertEquals(expected.first, firstQuestion(w), "$given")
            assertEquals(expected.second, w.answered(Question.Grants, Answer.Yes), "$given")
            for (q in Question.entries) assertEquals(Next.Stop, w.answered(q, Answer.Cancel), "$given")
        }
        val install = wanted(ChangeKind.Install, emptyList(), PROGRAM)
        assertEquals(YES, install.answered(Question.Program, Answer.Yes))
        assertEquals(PLAIN, install.answered(Question.Program, Answer.Without))
        assertEquals(Next.Stop, wanted(ChangeKind.Approve, emptyList(), PROGRAM).answered(Question.Program, Answer.Without))
        // AC24: a removal always asks, and only a yes sends it
        val removal = wanted(ChangeKind.Remove, emptyList(), null)
        assertEquals(Question.Remove, firstQuestion(removal))
        assertEquals(PLAIN, removal.answered(Question.Remove, Answer.Yes))
        assertEquals(Next.Stop, removal.answered(Question.Remove, Answer.Without))
    }

    // R16. Bug caught: an update without news that the server calls stale is sent again and again without a question.
    @Test
    fun afterAStaleAnswerTheUserIsAlwaysAsked() {
        assertEquals(Question.Grants, firstQuestion(wanted(ChangeKind.Update, emptyList(), null), again = true))
        assertEquals(Question.Program, firstQuestion(wanted(ChangeKind.Update, emptyList(), PROGRAM), again = true))
        assertEquals(Question.Program, firstQuestion(wanted(ChangeKind.Approve, emptyList(), PROGRAM), again = true))
    }

    // R13, R16, R19, R21. Bug caught: what is asked is taken from the wrong part of the list (the installed version, the grants
    // it has), a plugin in several folders is offered, or an approved program is asked about again.
    @Test
    fun whatIsWantedIsWhatTheListOffers() {
        val offer = AvailablePlugin("p", "0.1.0", "", listOf("perm:llm"), listOf("llm", "dm"), PROGRAM, false, emptyList())
        val install = Wanted(ChangeKind.Install, "p", "0.1.0", listOf("perm:llm"), PROGRAM, listOf("llm"))
        assertEquals(install, offer.wantedInstall(setOf("dm")))
        assertNull(offer.copy(several = true).wantedInstall(emptySet()))

        val news = UpdateInfo("1.1.0", listOf("env:A"), null, false, listOf("llm"))
        val old = PluginInfo("q", emptyList(), "1.0.0", program = PROGRAM, update = news)
        val update = Wanted(ChangeKind.Update, "q", "1.1.0", listOf("env:A"), null, listOf("llm"))
        val approval = Wanted(ChangeKind.Approve, "q", "1.0.0", emptyList(), PROGRAM, emptyList())
        assertEquals(update, old.wantedUpdate(emptySet()))
        assertNull(old.copy(update = news.copy(several = true)).wantedUpdate(emptySet()))
        assertNull(old.copy(update = null).wantedUpdate(emptySet()))
        assertEquals(approval, old.wantedApproval())
        assertNull(old.copy(program = PROGRAM.copy(approved = true)).wantedApproval())

        // R13, R27: also one in several folders, and it says whether the catalog has it
        val removal = Wanted(ChangeKind.Remove, "q", "1.0.0", emptyList(), null, emptyList(), inCatalog = true)
        val known = old.copy(update = news.copy(several = true), inCatalog = true)
        assertEquals(removal, known.wantedRemoval())
        assertEquals(removal, removal.now(ClientState(plugins = listOf(known))))
        assertEquals(removal.copy(inCatalog = false), removal.now(ClientState(plugins = listOf(old))))

        val state = ClientState(plugins = listOf(old), available = listOf(offer), installed = setOf("q", "dm"))
        for (w in listOf(install, update, approval, removal.copy(inCatalog = false))) {
            assertEquals(w, w.now(state))
            assertNull(w.now(ClientState()))
        }
    }
}
