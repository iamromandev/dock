"""Large and old files in the folders a user names: which folders may be searched, and what is found there."""

import ctypes
import errno
import fcntl
import heapq
import os
import secrets
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import guard
import places
import sizes
from inuse import Usage, comparable

CATEGORY = "large"
SHOWN = 200  # files kept of all that match
MB = 1_000_000  # as the Finder counts
DAY = 86400
KEPT = ("Library", ".Trash")  # never searched, besides dock's own folders and every hidden folder
DATALESS = 0x40000000  # st_flags of a file that is only in the cloud; moving it frees nothing here and removes it there
# Folders that the Finder shows as one file; what is in them must not be moved by itself. Most are what macOS and Xcode
# register as packages, the others belong to well-known apps.
_ENDINGS = """
    abbu action aplibrary app appdownload appex avchd backupbundle band bundle component definition dext
    doccarchive docset download dsym dtbase2 dvdmedia dvtplugin epub fcpbundle fcpproj framework gbproj gputrace
    graffle hvpl ibooks icbu icon imovielibrary instrdst itlp kext key key-tef logarchive logicx lrdata lrlibrary
    mdimporter menu migratedaplibrary migratedphotolibrary mlmodelc mlpackage mlproj movpkg mpkg musiclibrary nib
    notesarchive numbers numbers-tef octest osax pages pages-tef parallels pbproj photolibrary photosasset
    photoslibrary pkg pkpass playground plugin prefpane pvm pvt pxd qlgenerator qtpxcomposition rtfd saver scptd
    scriv service slidesaver sparsebundle stickerpack storyboardc swiftpm systemextension theater trace tvlibrary
    utm videoslibrary viewhierarchy vmwarevm vst vst3 wdgt webplugin workflow xcappdata xcarchive xcdatamodel
    xcdatamodeld xcframework xcloc xcmappingmodel xcodeproj xcplugin xcresult xctest xctestproducts xctoolchain
    xcworkspace xpc
"""
PACKAGES = tuple(f".{ending}" for ending in _ENDINGS.split())
FINDER_INFO = b"com.apple.FinderInfo"
BUNDLE_BIT = 0x2000  # in the Finder's flags of a folder: show it as one file
NO_SUCH_ATTRIBUTE = 93  # ENOATTR; the errno module does not have it everywhere
_libc = ctypes.CDLL(None, use_errno=True)

Identity = tuple[int, int]  # (device, inode): the same for every way to write a path


class Unreadable(Exception):
    """A folder that may be searched, but macOS does not let us."""


@dataclass
class Found:
    files: list[tuple[Path, os.stat_result]] = field(default_factory=list)  # the largest first
    more: int = 0  # how many matched besides
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (path, reason)


def kept_folders(home: Path, dock_folders: Iterable[Path]) -> set[Identity]:
    """The folders that are never searched. guard.Unsafe when one of them cannot be looked at."""
    kept = set()
    for path in (*(home / name for name in KEPT), *dock_folders):
        try:
            info = os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as e:
            raise guard.Unsafe(f"{path} cannot be checked: {sizes.why(e)}") from None
        kept.add((info.st_dev, info.st_ino))
    return kept


def check_folder(text: str, home: Path, kept: set[Identity]) -> Path:
    """The real path of the folder that `text` names, when it may be searched: in the home folder, and not one of
    those that are left alone. Raises guard.Unsafe with the reason, or Unreadable. Folders are told apart by what
    they are on the disk, not by their names, so another letter case, a link or `..` changes nothing."""
    if not text.startswith("/"):
        raise guard.Unsafe("must be a full path")
    try:
        real = Path(os.path.realpath(text))
        info = os.stat(real)
    except (FileNotFoundError, NotADirectoryError):
        raise guard.Unsafe("there is no such folder") from None
    except (OSError, ValueError) as e:
        raise guard.Unsafe(sizes.why(e) if isinstance(e, OSError) else "is not a path") from None
    if not stat.S_ISDIR(info.st_mode):
        raise guard.Unsafe("is not a folder")
    _below_home(real, home, kept)
    # Now the same with the names as they are on the disk: only those tell surely what is hidden, and are shown later.
    try:
        fd = os.open(real, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW_ANY | os.O_CLOEXEC)
    except PermissionError as e:
        raise Unreadable(sizes.why(e)) from None
    except OSError as e:
        raise guard.Unsafe(sizes.why(e)) from None
    try:
        name = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
    except OSError as e:
        raise guard.Unsafe(sizes.why(e)) from None
    finally:
        os.close(fd)
    return home.joinpath(*_below_home(Path(os.fsdecode(name.rstrip(b"\0"))), home, kept))


