"""Numbers with their units."""


def size(count: int) -> str:
    """Bytes as the Finder writes them: 1 kB is 1000 bytes."""
    if count < 1000:
        return f"{count} B"
    value, unit = count / 1000, "kB"
    for larger in ("MB", "GB", "TB"):
        if value < 999.95:  # what is rounded to 1000.0 goes to the next unit
            break
        value, unit = value / 1000, larger
    return f"{value:.1f} {unit}"


def items(count: int) -> str:
    return f"{count} item{'' if count == 1 else 's'}"
