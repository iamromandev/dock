"""Why one image was not done."""


class Refused(Exception):
    """The image is not done. `code` is one of the plan's error codes; nothing of the file goes into it."""

    def __init__(self, code, reached=None):
        super().__init__(code)
        self.code, self.reached = code, reached  # reached: the size in bytes that `under` got down to
