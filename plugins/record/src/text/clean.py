"""Text from the helper, made safe to show."""


def clean(text: str, limit: int = 100) -> str:
    """The text on one line, with hidden characters written as escapes such as \\u202e. A device can have any name, also
    one that would add a line or turn the text around."""
    line = " ".join(text.split())
    shown = "".join(c if c.isprintable() else c.encode("unicode_escape", "surrogatepass").decode() for c in line)
    return (shown if len(shown) <= limit else shown[:limit - 1] + "…") or "(no name)"
