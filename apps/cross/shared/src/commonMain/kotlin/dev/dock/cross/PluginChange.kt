package dev.dock.cross

enum class ChangeKind { Install, Update, Approve, Remove }

/** A change of the installed plugins that was asked for; [id] is its request's, [end] is null while it is under way. */
data class ChangeState(
    val id: String,
    val plugin: String,
    val kind: ChangeKind,
    val end: ChangeEnd? = null,
)

sealed interface ChangeEnd {
    data class Done(
        val version: String?,
    ) : ChangeEnd

    data class Refused(
        val code: String,
        val message: String,
    ) : ChangeEnd

    /** The connection was lost, so nobody told how it ended. */
    data object Lost : ChangeEnd
}

/**
 * What the user is asked about and what is then sent, taken once from a list: a later list never alters it. [grants] are
 * all of a plugin that is not installed and only the new ones of an update. [program] is there while it needs a yes.
 */
data class Wanted(
    val kind: ChangeKind,
    val plugin: String,
    val version: String,
    val grants: List<String>,
    val program: ProgramInfo?,
    /** The plugins it needs that are not installed. */
    val needsMissing: List<String>,
    /** The catalog holds it, so that a removed one can be installed again. */
    val inCatalog: Boolean = false,
)

enum class Question { Grants, Program, Remove }

/** [Without] is a yes to the change and a no to the plugin's own program. */
enum class Answer { Yes, Without, Cancel }

sealed interface Next {
    data class Ask(
        val question: Question,
    ) : Next

    /** The change may be asked for, with [program] when the user allowed it. */
    data class Send(
        val program: ProgramInfo?,
    ) : Next

    data object Stop : Next
}

/** Null when several catalog folders hold it: the server refuses to install it by its id. */
fun AvailablePlugin.wantedInstall(installed: Set<String>): Wanted? =
    if (several) {
        null
    } else {
        Wanted(ChangeKind.Install, id, version, grants, program?.takeUnless { it.approved }, needs.filterNot { it in installed })
    }

/** Null without an update, or with one that several catalog folders hold. */
fun PluginInfo.wantedUpdate(installed: Set<String>): Wanted? =
    update?.takeUnless { it.several }?.let { new ->
        val program = new.program?.takeUnless { it.approved }
        Wanted(ChangeKind.Update, id, new.version, new.adds, program, new.needs.filterNot { it in installed })
    }

/** Null when it has no own program or that is approved. */
fun PluginInfo.wantedApproval(): Wanted? =
    program?.takeUnless { it.approved }?.let { Wanted(ChangeKind.Approve, id, version.orEmpty(), emptyList(), it, emptyList()) }

/** Every installed plugin can be removed, also one that several catalog folders hold. */
fun PluginInfo.wantedRemoval(): Wanted = Wanted(ChangeKind.Remove, id, version.orEmpty(), emptyList(), null, emptyList(), inCatalog)

/** The same change as the last list of [state] has it; null when that no longer offers it. */
fun Wanted.now(state: ClientState): Wanted? {
    val installed = state.plugins.firstOrNull { it.id == plugin }
    return when (kind) {
        ChangeKind.Install -> state.available.firstOrNull { it.id == plugin }?.wantedInstall(state.installed)
        ChangeKind.Update -> installed?.wantedUpdate(state.installed)
        ChangeKind.Approve -> installed?.wantedApproval()
        ChangeKind.Remove -> installed?.wantedRemoval()
    }
}

/**
 * The first question, or null for an update without news, which needs none. [again] is after the server found that the
 * plugin is not what was shown: then the user is always asked, or an update without news would be sent again and again.
 */
fun firstQuestion(
    wanted: Wanted,
    again: Boolean = false,
): Question? =
    when {
        wanted.kind == ChangeKind.Remove -> Question.Remove
        wanted.kind == ChangeKind.Install || wanted.grants.isNotEmpty() -> Question.Grants
        wanted.program != null -> Question.Program
        else -> Question.Grants.takeIf { again }
    }

fun Wanted.answered(
    question: Question,
    answer: Answer,
): Next =
    when {
        answer == Answer.Cancel -> Next.Stop

        question == Question.Remove -> if (answer == Answer.Yes) Next.Send(null) else Next.Stop

        question == Question.Grants && answer == Answer.Without -> Next.Stop

        question == Question.Grants -> if (program == null) Next.Send(null) else Next.Ask(Question.Program)

        answer == Answer.Yes -> Next.Send(program)

        // an approval without the program would ask for nothing
        else -> if (kind == ChangeKind.Approve) Next.Stop else Next.Send(null)
    }
