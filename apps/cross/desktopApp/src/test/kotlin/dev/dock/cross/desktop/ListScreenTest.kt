package dev.dock.cross.desktop

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private const val SMOOTH = "Smooth Jazz Lounge"
private const val SEARCH = """{"action":"search","target":"jazz"}"""
private const val PLAY = """{"action":"play","station":"u1"}"""
private const val START = """{"prompt":"Press Enter","kind":"button","label":"Start","message":"Record with Studio Mic?"}"""
private const val STOP =
    """{"prompt":"Press Enter to stop","kind":"button","label":"Stop","message":"Recording from Studio Mic",""" +
        """"elapsed":2.5,"cancel":"The recording is kept for 7 days."}"""
private const val UNAPPROVED = ""","program":{"command":"radio-serve","port":8123,"approved":false}"""

private const val UPDATE = ""","update":{"version":"0.3.0","adds":[]}"""
private const val GONE_FILE = "It is no longer there."

private fun stations(count: Int) =
    (1..count)
        .joinToString { """["u$it","Station $it","Country $it"]""" }
        .let { """{"id":"stations","columns":["Id","Station","Country"],"rows":[$it]}""" }

private val SemanticsNode.isOffNow get() = SemanticsProperties.Disabled in config

private val SemanticsNode.clicks get() = SemanticsActions.OnClick in config

class ListScreenTest {
    // AC10, R11, R12. Bug caught: Search is on with nothing typed, an empty box is sent as an empty input, Enter does not
    // search, or the suggestions of a filter are not loaded, shown or taken into its box.
    @Test
    fun searchSendsOnlyWhatWasTypedOrPicked() =
        with(ListServer()) {
            screen {
                openRadio()
                assertTrue(searchButton.isOffNow)
                click(field("Genre"))
                assertEquals("""{"action":"channels","target":"genres"}""", runs.last())
                ui("rows", """{"id":"genres","columns":["Name"],"rows":[["jazz"],["smooth jazz"],["pop"]]}""")
                done()
                assertTrue("pop" in texts, "$texts")
                type(field("Genre"), "smo")
                assertFalse("pop" in texts, "$texts")
                click("smooth jazz")
                assertEquals("smooth jazz", field("Genre").typed)
                click(searchButton)
                assertEquals("""{"action":"search","tag":"smooth jazz"}""", runs.last())
                done()
                type(field("Genre"), "")
                type(field("Search stations"), "jazz")
                click(field("Search stations"))
                press(Key.Enter)
                assertEquals(SEARCH, runs.last())
            }
        }

    // AC12, R13, R14, R15. Bug caught: the hint and the empty text are swapped, a click or a button acts on another row,
    // or Stop is offered when nothing plays.
    @Test
    fun theTabAndTheStatusBarSayWhatIsThere() =
        with(ListServer()) {
            screen {
                openRadio()
                assertTrue("Search for a station to start." in texts, "$texts")
                assertTrue("Nothing is playing" in texts && "Stop" !in texts, "$texts")
                found("""{"id":"stations","columns":["Id","Station","Country"],"rows":[]}""")
                assertTrue("No stations found." in texts, "$texts")
                found()
                click(described(SMOOTH))
                assertEquals(PLAY, runs.last())
                ui("rows", """{"id":"now","columns":["Station"],"rows":[["$SMOOTH"]]}""")
                done()
                click(described("Save, Radio Swiss Jazz"))
                assertEquals("""{"action":"fav","target":"add","name":"Radio Swiss Jazz","station":"u2"}""", runs.last())
                done()
                click(described("Stop, $SMOOTH"))
                assertEquals("""{"action":"stop"}""", runs.last())
            }
        }

