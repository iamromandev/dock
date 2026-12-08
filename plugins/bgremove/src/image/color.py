"""Reading the --bg colour: #rgb, #rrggbb or a CSS colour name. Alpha forms and functions (rgb(), hsl()) are not taken."""

import re

from PIL import ImageColor

HEX = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
NAME = re.compile(r"[A-Za-z]+")


def parse(text):
    """`text` as an (r, g, b) tuple, else ValueError."""
    if not (HEX.fullmatch(text) or NAME.fullmatch(text)):
        raise ValueError(f"not a colour: {text}")
    rgb = ImageColor.getrgb(text)  # ValueError for an unknown name
    return rgb[0], rgb[1], rgb[2]
