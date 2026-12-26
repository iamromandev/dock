"""Looks at the images, four at a time, each in its own child process."""

import hashlib
import os
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from plugkit.cancel import Cancelled
from work import child
from work.match import Photo

WORKERS = 4


def _one(source, call):
    """The Photo of `source`, or (shown name, reason)."""
    if call.cancelled():
        raise Cancelled()
    try:
        fd, size = child.open_image(source.path)
        with os.fdopen(fd, "rb") as file:  # the digest and the child read the same file, whatever happens to the path
            try:
                digest = hashlib.file_digest(file, "sha256").digest()
            except OSError:
                raise child.NotDone(child.UNREADABLE) from None
            return Photo(source.path, source.shown, size, digest, child.look(fd, size, call))
    except child.NotDone as e:
        return source.shown, str(e)


def look_at(sources, call, tell):
    """(the Photos, (shown name, reason) for each image that can't be used), both in the order of `sources`. `tell` gets
    the number of images that are done. Raises Cancelled; after that or an error, `call` is stopped."""
    workers = ThreadPoolExecutor(WORKERS, thread_name_prefix="look")
    try:
        tasks = [workers.submit(_one, source, call) for source in sources]
        waiting, done = set(tasks), 0
        while waiting:
            if call.cancelled():
                raise Cancelled()
            ended, waiting = wait(waiting, timeout=0.1, return_when=FIRST_COMPLETED)
            for task in ended:
                task.result()  # an error in a worker ends the run at once
            if ended:
                done += len(ended)
                tell(done)
    except BaseException:
        call.stop()  # kills the children
        raise
    finally:
        workers.shutdown(cancel_futures=True)
    results = [task.result() for task in tasks]
    return ([one for one in results if isinstance(one, Photo)],
            [one for one in results if not isinstance(one, Photo)])
