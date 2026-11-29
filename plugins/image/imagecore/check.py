"""The inputs of the image command: checked before any work is done."""

import os
import time

from dock_plugin import files
from dock_plugin.cancel import Failure

MODELS = ("z-image-turbo",)


def int_in(inputs, key, low, high, default, multiple=1):
    value = inputs.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high or value % multiple:
        step = f", a multiple of {multiple}" if multiple > 1 else ""
        raise Failure(f"{key} must be an integer from {low} to {high}{step}")
    return value


def size_in(inputs, key, low=256, high=2048, default=512, multiple=16):
    """A side in pixels, rounded to the nearest multiple and clamped to [low, high]: a planner's 1080 becomes 1088."""
    value = inputs.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise Failure(f"{key} must be an integer")
    return min(high, max(low, (value + multiple // 2) // multiple * multiple))


def check(inputs, cwd):
    """Returns (request body, output path) or raises Failure (told to the user, exit_code 1)."""
    model = inputs.get("model") or os.environ.get("DOCK_IMAGE_MODEL") or MODELS[0]
    if not isinstance(model, str) or model not in MODELS:
        raise Failure(f"model must be one of {', '.join(MODELS)}")
    body = {
        "prompt": inputs["prompt"],
        "width": size_in(inputs, "width"),
        "height": size_in(inputs, "height"),
        "steps": int_in(inputs, "steps", 1, 50, None),
        "seed": int_in(inputs, "seed", 0, 2**32 - 1, None),
        "model": model,
    }
    name = inputs.get("output") or time.strftime("image-%Y%m%d-%H%M%S.png")
    if not isinstance(name, str):
        raise Failure("output must be a file name in the current folder")
    files.plain_name(name, "output", 240)
    if ".." in name:
        raise Failure("output must be a file name in the current folder")
    if not name.endswith(".png"):
        raise Failure("output must end with .png")
    path = os.path.join(cwd, name)
    files.Outputs.check([path])
    return body, path