    // AC13, R16. Bug caught: a second run can be started, there is no way to cancel, the box cannot be typed in, or the
    // run is also shown as a form's run is.
    @Test
    fun whileARunIsActiveItsActionsAreOff() =
        with(ListServer()) {
            screen {
                openRadio()
                found()
                click(searchButton)
                assertTrue(described("Save, $SMOOTH").isOffNow && searchButton.isOffNow)
                assertFalse(described(SMOOTH).clicks && !described(SMOOTH).isOffNow)
                assertTrue("radio radio" !in texts && "Cancel run" !in texts, "$texts")
                type(field("Search stations"), "rock")
                assertEquals("rock", field("Search stations").typed)
                click("Cancel")
                assertEquals(1, cancels)
                done(130)
                assertFalse(described("Save, $SMOOTH").isOffNow)
                assertTrue("Try again" !in texts, "$texts")
            }
        }

    // AC16, AC19, R19, R22. Bug caught: a warning or the reason is not shown, other text is, or "Try again" sends other
    // inputs.
    @Test
    fun aFailureShowsItsReasonAndCanBeTriedAgain() =
        with(ListServer()) {
            screen {
                openRadio()
                found()
                click(described(SMOOTH))
                log("warning", "one file was skipped")
                log("info", "1 file of another type")
                log("error", "the player is down")
                done(1)
                assertTrue("the player is down" in texts && "one file was skipped" in texts, "$texts")
                assertTrue("1 file of another type" !in texts, "$texts")
                click("Try again")
                assertEquals(listOf(PLAY, PLAY), runs.takeLast(2))
                assertTrue("the player is down" !in texts, "$texts")
            }
        }

    // AC20, R23. Bug caught: a failure for want of the program says nothing of it, or offers a change where the server
    // makes none.
    @Test
    fun aProgramThatIsNotAllowedIsOfferedWithTheFailure() {
        for (allow in listOf(true, false)) {
            with(ListServer(allow)) {
                screen(radio = UNAPPROVED) {
                    click("Radio")
                    log("error", "the program is not allowed")
                    done(1)
                    if (allow) {
                        click(described("Allow the program that radio needs"))
                        assertTrue("Allow radio 0.2.0 to start a program on this Mac?" in texts, "$texts")
                        click("Allow")
                        assertEquals(1, server.messages("approve").size)
                    } else {
                        assertTrue("dock plugin install radio" in texts, "$texts")
                        assertTrue("Try again" in texts, "$texts")
                    }
                }
            }
        }
    }

    // AC14, R17. Bug caught: a file that is not opened from here is opened, a row without a confirmed file has an action,
    // or a click opens the file of another row.
    @Test
    fun aRowOpensOnlyItsConfirmedFile() =
        with(ListServer()) {
            screen {
                click("Find")
                type(field("Query"), "network")
                click(searchButton)
                ui(
                    "rows",
                    """{"id":"passages","columns":["Path","Place","Text"],
                        "rows":[["notes.md","p. 1","a"],["letter.docx","p. 2","b"],["/etc/hosts","p. 3","c"]],
                        "files":{"Path":["/in/notes.md","/in/letter.docx",null]}}""",
                )
                done()
                click(described("notes.md"))
                click(described("Show in Finder, letter.docx"))
                assertEquals(listOf("open" to "/in/notes.md", "reveal" to "/in/letter.docx"), opened)
                assertFalse(described("/etc/hosts").clicks)
            }
        }

    // AC15, R18. Bug caught: the saved file of a run is not listed on the screen.
    @Test
    fun resultFilesAreListedWithTheirActions() =
        with(ListServer()) {
            screen {
                pressRecord()
                done(more = ""","files":[{"path":"/out/take.m4a","name":"take.m4a","size":1000}]""")
                assertTrue("take.m4a" in texts && "Open" in texts, "$texts")
                click("Show in Finder")
                assertEquals(listOf("reveal" to "/out/take.m4a"), opened)
            }
        }

    // AC22, NFR5. Bug caught: the run's question is not shown on the list screen, or is answered without a click on Start.
    @Test
    fun recordAsksBeforeItStarts() =
        with(ListServer()) {
            screen {
                pressRecord()
                assertEquals("""{"device":"m1"}""", runs.last())
                ask(1, START)
                assertTrue("Record with Studio Mic?" in texts, "$texts")
                assertEquals(emptyList(), answers)
                settle()
                click("Start")
                assertEquals(listOf("""{"text":""}"""), answers)
            }
        }

