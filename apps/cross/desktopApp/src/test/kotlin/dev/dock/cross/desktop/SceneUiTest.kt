package dev.dock.cross.desktop

import androidx.compose.material3.Text
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import kotlinx.coroutines.delay
import kotlin.test.Test
import kotlin.test.assertEquals

class SceneUiTest {
    // Bug caught: a delayed effect, such as that of a tooltip, runs on a timer thread while the test draws, which crashes at random.
    @Test
    fun aDelayedEffectRunsOnTheThreadOfTheTest() {
        var thread: Thread? = null
        SceneUi {
            var text by remember { mutableStateOf("waiting") }
            LaunchedEffect(Unit) {
                delay(50)
                thread = Thread.currentThread()
                text = "done"
            }
            Text(text)
        }.use { it.waitFor("done") }
        assertEquals(Thread.currentThread(), thread)
    }
}
