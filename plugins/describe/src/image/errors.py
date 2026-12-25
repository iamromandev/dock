"""Why one image was not read."""


class Refused(Exception):
    """The code of a reason (work/child.py has the words): never text from the file."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code