    // AC23, R26, NFR5. Bug caught: the clock stands still, a double click on Start presses Stop, or Cancel ends the
    // recording without asking.
    @Test
    fun theClockCountsAndStopsOrCancelsOnlyWhenAskedTo() =
        with(ListServer()) {
            screen {
                pressRecord()
                ask(1, STOP)
                assertTrue("Recording from Studio Mic" in texts && "0:02" in texts, "$texts")
                click("Stop")
                assertEquals(emptyList(), answers)
                now = 61_000
                waitFor("1:03")
                click("Cancel")
                assertTrue("The recording is kept for 7 days." in texts, "$texts")
                assertEquals(0, cancels)
                assertTrue(isFocused("Keep going"), "$texts")
                click("Keep going")
                assertTrue("The recording is kept for 7 days." !in texts, "$texts")
                click("Cancel")
                settle()
                click("Cancel run")
                assertEquals(1, cancels)
                click("Stop")
                assertEquals(listOf("""{"text":""}"""), answers)
            }
        }

    // AC30, NFR6. Bug caught: every row is composed, so that a long table takes seconds to show.
    @Test
    fun aThousandRowsAreDrawnAtOnce() =
        with(ListServer()) {
            screen {
                openRadio()
                type(field("Search stations"), "jazz")
                click(searchButton)
                val rows = (1..1000).joinToString { """["u$it","Station $it","Country $it"]""" }
                val started = System.nanoTime()
                ui("rows", """{"id":"stations","columns":["Id","Station","Country"],"rows":[$rows]}""")
                val took = (System.nanoTime() - started) / 1_000_000
                assertTrue("Station 1" in texts, "$texts")
                assertTrue("Station 900" !in texts)
                assertTrue(took < 500, "$took ms")
            }
        }

    // AC31, NFR7. Bug caught: a row, a button, a tab or Stop cannot be reached or started with the keyboard, or is spoken
    // without its row.
    @Test
    fun theKeyboardSearchesPlaysSavesAndStops() =
        with(ListServer()) {
            screen {
                openRadio()
                click(field("Genre"))
                ui("rows", """{"id":"genres","columns":["Name"],"rows":[["jazz"]]}""")
                done()
                tabTo("the search box") { it == field("Search stations") || it.shows("Search stations") }
                type(field("Search stations"), "jazz")
                press(Key.Enter)
                assertEquals(SEARCH, runs.last())
                ui("rows", STATION_ROWS)
                done()
                tabTo("the row") { it.spoken == SMOOTH }
                press(Key.Enter)
                assertEquals(PLAY, runs.last())
                ui("rows", """{"id":"now","columns":["Station"],"rows":[["$SMOOTH"]]}""")
                done()
                tabTo("Save") { it.spoken == "Save, $SMOOTH" }
                press(Key.Enter)
                assertTrue("\"add\"" in runs.last(), runs.last())
                done()
                tabTo("Favorites") { it.shows("Favorites") }
                press(Key.Enter)
                assertEquals("""{"action":"fav","target":"list"}""", runs.last())
                done()
                tabTo("Stop") { it.spoken == "Stop, $SMOOTH" }
                press(Key.Enter)
                assertEquals("""{"action":"stop"}""", runs.last())
            }
        }

    // R12. Bug caught: in a small window the suggestions of a filter open below what is in sight.
    @Test
    fun theSuggestionsOfAFilterAreInSightInASmallWindow() =
        with(ListServer()) {
            screen(640, 480) {
                openRadio()
                tabTo("the genre box") { it.shows("Genre") }
                ui("rows", """{"id":"genres","columns":["Name"],"rows":[["jazz"],["smooth jazz"]]}""")
                done()
                assertTrue(node("jazz").isWhole && node("smooth jazz").isWhole)
            }
        }