def _below_home(path: Path, home: Path, kept: set[Identity]) -> list[str]:
    """The names that lead from the home folder to `path`, a real path. Raises guard.Unsafe when it may not be
    searched, or Unreadable when macOS does not let us find out."""
    names: list[str] = []
    refusal = None
    unreadable: PermissionError | None = None
    try:
        top = os.stat(home)
        for here in (path, *path.parents):
            info = os.stat(here, follow_symlinks=False)
            if os.path.samestat(info, top):
                break
            names.insert(0, here.name)
            if (info.st_dev, info.st_ino) in kept:
                refusal = "belongs to macOS or dock and is never searched"
            elif here.name.startswith(".") or info.st_flags & stat.UF_HIDDEN:
                refusal = refusal or "is hidden or in a hidden folder"
            elif info.st_flags & DATALESS:
                refusal = refusal or "is only in the cloud"
            else:
                try:
                    if _is_package(here):
                        refusal = refusal or "is a package or in one, such as an app or a photo library"
                except PermissionError as e:
                    unreadable = e
                except OSError:
                    refusal = refusal or "cannot be told from a package, such as an app or a photo library"
        else:
            raise guard.Unsafe("is not in your home folder")
    except OSError as e:
        raise guard.Unsafe(sizes.why(e)) from None
    if not names:
        raise guard.Unsafe("is your home folder: name a folder in it")
    if refusal or comparable(names[0]) in map(comparable, KEPT):
        raise guard.Unsafe(refusal or "belongs to macOS or dock and is never searched")
    if unreadable:
        raise Unreadable(sizes.why(unreadable))
    return names


def _is_package(path: Path) -> bool:
    """Whether the Finder shows this folder as one file. OSError when that cannot be told: leave it alone then."""
    if comparable(path.name).endswith(PACKAGES) or _finder_flags(path) & BUNDLE_BIT:
        return True
    try:
        os.lstat(path / "Contents/Info.plist")
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _finder_flags(path: Path) -> int:
    """The flags the Finder keeps for a folder; 0 when it keeps none."""
    info = ctypes.create_string_buffer(32)
    nofollow = 1
    size = _libc.getxattr(os.fsencode(path), FINDER_INFO, info, ctypes.c_size_t(len(info)), ctypes.c_uint32(0), nofollow)
    if size == len(info):
        return int.from_bytes(info.raw[8:10], "big")
    error = ctypes.get_errno() if size < 0 else errno.EIO
    if error == NO_SUCH_ATTRIBUTE:
        return 0
    raise OSError(error, os.strerror(error))


def find(folders: list[Path], kept: set[Identity], uid: int, min_bytes: int, before: float,
         stop: Callable[[], bool], progress: Callable[[int], None]) -> Found:
    """The files of user `uid` in these checked folders that hold at least `min_bytes`, or that were neither changed
    nor opened since the time `before`. Enters no hidden folder, package, link, other disk or folder of `kept`."""
    found = Found()
    largest: list[tuple[int, int, Path, os.stat_result]] = []  # a heap; the number keeps equal sizes apart
    matched = 0
    visited: set[Identity] = set()

    def enter(path: Path, info: os.stat_result, device: int) -> bool:
        if path.name.startswith(".") or info.st_flags & stat.UF_HIDDEN or (info.st_dev, info.st_ino) in kept:
            return False
        reason = None
        if info.st_dev != device:
            reason = "it is on another disk"
        elif info.st_flags & DATALESS:
            reason = "it is only in the cloud"  # looking into it would download it
        else:
            try:
                return not _is_package(path)
            except FileNotFoundError:
                return False
            except OSError as e:
                reason = sizes.why(e)
        found.skipped.append((str(path), reason))
        return False

    for root in folders:
        try:
            device = os.lstat(root).st_dev
        except OSError as e:
            found.skipped.append((str(root), sizes.why(e)))
            continue
        waiting = [root]
        while waiting:
            folder = waiting.pop()
            try:
                info = os.lstat(folder)
                if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) in visited:
                    continue
                visited.add((info.st_dev, info.st_ino))
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if stop():
                            raise sizes.Stopped
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        path = Path(entry.path)
                        progress(info.st_blocks * sizes.BLOCK)
                        if stat.S_ISDIR(info.st_mode):
                            if enter(path, info, device):
                                waiting.append(path)
                        elif (stat.S_ISREG(info.st_mode) and info.st_uid == uid and not info.st_flags & DATALESS
                                and (info.st_size >= min_bytes or max(info.st_atime, info.st_mtime) < before)):
                            matched += 1
                            keep = heapq.heappush if len(largest) < SHOWN else heapq.heappushpop
                            keep(largest, (info.st_blocks * sizes.BLOCK, -matched, path, info))
            except FileNotFoundError:
                continue
            except OSError as e:
                found.skipped.append((str(folder), sizes.why(e)))
    found.files = [(path, info) for _, _, path, info in sorted(largest, key=lambda f: f[:2], reverse=True)]
    found.more = matched - len(found.files)
    return found


def item(path: Path, info: os.stat_result, usage: Usage) -> places.Item:
    """What the scan keeps of a file that was found."""
    reason = usage.reason(path)
    state = "in use" if reason else "not selected"
    if info.st_nlink > 1 and not reason:
        reason = f"the same file has {info.st_nlink} names (hard links), so removing one frees no space"
    return places.Item(id=secrets.token_urlsafe(16), category=CATEGORY, name=path.name, path=path,
                       size=info.st_blocks * sizes.BLOCK, state=state, reason=reason, apps=(), device=info.st_dev,
                       inode=info.st_ino, kind=stat.S_IFMT(info.st_mode), owner=info.st_uid,
                       content=(info.st_size, info.st_mtime_ns))
