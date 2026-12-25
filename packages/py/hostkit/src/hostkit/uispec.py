"""[commands.ui]: how a client draws a command's form. Checked when the manifest is loaded; what clients get holds
only known keys and widgets, so that a manifest written for a newer dock still installs."""

from __future__ import annotations

from hostkit.cleantext import sanitize
from hostkit.inputs import InputSpec

MAX_TEXT = 64
MAX_HELP = 300
MAX_CHOICES = 256
WIDGETS = ("multiline", "slider", "choice")
_INT64 = range(-(2**63), 2**63)  # clients read the numbers as 64 bits


def ui_from_toml(command: str, raw: object, inputs: list[InputSpec] | None) -> dict | None:
    """The command's checked `ui` section with its fields in the order of the inputs; None when nothing is left.
    ValueError names the command and, for a field, the field."""

    def fail(reason: str) -> ValueError:
        return ValueError(f"command '{command}': ui: {reason}")

    if not isinstance(raw, dict):
        raise fail("must be a table")
    out: dict = {}
    for key in ("title", "submit"):
        if key in raw:
            out[key] = _text(raw[key], f"'{key}'", MAX_TEXT, fail)
    fields = raw.get("fields", {})
    if not isinstance(fields, dict):
        raise fail("'fields' must be a table")
    specs = {s.name: s for s in inputs or []}
    clean = {name: _field(command, name, keys, specs) for name, keys in fields.items()}
    ordered = {name: clean[name] for name in specs if clean.get(name)}
    if ordered:
        out["fields"] = ordered
    return out or None


def _text(value: object, what: str, limit: int, fail) -> str:
    if not isinstance(value, str):
        raise fail(f"{what} must be a string")
    if not value.strip() or len(value) > limit:
        raise fail(f"{what} must have 1 to {limit} characters, not only whitespace")
    if sanitize(value) != value:
        raise fail(f"{what} must not hold control or bidi characters")
    return value


def _field(command: str, name: str, raw: object, specs: dict[str, InputSpec]) -> dict:
    def fail(reason: str) -> ValueError:
        return ValueError(f"command '{command}': ui field '{sanitize(name)}': {reason}")

    if not specs:
        raise fail("the command declares no inputs")
    spec = specs.get(name)
    if spec is None:
        raise fail("the command has no input of that name")
    if not isinstance(raw, dict):
        raise fail("must be a table")
    out: dict = {}
    for key, limit in (("label", MAX_TEXT), ("help", MAX_HELP), ("group", MAX_TEXT)):
        if key in raw:
            out[key] = _text(raw[key], f"'{key}'", limit, fail)
    for key in ("min", "max", "step"):
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, int) or value not in _INT64:
            raise fail(f"'{key}' must be a 64-bit integer")
        if spec.type != "int":
            raise fail(f"'{key}' needs an int input")
        out[key] = value
    low, high = out.get("min"), out.get("max")
    if low is not None and high is not None and low >= high:
        raise fail("'min' must be below 'max'")
    if out.get("step", 1) < 1:
        raise fail("'step' must be at least 1")
    if "choices" in raw:
        out["choices"] = _choices(raw["choices"], spec, fail)

    widget = raw.get("widget")
    if "widget" in raw and not isinstance(widget, str):
        raise fail("'widget' must be a string")
    if widget == "slider" and (low is None or high is None or spec.default is None):
        raise fail("a slider needs 'min', 'max' and a default on the input")
    if widget == "choice" and "choices" not in out:
        raise fail("a choice needs 'choices'")
    if widget == "multiline" and spec.type != "string":
        raise fail("multiline needs a string input")
    if widget in WIDGETS:
        out["widget"] = widget

    default = spec.default
    if default is not None:
        if (low is not None and default < low) or (high is not None and default > high):
            raise fail("the input's default is outside 'min' and 'max'")
        if "choices" in out and default not in out["choices"]:
            raise fail("the input's default is not one of 'choices'")
    return out


def _choices(value: object, spec: InputSpec, fail) -> list[str]:
    if not isinstance(value, list):
        raise fail("'choices' must be a list of strings")
    if spec.type != "string":
        raise fail("'choices' needs a string input")
    if not 0 < len(value) <= MAX_CHOICES:
        raise fail(f"'choices' must have 1 to {MAX_CHOICES} entries")
    choices = [_text(c, "each of 'choices'", MAX_TEXT, fail) for c in value]
    if len(set(choices)) != len(choices):
        raise fail("'choices' lists an entry twice")
    return choices
