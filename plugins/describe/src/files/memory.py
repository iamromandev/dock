"""The remembered answers: one small file each in the plugin's private folder, filed under a hash that tells nothing
about the image. No disk error is raised: what can't be read or written is only not remembered."""

import dataclasses
import hashlib
import json
import os
import secrets
import stat

from text import prompt
from text.entry import parse

MAX_FILE = 10_000  # bytes read of one; an answer is much shorter
BLOCK = 1 << 20
SUFFIX = ".json"
FAILED = ".failed"  # an empty file: the model failed on this image


def digest(fd, check):
    """The SHA-256 of the file behind the descriptor, read in blocks; `check` raises Cancelled."""
    found = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while True:
        check()
        block = os.read(fd, BLOCK)
        if not block:
            return found.hexdigest()
        found.update(block)


def key(digest, model):
    """What the answer of `model` for the image with this digest is filed under, for the prompt as it is now."""
    return hashlib.sha256(f"{digest}\n{prompt.VERSION}\n{model}".encode("utf-8", "surrogatepass")).hexdigest()


class Memory:
    def __init__(self, data_dir):
        self.failed = False  # something could not be read or written
        self.damaged = False  # a file did not hold an answer
        self.folder: str | None = None
        if data_dir is None:
            self.failed = True
            return
        folder = os.path.join(data_dir, "answers")
        try:
            try:
                os.mkdir(folder, 0o700)
            except FileExistsError:
                mode = os.lstat(folder).st_mode
                if not stat.S_ISDIR(mode):  # a link would lead elsewhere
                    raise
                if mode & 0o077:
                    os.chmod(folder, 0o700)
        except OSError:
            self.failed = True
            return
        self.folder = folder

    def get(self, key):
        """The remembered Entry, or None. The file is trusted no more than the model's own answer."""
        if self.folder is None:
            return None
        path = os.path.join(self.folder, key + SUFFIX)
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                self.damaged = True
                return None
            with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                content = file.read(MAX_FILE + 1)
        except FileNotFoundError:
            return None
        except OSError:
            self.failed = True
            return None
        entry = parse(content) if len(content) <= MAX_FILE else None
        self.damaged |= entry is None
        return entry

    def put(self, key, entry):
        """Remembers the answer."""
        self._write(key + SUFFIX, json.dumps(dataclasses.asdict(entry), ensure_ascii=False).encode())

    def put_failed(self, key):
        """Remembers that the model failed on the image. It is asked again all the same."""
        self._write(key + FAILED, b"")

    def has_failed(self, key):
        return self.folder is not None and os.path.lexists(os.path.join(self.folder, key + FAILED))

    def _write(self, name, body):
        """A rename puts the file in place, so nobody ever reads half of it."""
        if self.folder is None:
            return
        part = os.path.join(self.folder, f".{secrets.token_hex(8)}.part")
        try:
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
                file.write(body)
            os.replace(part, os.path.join(self.folder, name))
        except OSError:
            self.failed = True
            try:
                os.unlink(part)
            except OSError:
                pass

    def forget(self):
        """Removes everything remembered, also the part of a killed run, and returns how many answers that were."""
        removed = 0
        if self.folder is None:
            return removed
        try:
            names = os.listdir(self.folder)
        except OSError:
            self.failed = True
            return removed
        for name in names:
            try:
                os.unlink(os.path.join(self.folder, name))
                removed += name.endswith(SUFFIX)
            except FileNotFoundError:  # another run was faster
                pass
            except OSError:  # the others still go
                self.failed = True
        return removed
