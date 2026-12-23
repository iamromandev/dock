"""The entries of the user's app caches and logs: which ones may be offered. None is ever preselected."""

import os
import re
from pathlib import Path

import places
from inuse import comparable

FOLDERS = {"apps": "Library/Caches", "logs": "Library/Logs"}  # by category, relative to the home folder

# Apple's entries are left out: macOS keeps them small itself, and some of its services do not expect them to go.
_APPLE = re.compile(r"(^|\.)com\.apple($|[.-])")
_APPLE_NAMES = frozenset(comparable(name) for name in (
    ".DS_Store", ".localized",
    # caches
    "AMPLibraryAgent", "ARFileCache", "AudioUnitCache", "CloudKit", "FamilyCircle", "GameKit", "GeoServices", "Mail",
    "Metadata", "PassKit", "Safari", "SiriTTS", "TemporaryItems",
    # logs
    "Assistant", "Baseband", "Bluetooth", "CoreSimulator", "CrashReporter", "DiagnosticReports",
    "DiagnosticReportsForNewHardware", "DiscRecording.log", "DiskUtility.log", "PhotosSearch.aapbz",
    "PrivacyPreservingMeasurement", "SiriTTSService", "Sync", "fsck_apfs.log", "fsck_hfs.log",
))
_ELSEWHERE = frozenset(comparable(p.path) for p in places.PLACES)  # what another category covers


def listed(category: str, name: str) -> bool:
    """Whether the entry `name` of the folder of `category` may be offered. A name that is not known to be Apple's is,
    since nothing is preselected here."""
    name = comparable(name)
    if _APPLE.search(name) or name in _APPLE_NAMES:
        return False
    path = f"{comparable(FOLDERS[category])}/{name}"
    return not any(p == path or p.startswith(path + "/") for p in _ELSEWHERE)


def entries(home: Path, category: str) -> list[places.Place]:
    """The entries to offer, in the order of their names. The caller has checked the folder itself; OSError when it
    cannot be read."""
    folder = FOLDERS[category]
    with os.scandir(home / folder) as found:
        names = sorted(e.name for e in found if not e.is_symlink() and listed(category, e.name))
    return [places.Place(category, name, f"{folder}/{name}", preselected=False) for name in names]


def known(home: Path, item: places.Item) -> bool:
    """Whether `item` is an entry that a scan would offer: directly in the folder of its category."""
    folder = FOLDERS.get(item.category)
    return (folder is not None and item.name not in ("", ".", "..") and "/" not in item.name
            and item.path == home / folder / item.name and listed(item.category, item.name))
