"""The one recording. ffmpeg writes small MP4 pieces to a pipe, and the helper writes them to a file: when the helper
dies, however it dies, ffmpeg cannot write any more and ends. When no sound comes, ffmpeg writes nothing and would not
notice, so a guard kills it too: a shell that waits for the end of a pipe which only the helper holds open.

Five things switch the microphone off: a request (stop or leave), nobody asking for the state for 10 s, ffmpeg's own
time limit, and that broken pipe and the guard. A recording also ends when it holds only silence, which is how macOS answers without
permission, and when the sound stops coming."""

import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import mics
from audio import Store, started
from errors import Refusal, log
from programs import Programs

LEFT = 10  # seconds without a question for the state after which nobody is there any more
FIRST_PEAK = 4  # seconds in which the first sound must arrive; a real microphone took 1.4
STALLED = 10  # seconds without a new peak: the microphone is gone, and ffmpeg waits for it for ever
SILENT_PEAKS, SILENCE = 3, -90.0  # that many first peaks below that many dB are digital silence
GRACE = 3  # seconds ffmpeg gets to end its file
# It gets ffmpeg's pid as a line. It is always ended before ffmpeg's pid is given back, so it never kills another process.
GUARD = 'read -r pid; read -r _; [ -n "$pid" ] && kill -KILL "$pid"'
TICK = 0.2  # seconds between two looks at the clock
STOPPED = "stopped"  # by the user: `ended` stays null
PEAK = b"lavfi.astats.Overall.Peak_level="
# One peak per second of sound. Without the first filter it would be one per 3 s for a headset at 16 kHz.
PEAKS = (r"aresample=48000,asetnsamples=48000,astats=metadata=1:reset=1,"
         r"ametadata=print:key=lavfi.astats.Overall.Peak_level:file='pipe\:2':direct=1")
OUTPUT = ["-ac", "1", "-c:a", "aac", "-b:a", "64k", "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
          "-frag_duration", "1000000", "-flush_packets", "1", "-f", "mp4", "pipe:1"]


@dataclass(eq=False)
class Run:
    id: str
    limit: int  # seconds
    process: subprocess.Popen  # never polled or waited for before the guard is gone: see _reap
    guard: subprocess.Popen
    begun: float  # this and the next two by the helper's clock
    asked: float  # the last question for the state
    heard: float | None = None  # the last peak
    peaks: int = 0  # so also the seconds recorded
    loud: bool = False  # there was a sound
    why: str | None = None  # why it ends
    here: bool = True  # its client did not leave
    unwanted: bool = False  # its caller was told that nothing is kept
    over: threading.Event = field(default_factory=threading.Event)  # it has to end, or ffmpeg ended
    done: threading.Event = field(default_factory=threading.Event)  # ffmpeg is gone and the file is closed


