package dev.dock.cross

private const val ENV = "env:"

/** A grant (`perm:…` or `env:…`) in plain words; one the app does not know is shown as sent, never left out. */
fun grantText(grant: String): String =
    when (grant) {
        "perm:network" -> "internet access"
        "perm:fs:read:in" -> "reading the files given to it"
        "perm:fs:write:cwd" -> "writing to the results folder"
        "perm:llm" -> "using the local model"
        else -> if (grant.startsWith(ENV)) "reading the variable ${grant.removePrefix(ENV)}" else grant
    }

fun programText(program: ProgramInfo): String = "starting a program on this Mac: ${program.command}, port ${program.port}"
