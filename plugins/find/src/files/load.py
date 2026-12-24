"""One file turned into its passages."""

import os
import stat
from functools import partial

from files.skip import Saved, Skip
from plugkit.cancel import Cancelled, Failure
from text import passages, show
from work import child

READERS = {".txt": passages.plain, ".md": passages.markdown,
           ".srt": partial(passages.subtitles, vtt=False), ".vtt": partial(passages.subtitles, vtt=True)}
DOCUMENTS = {".pdf": ("pdf", passages.pages), ".docx": ("docx", passages.sections)}  # read in a child process
SUFFIXES = (*READERS, *DOCUMENTS)  # the types searched; others are only counted
MAX_PASSAGES = 200_000  # of one file


def _read(found):
    """The file's bytes, at most as many as it had when it was listed. Raises Skip."""
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer; O_NOFOLLOW: no symlink swapped in after the walk
        fd = os.open(found.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise Skip("cannot be read: not a regular file")
            raw = fh.read(found.size + 1)
    except OSError:
        raise Skip("cannot be read") from None
    if len(raw) > found.size:
        raise Skip("changed while it was read")
    return raw


def _text_passages(found, suffix):
    try:
        text = passages.decode(_read(found))
    except Failure:
        raise Skip("not UTF-8 text") from None
    if suffix == ".md" and text.partition("\n")[0] == show.MARKER:
        raise Saved("saved by find")
    return READERS[suffix](found.shown, text)


def _collect(passages, call):
    """The list of them. Raises Skip past the most one file may give, and Cancelled."""
    result = []
    for passage in passages:
        if len(result) == MAX_PASSAGES:
            raise Skip("has too much text")
        result.append(passage)
        if len(result) % 1000 == 0 and call.cancelled():
            raise Cancelled()
    return result


def load(found, call):
    """The passages of one file. Raises Skip(reason), or Cancelled, which also ends a child that is reading."""
    suffix = os.path.splitext(found.path)[1].lower()
    try:
        if suffix in DOCUMENTS:
            kind, cut = DOCUMENTS[suffix]
            passages = cut(found.shown, child.extract(kind, found.path, call, size=found.size))
        else:
            passages = _text_passages(found, suffix)
        result = _collect(passages, call)
    except (ValueError, RecursionError, MemoryError):  # a reader that broke down: one file, not the run
        raise Skip("damaged") from None  # the error may quote the file
    if not result:
        raise Skip("no text")
    return result
