"""The microphones of this Mac. Listing them switches none of them on."""

import json
import re
import subprocess
from dataclasses import dataclass

from errors import Refusal
from programs import NO_FFMPEG, Programs

TIMEOUT = 15
HEADER = re.compile(r"^\[[^]]*\] AVFoundation (video|audio) devices:$")
DEVICE = re.compile(r"^\[[^]]*\] \[(\d+)\] (.*?)(?:\s+\[uid:(.*)\])?$")
DEFAULT = "coreaudio_default_audio_input_device"


@dataclass(frozen=True)
class Mic:
    id: str  # ffmpeg's uid, which stays the same when another device is plugged in
    name: str
    index: int  # moves when a device comes or goes: only good for a recording that starts right away


def connected(programs: Programs) -> list[Mic]:
    """The microphones as ffmpeg numbers them now. ffmpeg always ends this with an error, which means nothing."""
    command = [programs.find("ffmpeg"), "-nostdin", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""]
    shown = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT).stderr
    section, found = None, []
    for line in shown.decode(errors="replace").split("\n"):  # splitlines would also split inside an odd name
        if header := HEADER.match(line):
            section = header[1]
        elif section == "audio" and (device := DEVICE.match(line)):
            found.append(Mic(device[3] or device[2], device[2], int(device[1])))
    if section is None:  # built without this input
        raise Refusal(501, NO_FFMPEG)
    return found


def listing(programs: Programs) -> list[dict]:
    """The microphones as the plugin gets them. Those with the same name are numbered. macOS tells only the name of its
    default input, so when that is one of them, none is marked."""
    found = connected(programs)
    default = _default_name(programs)
    listed = []
    for at, mic in enumerate(found):
        same = [n for n, other in enumerate(found) if other.name == mic.name]
        name = mic.name if len(same) == 1 else f"{mic.name} ({same.index(at) + 1})"
        listed.append({"id": mic.id, "name": name, "default": len(same) == 1 and mic.name == default})
    return listed


def _default_name(programs: Programs) -> str | None:
    try:
        shown = subprocess.run([programs.profiler, "SPAudioDataType", "-json"], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=TIMEOUT).stdout
        for group in json.loads(shown)["SPAudioDataType"]:
            for device in group.get("_items", []):
                if device.get(DEFAULT) == "spaudio_yes":
                    return device.get("_name")
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, AttributeError):
        pass  # then no default is marked
    return None
