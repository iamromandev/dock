"""Lengths of time as the user reads them. Times of day come from the helper: this container's clock is UTC."""


def clock(seconds: float) -> str:
    """3:12, or 1:04:05 from an hour on."""
    minutes, rest = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{rest:02}" if hours else f"{minutes}:{rest:02}"


def length(seconds: float) -> str:
    """3:12, or 1 h 04 min from an hour on."""
    hours, rest = divmod(int(seconds), 3600)
    return f"{hours} h {rest // 60:02} min" if hours else clock(seconds)
