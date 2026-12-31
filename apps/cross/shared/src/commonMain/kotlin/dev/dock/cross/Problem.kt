package dev.dock.cross

/** The code of a run that the user cancelled. */
internal const val CANCELLED = 130

/** Why the run failed. A plugin gives its reason as a log line and the host as a warning, both without an error in `done`. */
internal fun problem(
    said: List<RunItem>,
    code: Int,
): String? =
    when (code) {
        0 -> null
        CANCELLED -> "cancelled"
        else -> said.lastReason<RunItem.Text>() ?: said.lastReason<RunItem.Warn>() ?: "exit $code"
    }

internal inline fun <reified T : RunItem> List<RunItem>.lastReason(): String? =
    filterIsInstance<T>()
        .mapNotNull {
            it.reason()
        }.lastOrNull()

/** What an item gives as the reason of a failure; null for one that is no error or warning. */
internal fun RunItem.reason(): String? =
    when (this) {
        is RunItem.Text -> text.takeIf { kind == "log" && level == "error" }
        is RunItem.Warn -> message
        else -> null
    }?.trim()?.ifEmpty { null }
