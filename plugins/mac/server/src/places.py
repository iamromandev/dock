"""The folders the helper may remove, by category, and what a scan finds there. This table is the whole list: a request
can only pick categories from it."""

from dataclasses import dataclass
from pathlib import Path

XCODE = ("com.apple.dt.Xcode", "com.apple.iphonesimulator")  # apps that make an Xcode cache "in use" while they run


@dataclass(frozen=True)
class Place:
    category: str
    name: str
    path: str  # relative to the home folder
    preselected: bool = True
    apps: tuple[str, ...] = ()  # bundle ids of the apps it belongs to


PLACES = (
    Place("dev", "uv", ".cache/uv"),
    Place("dev", "Cargo", ".cargo/registry"),
    Place("dev", "Go", "go/pkg/mod"),
    Place("dev", "Gradle", ".gradle/caches"),
    Place("dev", "Kotlin/Native", ".konan"),
    Place("dev", "npm", ".npm/_cacache"),
    Place("dev", "Maven", ".m2/repository", preselected=False),  # may hold packages built here, with no other copy
    Place("brew", "Homebrew", "Library/Caches/Homebrew"),
    Place("xcode", "Xcode DerivedData", "Library/Developer/Xcode/DerivedData", apps=XCODE),
    Place("xcode", "Simulator caches", "Library/Developer/CoreSimulator/Caches", apps=XCODE),
)
CATEGORIES = (*dict.fromkeys(p.category for p in PLACES), "apps", "logs")  # for the last two see apps.py


@dataclass(frozen=True)
class Item:
    """One thing a scan found, with what guard.py needs to recognise it later."""

    id: str
    category: str
    name: str
    path: Path
    size: int
    state: str  # "selected", "not selected" or "in use"
    reason: str | None  # why it is in use, or why it is not preselected when that is not the usual
    apps: tuple[str, ...]
    device: int
    inode: int
    kind: int  # the file type bits of st_mode
    owner: int
    content: tuple[int, int] | None = None  # size and time of the last change, for a large file only

    def public(self) -> dict:
        """What the container gets to see."""
        return {"id": self.id, "category": self.category, "name": self.name, "path": str(self.path),
                "size": self.size, "state": self.state, "reason": self.reason}
