"""Why one file is left out of a search."""


class Skip(Exception):
    """This file cannot be searched; the message is the reason shown next to its name. It never quotes the file."""


class Saved(Skip):
    """A result that find saved. Nothing is wrong with it, so it is counted and not listed."""
