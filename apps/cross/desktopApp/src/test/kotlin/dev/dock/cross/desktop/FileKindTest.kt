package dev.dock.cross.desktop

import kotlin.test.Test
import kotlin.test.assertEquals

class FileKindTest {
    private fun check(
        kind: FileKind,
        opens: Boolean,
        names: String,
    ) {
        for (name in names.split(' ')) assertEquals(kind to opens, fileKind(name) to canOpen(name), name)
    }

    // R6, R7, R9. Bug caught: a type is missing from its list, or upper case is not recognised.
    @Test
    fun knownTypesAreRecognisedInAnyCaseAndCanBeOpened() {
        check(FileKind.Image, true, "a.png a.jpg a.jpeg a.webp a.gif a.bmp A.PNG")
        check(FileKind.Text, true, "a.txt a.md a.srt a.vtt a.json a.csv")
        check(FileKind.Media, true, "a.pdf a.wav a.mp3 a.m4a a.aac a.flac a.ogg a.opus a.mp4 a.mov a.mkv a.webm")
    }

    // NFR2. Bug caught: something that runs or that a browser executes is offered for Open.
    @Test
    fun everyOtherTypeCannotBeOpened() {
        check(FileKind.Other, false, "a.app a.command a.sh a.html a.svg a.exe a.jar a.terminal png a. a.png.sh")
    }
}
