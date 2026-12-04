"""The notes file: one numbered entry per clip with its title, time range, file name and reason."""

import re

ESCAPES = re.compile(r"([\\`*_{}\[\]()#+\-!|~>=])")


def one_line(text):
    """`text` on one line with the Markdown and HTML specials escaped, so model text cannot start a heading, a link or a tag."""
    plain = " ".join(text.split())
    escaped = ESCAPES.sub(r"\\\1", plain.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return escaped.replace("://", "\\://")  # a bare URL would become a live link


def code(text):
    """`text` as a code span with enough backticks that a backtick inside it cannot end it."""
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def stamp(seconds):
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def render(video_name, moments_with_files, segs):
    """The notes for `moments_with_files` [(Moment, file name)] of a video, the times taken from `segs`."""
    out = [f"# Clips: {one_line(video_name)}"]
    for n, (m, file) in enumerate(moments_with_files, 1):
        out.append(f"{n}. **{one_line(m.title)}**, {stamp(segs[m.first].start)}–{stamp(segs[m.last].end)} ({code(file)})")  # noqa: RUF001  (the en dash is the notes format)
        out.append(f"   {one_line(m.reason)}")
    return "\n".join(out) + "\n"
