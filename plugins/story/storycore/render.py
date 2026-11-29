"""The story text as a Markdown file."""


def to_markdown(text, prompt):
    """Returns (markdown, body words). The title is a `TITLE:` or `# ` first line, else the prompt's first words."""
    lines = text.strip().splitlines()
    title = None
    if lines:
        first = lines[0].strip()
        if first.upper().startswith("TITLE:"):
            title, lines = first[6:].strip().strip("*# ").strip(), lines[1:]
        elif first.startswith("# "):
            title, lines = first[2:].strip(), lines[1:]
    body = "\n".join(lines).strip()
    if not body:
        return None, 0
    if not title:
        title = " ".join(prompt.split()[:6]).title()
    return f"# {title}\n\n{body}\n", len(body.split())