    // R15, spec "long texts". Bug caught: long names, warnings and reasons push the status bar out of a small window.
    @Test
    fun theStatusBarStaysInSightInASmallWindow() =
        with(ListServer()) {
            screen(640, 480) {
                openRadio()
                val long = "a very long name ".repeat(100)
                found("""{"id":"stations","columns":["Id","Station","Country"],"rows":[["u1","$long","$long"]]}""")
                click(described(long))
                ui("rows", """{"id":"now","columns":["Station"],"rows":[["$long"]]}""")
                repeat(8) { log("warning", "$it $long") }
                log("error", long)
                done(1)
                assertTrue(described("Stop, $long").isWhole)
                assertTrue(node("Stations").isWhole)
                // the search box and the filters do not take the room of the rows
                assertTrue(described("Save, $long").isWhole)
            }
        }

    // R16, R19. Bug caught: the reason of a failure and "Try again" scroll away with the files of an earlier run.
    @Test
    fun aFailureStaysInSightBelowResultFiles() =
        with(ListServer()) {
            screen(640, 480) {
                openRadio()
                found()
                click(described(SMOOTH))
                val files = (1..3).joinToString { """{"path":"/out/$it.m4a","name":"$it.m4a","size":1}""" }
                done(more = ""","files":[$files]""")
                click("Favorites")
                ui("rows", """{"id":"favorites","columns":["Name","Station"],"rows":[["Mine","x"]]}""")
                log("error", "the directory is down")
                done(1)
                assertTrue(node("the directory is down").isWhole && node("Try again").isWhole, "$texts")
                assertTrue(described("Mine").isWhole)
            }
        }

    // R17. Bug caught: why a file did not open is said out of sight, below the warnings.
    @Test
    fun whyAFileDidNotOpenIsInSightBelowManyWarnings() =
        with(ListServer()) {
            screen(640, 480) {
                click("Find")
                type(field("Query"), "network")
                click(searchButton)
                ui(
                    "rows",
                    """{"id":"passages","columns":["Path","Place","Text"],"rows":[["notes.md","p. 1","a"]],
                        "files":{"Path":["/in/notes.md"]}}""",
                )
                repeat(12) { log("warning", "skipped file $it") }
                done()
                openMessage = GONE_FILE
                click(described("notes.md"))
                assertTrue(GONE_FILE in texts && node(GONE_FILE).isWhole, "$texts")
                assertTrue(described("notes.md").isWhole)
            }
        }

    // R10, R16. Bug caught: a run is sent for a plugin that is being replaced, by a click, a button or Enter.
    @Test
    fun whileThePluginIsChangedNothingOfItIsSent() =
        with(ListServer(allowInstall = true)) {
            screen(radio = UPDATE) {
                openRadio()
                found()
                click("Update")
                settle()
                assertTrue(described("Save, $SMOOTH").isOffNow && searchButton.isOffNow)
                val before = runCount
                click(field("Search stations"))
                press(Key.Enter)
                click("Favorites")
                assertEquals(before, runCount)
                val change = server.messages("install").single()["id"]
                server.push("""{"type":"changed","id":$change,"plugin":"radio","version":"0.3.0"}""")
                frames()
                assertEquals("""{"action":"fav","target":"list"}""", runs.last())
            }
        }

    // AC31, R16. Bug caught: passing the filter boxes turns the rows off, so that the keyboard cannot reach one, or the
    // row's run is lost to the load of suggestions.
    @Test
    fun theKeyboardPassesTheFiltersToARow() =
        with(ListServer()) {
            screen {
                openRadio()
                found()
                click(field("Search stations"))
                tabTo("the row") { it.spoken == SMOOTH }
                assertEquals("""{"action":"channels","target":"genres"}""", runs.last())
                press(Key.Enter)
                assertEquals(1, cancels)
                done(130)
                assertEquals(PLAY, runs.last())
            }
        }

