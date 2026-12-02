"""Times as the user types them."""

import re

ASCII = re.ASCII  # \d would also match other scripts' digits

SECONDS = r"(?P<s>\d{1,6}(?:\.\d{1,6})?)"
FORMS = (
    re.compile(SECONDS, ASCII),  # ss[.ms]
    re.compile(r"(?P<m>\d{1,4}):(?P<s>[0-5]\d(?:\.\d{1,6})?)", ASCII),  # mm:ss
    re.compile(r"(?P<h>\d{1,3}):(?P<m>[0-5]\d):(?P<s>[0-5]\d(?:\.\d{1,6})?)", ASCII),  # hh:mm:ss
)


def parse_time(text):
    """Seconds (a float) from ss[.ms], mm:ss or hh:mm:ss; ValueError for anything else."""
    for form in FORMS:
        match = form.fullmatch(text)
        if match:
            parts = match.groupdict()
            return int(parts.get("h") or 0) * 3600 + int(parts.get("m") or 0) * 60 + float(parts["s"])
    raise ValueError(f"not a time: {text[:30]!r}")
