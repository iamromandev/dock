"""A stand-in helper with three microphones, and runs of the real command against it."""

import pytest

from driver import Host, StandIn

ID = "20261226-143205"
SOUND = b"the sound"
MICS = [{"id": "BuiltIn", "name": "MacBook Pro Microphone", "default": True},
        {"id": "usb1", "name": "Yeti USB \x1b[2J", "default": False},
        {"id": "teams", "name": "Microsoft Teams Audio", "default": False}]


class Dock:
    """A user's Mac. The helper's answers are those of a recording that goes well; a test changes what it is about."""

    def __init__(self, folder):
        self.data, self.out = folder / "data", folder / "out"
        (self.data / "audio").mkdir(parents=True)
        self.out.mkdir()
        (self.data / "token").write_text("abc123")
        self.audio(ID)
        self.helper = StandIn({
            "/ready": [(200, {"mics": MICS, "kept": []})],
            "/mics": [(200, {"mics": MICS})],
            "/start": [(200, {"recording": ID, "started": "2026-12-26 14:32:05", "until": "18:32"})],
            "/state": [state(3.2)],
            "/stop": [self.done(192.4)],
            "/leave": [(200, {"kept": True})],
            "/kept": [(200, {"kept": [], "busy": False})],
            "/forget": [(200, {})],
        })
        self.runs: list[Host] = []

    def audio(self, recording):
        (self.data / "audio" / f"{recording}.m4a").write_bytes(SOUND)

    @staticmethod
    def done(seconds, ended=None, recording=ID, size=None, whole=True):
        size = len(SOUND) if size is None else size
        return 200, {"file": f"{recording}.m4a", "seconds": seconds, "ended": ended, "bytes": size, "whole": whole}

    def start(self, *answers, **inputs) -> Host:
        self.runs.append(Host(self.helper.url, self.data, self.out, inputs, answers))
        return self.runs[-1]

    def run(self, *answers, **inputs) -> Host:
        return self.start(*answers, **inputs).wait()

    def saved(self) -> list[str]:
        return sorted(p.name for p in self.out.iterdir())

    def close(self):
        for r in self.runs:
            r.p.kill()
            r.p.wait(10)
        self.helper.close()


def state(seconds, ended=None):
    return 200, {"seconds": seconds, "ended": ended}


@pytest.fixture
def dock(tmp_path):
    d = Dock(tmp_path)
    yield d
    d.close()