    // NFR5. Bug caught: Stop takes the keyboard when the clock appears, so that a key meant for something else ends the
    // recording.
    @Test
    fun stopDoesNotTakeTheKeyboard() =
        with(ListServer()) {
            screen {
                pressRecord()
                ask(1, START)
                settle()
                click("Start")
                ask(2, STOP)
                assertFalse(isFocused("Stop"))
                press(Key.Enter)
                press(Key.Spacebar)
                assertEquals(listOf("""{"text":""}"""), answers)
            }
        }

    // AC26, R31. Bug caught: a button for the whole list is missing, or sends the run of the other one.
    @Test
    fun theButtonsForAWholeListSendTheirRuns() =
        with(ListServer()) {
            screen {
                click("Record")
                done()
                click("Interrupted")
                ui("rows", """{"id":"kept","columns":["Started","Length"],"rows":[["today 10:00","1:05"]]}""")
                done()
                click(described("Save all, Interrupted"))
                assertEquals("""{"action":"recover"}""", runs.last())
                done()
                click(described("Delete all, Interrupted"))
                assertEquals("""{"action":"discard"}""", runs.last())
            }
        }

    // AC7, R8. Bug caught: a table with other columns is dropped without a word.
    @Test
    fun aTableWithOtherColumnsIsSaidToBeUnexpected() =
        with(ListServer()) {
            screen {
                openRadio()
                found("""{"id":"stations","columns":["Id","Name"],"rows":[["u1","x"]]}""")
                assertTrue("The plugin sent an unexpected table." in texts, "$texts")
            }
        }

    // R11. Bug caught: the results of a new search are shown from where the last ones were scrolled to.
    @Test
    fun aNewSearchShowsTheListFromItsTop() =
        with(ListServer()) {
            screen {
                openRadio()
                found(stations(100))
                val at = node("Station 1").boundsInRoot.center
                repeat(3) { scroll(at, 100f) }
                assertTrue("Station 1" !in texts, "$texts")
                found(stations(100))
                assertTrue("Station 1" in texts, "$texts")
            }
        }

    // Bug caught: the list has no scrollbar, so that a mouse without a wheel cannot reach its end.
    @Test
    fun theRowsCanBeScrolledByTheirBar() =
        with(ListServer()) {
            screen {
                openRadio()
                found(stations(100))
                val top = node("Station 1").boundsInRoot.top + 2
                drag(Offset(884f, top), Offset(884f, top + 150))
                assertTrue("Station 1" !in texts, "$texts")
            }
        }

    // R15, NFR7. Bug caught: a long label of a button leaves no room for the row's text, the line of the status bar, the
    // clock or Cancel, or is no longer spoken in full.
    @Test
    fun longLabelsOfButtonsLeaveRoomForTheRest() {
        val long = "x".repeat(64)
        val screen = RADIO_SCREEN.replace("\"label\":\"Save\"", "\"label\":\"$long\"").replace("\"Stop\"", "\"$long\"")
        with(ListServer()) {
            screen(640, 480, radioScreen = screen) {
                click("Radio")
                ui("rows", """{"id":"now","columns":["Station"],"rows":[["Playing One"]]}""")
                done()
                found()
                assertTrue(described(SMOOTH).size.width >= 100, "${described(SMOOTH).size}")
                assertTrue(node("Playing One").size.width >= 100, "${node("Playing One").size}")
                assertTrue(described("$long, $SMOOTH").isWhole && described("$long, Playing One").isWhole)
            }
        }
        with(ListServer()) {
            screen(640, 480) {
                pressRecord()
                ask(1, STOP.replace("\"Stop\"", "\"$long\""))
                assertTrue(node("0:02").size.width >= 60 && node("0:02").isWhole, "${node("0:02").size}")
                assertTrue(node("Cancel").size.width >= 60 && node("Cancel").isWhole, "${node("Cancel").size}")
                assertTrue(described(long).isWhole)
            }
        }
    }
}
