"""Decoding the video to 25 fps JPEG frames with one ffmpeg process, read a chunk at a time."""

from media.proc import PROTOCOLS, failed, spawn, stop
from plugkit.cancel import Cancelled
from work.timeline import FPS

EOI = b"\xff\xd9"  # a JPEG ends here; the marker never occurs inside the entropy-coded data (0xFF is stuffed)
READ = 1 << 20


class Decoder:
    """`with Decoder(path, limit, call) as d`: `d.read(n)` returns the next up to n JPEG frames (fewer at the end of
    the video or the `limit`, then an empty list). The frames are normalised to 25 fps, so a 29.97 fps video does not
    drift against the audio features; ffmpeg turns a rotated video upright. Only the paths and numbers reach the
    command line, never a filter string built from a name."""

    def __init__(self, path, limit, call):
        self.call = call
        self.cmd = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            *PROTOCOLS,
            "-i",
            path,
            "-an",
            "-sn",
            "-dn",
            "-vf",
            f"fps={FPS}",
            "-frames:v",
            str(int(limit)),
            "-f",
            "image2pipe",
            "-c:v",
            "mjpeg",
            "-q:v",
            "2",
            "pipe:1",
        ]
        self.buf = b""
        self.pos = 0  # where the next frame starts in buf
        self.scan = 0  # where the search for the end marker resumes: what is before it was searched already
        self.eof = False

    def __enter__(self):
        import subprocess

        self.proc, self.tail = spawn(self.cmd, self.call, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        return self

    def __exit__(self, *exc):
        stop(self.proc)
        if self.proc.stdout:
            self.proc.stdout.close()
        return False

    def read(self, count):
        out = []
        assert self.proc.stdout
        while len(out) < count:
            end = self.buf.find(EOI, self.scan)
            if end >= 0:
                out.append(self.buf[self.pos : end + 2])
                self.pos = self.scan = end + 2
                continue
            self.scan = max(self.pos, len(self.buf) - 1)  # the marker may be split across two reads
            if self.eof:
                break
            if self.call.cancelled():
                raise Cancelled()
            data = self.proc.stdout.read1(READ)
            if data:
                self.buf = self.buf[self.pos :] + data  # drops what was handed out
                self.scan -= self.pos
                self.pos = 0
            else:
                self.eof = True
                code = self.proc.wait()  # frames before a failure do not make it a success
                if code != 0:
                    raise failed(self.tail, code)
        if self.call.cancelled():
            raise Cancelled()
        return out