class Recorder:
    """`clock` must go on while the Mac sleeps: a recording with a gap counts as interrupted."""

    def __init__(self, store: Store, programs: Programs, clock: Callable[[], float]):
        self._store, self._programs, self._clock = store, programs, clock
        self._starting = threading.Lock()  # held for a whole start
        self._lock = threading.RLock()  # around the state below
        self._runs: dict[str, Run] = {}  # of this helper, until they are forgotten
        self._current: Run | None = None
        self._closed = False

    def running(self) -> str | None:
        """The id of the recording that runs."""
        with self._lock:
            return self._current.id if self._current and not self._current.done.is_set() else None

    def in_use(self) -> set[str]:
        """The recordings that run, or whose client is still there: it asks for the state until it has saved the file."""
        with self._lock:
            now = self._clock()
            return {run.id for run in self._runs.values()
                    if not run.done.is_set() or (run.here and now - run.asked <= LEFT)}

    def busy(self) -> str | None:
        """When the recording that runs was started."""
        name = self.running()
        return started(name) if name else None

    def check_free(self):
        """Refuses while a recording runs."""
        if since := self.busy():
            raise Refusal(409, f"a recording is already running, started at {since}: only one can run at a time")

    def start(self, mic: str, seconds: int, wanted: Callable[[], bool] = lambda: True) -> dict:
        """Switches the microphone on, unless `wanted` says at the last moment that nobody waits for it any more."""
        with self._starting:
            self.check_free()
            index = next((m.index for m in mics.connected(self._programs) if m.id == mic), None)
            if index is None:
                raise Refusal(410, "that microphone is not connected any more")
            command = [self._programs.find("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error",
                       *self._programs.source(index), "-t", str(seconds), "-af", PEAKS, *OUTPUT]
            run = self._launch(command, seconds, wanted)
        until = time.strftime("%H:%M", time.localtime(self._store.now() + seconds))
        return {"recording": run.id, "started": started(run.id), "until": until}

    def state(self, name: str) -> dict:
        run = self._known(name)
        with self._lock:
            self._check_left(run)
            run.asked = self._clock()
            return {"seconds": _heard(run), "ended": _ended(run)}

    def stop(self, name: str) -> dict:
        """Ends the recording, or finds it ended, and makes its file."""
        run = self._known(name)
        self._check_left(run)
        self._end(run, STOPPED)
        if not run.done.wait(GRACE * 4):
            raise Refusal(500, "the recorder does not stop")
        if not self._store.playable(name):
            raise Refusal(410, "nothing was recorded")
        return self._store.pack(name, _heard(run)) | {"ended": _ended(run)}

    def leave(self, name: str) -> dict:
        """Ends the recording because the caller goes away. The answer does not wait for a slow ffmpeg."""
        run = self._known(name)
        with self._lock:
            run.here = False
        self._end(run, "interrupted")
        run.done.wait(1)
        kept = run.why != "silent" and self._store.playable(name)
        if not kept:  # and that stays true, whatever a slow ffmpeg still writes
            with self._lock:
                run.unwanted, done = True, run.done.is_set()
            if done:
                self._drop(run)
        return {"kept": kept}

    def pack(self, name: str) -> dict:
        """The file of a kept recording."""
        if name == self.running():
            self.check_free()
        run = self._runs.get(name)
        return self._store.pack(name, _heard(run) if run else None) | {"ended": _ended(run) if run else "interrupted"}

    def forget(self, name: str):
        """Deletes the files of a recording that has ended."""
        if name == self.running():
            self.check_free()
        self._store.forget(name)
        with self._lock:
            self._runs.pop(name, None)

    def close(self):
        """Ends the recording because the helper stops, and starts no other."""
        with self._lock:
            self._closed, run = True, self._current
        if run:
            self._end(run, "interrupted")
            run.done.wait(GRACE * 4)

    def _known(self, name: str) -> Run:
        with self._lock:
            run = self._runs.get(name)
        if run is None:
            raise Refusal(410, "there is no such recording any more")
        return run

    def _launch(self, command: list[str], seconds: int, wanted: Callable[[], bool]) -> Run:
        """All that can take time comes before the last question whether somebody still waits."""
        name, file = self._store.create()
        guard = run = None
        try:
            guard = subprocess.Popen([self._programs.shell, "-c", GUARD, "dock-record-guard"], stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0,
                                     start_new_session=True)  # so a signal to the helper's group does not end it
            with self._lock:
                if self._closed:
                    raise Refusal(409, "the record helper is stopping")
                if not wanted():
                    raise Refusal(410, "nobody waits for it any more")
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE)
                now = self._clock()
                run = Run(name, seconds, process, guard, begun=now, asked=now)
                assert guard.stdin
                guard.stdin.write(b"%d\n" % process.pid)
                copier = threading.Thread(target=self._copy, args=(run, file), daemon=True)
                listener = threading.Thread(target=self._listen, args=(run,), daemon=True)
                # From its start on the watch ends the recorder, whatever fails.
                threading.Thread(target=self._watch, args=(run, copier, listener), daemon=True).start()
                self._runs[name] = self._current = run
        except BaseException:
            if run:
                _reap(run)
            elif guard:
                _end_guard(guard)
            os.close(file)
            self._store.forget(name)
            raise
        return run

    def _end(self, run: Run, why: str):
        with self._lock:
            run.why = run.why or why
        run.over.set()

    def _check_left(self, run: Run):
        with self._lock:
            left = self._clock() - run.asked > LEFT
        if left and not run.over.is_set():
            self._end(run, "interrupted")

    def _copy(self, run: Run, file: int):
        """Writes what ffmpeg records to the file. Closing the pipe, also after an error, ends ffmpeg."""
        assert run.process.stdout
        try:
            with run.process.stdout as pipe:
                while data := os.read(pipe.fileno(), 65536):
                    while data:
                        data = data[os.write(file, data):]
        except OSError as e:  # such as a full disk
            log(e, "writing")
        finally:
            os.close(file)
            run.over.set()

    def _listen(self, run: Run):
        """Reads one peak per second of sound. Anything else ffmpeg says could name the microphone, and is dropped."""
        assert run.process.stderr
        with run.process.stderr as lines:
            for line in lines:
                if not line.startswith(PEAK):
                    continue
                try:
                    peak = float(line.removeprefix(PEAK))
                except ValueError:
                    continue
                with self._lock:
                    run.peaks += 1
                    run.heard = self._clock()
                    run.loud = run.loud or peak >= SILENCE
                    if run.peaks >= SILENT_PEAKS and not run.loud:
                        self._end(run, "silent")

    def _watch(self, run: Run, *readers: threading.Thread):
        """Decides when the recording is over, and cleans up after it."""
        awake = None
        try:
            for thread in readers:
                thread.start()
            awake = self._keep_awake(run.process.pid)
            while not run.over.wait(TICK):
                self._check_clock(run)
            _halt(run)
            _reap(run)
            for thread in readers:
                thread.join(GRACE)
            self._settle(run)
        except Exception as e:
            log(e, "a recording")
        finally:
            _reap(run)
            if awake:
                awake.kill()
                awake.wait()
            with self._lock:
                run.why = run.why or "lost"
                run.done.set()
                unwanted = run.unwanted  # from here on, leave deletes it
            if unwanted:
                self._drop(run)

    def _keep_awake(self, pid: int) -> subprocess.Popen | None:
        """The Mac does not go to sleep by itself while this runs, which is as long as ffmpeg does."""
        try:
            return subprocess.Popen([self._programs.caffeinate, "-i", "-w", str(pid)], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            log(e, "keeping the Mac awake")
            return None

    def _check_clock(self, run: Run):
        self._check_left(run)
        with self._lock:
            now = self._clock()
            if run.heard is None:
                if now - run.begun >= FIRST_PEAK:
                    self._end(run, "silent")
            elif now - run.heard > STALLED:
                self._end(run, "lost" if run.loud else "silent")

    def _settle(self, run: Run):
        """Says why a recorder ended that nobody stopped, and deletes what is not worth keeping."""
        with self._lock:
            if run.why is None:
                if run.process.returncode == 0 and run.peaks >= max(1, run.limit - 1):
                    run.why = "limit"
                else:
                    run.why = "lost" if run.loud else "silent"
        if run.why == "silent" or not self._store.playable(run.id):
            self._drop(run)

    def _drop(self, run: Run):
        try:
            self._store.forget(run.id)
        except Refusal:
            pass  # it is gone already
        except OSError as e:
            log(e, "deleting")


def _ended(run: Run) -> str | None:
    return None if run.why == STOPPED else run.why


def _heard(run: Run) -> int:
    """The seconds recorded."""
    return min(run.peaks, run.limit)


def _halt(run: Run):
    """Ends ffmpeg and waits for it. Silence is not kept, so then there is nothing to wait for."""
    if run.why == "silent":
        _signal(run, signal.SIGKILL)
    elif run.why:
        _signal(run, signal.SIGINT)
    end = time.monotonic() + GRACE
    while time.monotonic() < end:
        # WNOWAIT: the pid stays ffmpeg's own, because the guard still knows it.
        if os.waitid(os.P_PID, run.process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
            return
        time.sleep(0.02)


def _signal(run: Run, sign: int):
    try:
        os.kill(run.process.pid, sign)  # not send_signal, which gives the pid back when ffmpeg has ended
    except ProcessLookupError:
        pass


def _reap(run: Run):
    """Kills ffmpeg if it still runs, ends its guard, and only then gives its pid back."""
    if run.process.returncode is None:
        _signal(run, signal.SIGKILL)
        _end_guard(run.guard)
        run.process.wait()


def _end_guard(guard: subprocess.Popen):
    guard.kill()
    guard.wait()
    if guard.stdin:
        guard.stdin.close()
