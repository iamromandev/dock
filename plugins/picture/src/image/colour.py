"""Colours that a file describes without a colour profile: by the numbers of the standard H.273, or in a PNG by a gamma."""

import struct

from image import boxes

UNSAID = 2  # what H.273 calls unspecified
SRGB_PRIMARIES, P3_PRIMARIES, SRGB_TRANSFER = 1, 12, 13
NEAR_SRGB = {1, UNSAID, 4, 6, SRGB_TRANSFER, 14, 15}  # the curves of ordinary screens and of video that isn't HDR
OTHER = (0, 0)  # something else, that has no numbers

GAMMA, PRIMARIES = 0.45455, (0.3127, 0.329, 0.64, 0.33, 0.3, 0.6, 0.15, 0.06)  # of sRGB, as a PNG says it


def described(img, file):
    """(primaries, transfer) of an image that was opened from `file` but not decoded, or None when nothing is said."""
    if img.format == "HEIF":
        said = img.info.get("nclx_profile") or {}
        return said.get("color_primaries", UNSAID), said.get("transfer_characteristics", UNSAID)
    if img.format not in ("AVIF", "PNG"):
        return None
    at = file.tell()
    try:
        file.seek(0)
        return boxes.colours(file.read()) if img.format == "AVIF" else _of_png(img, file)
    finally:
        file.seek(at)


def _of_png(img, file):
    file.seek(8)
    while len(head := file.read(8)) == 8 and head[4:] != b"IDAT":
        if head[4:] == b"cICP":
            primaries, transfer = file.read(2)
            return primaries, transfer
        file.seek(int.from_bytes(head[:4]) + 4, 1)
    if "srgb" in img.info:
        return None
    gamma, primaries = img.info.get("gamma", GAMMA), img.info.get("chromaticity", PRIMARIES)
    near = abs(gamma - GAMMA) < 0.02 and all(abs(a - b) < 0.005 for a, b in zip(primaries, PRIMARIES, strict=True))
    return None if near else OTHER


def profile(said):
    """(a colour profile or None, whether the colours are lost) for what `described` found."""
    primaries, transfer = said or (UNSAID, UNSAID)
    if (primaries, transfer) == (P3_PRIMARIES, SRGB_TRANSFER):
        return _display_p3(), False
    return None, primaries not in (SRGB_PRIMARIES, UNSAID) or transfer not in NEAR_SRGB


def _fixed(*values):
    return struct.pack(f">{len(values)}i", *(round(value * 65536) for value in values))


def _text(text):
    data = text.encode("utf-16-be")
    return b"mluc" + struct.pack(">4xII4sII", 1, 12, b"enUS", len(data), 28) + data


def _display_p3():
    """A colour profile (ICC version 4) of Display P3: the red, green and blue of P3 with the curve of sRGB."""
    white = _fixed(0.9642, 1, 0.8249)
    curve = b"para" + struct.pack(">4xH2x", 3) + _fixed(2.4, 1 / 1.055, 0.055 / 1.055, 1 / 12.92, 0.04045)
    tags = {
        b"desc": _text("Display P3"), b"cprt": _text("Public domain"), b"wtpt": b"XYZ \0\0\0\0" + white,
        b"chad": b"sf32\0\0\0\0" + _fixed(1.04788, 0.02292, -0.0502, 0.02959, 0.99048, -0.01706, -0.00923, 0.01508, 0.75168),
        b"rXYZ": b"XYZ \0\0\0\0" + _fixed(0.51512, 0.2412, -0.00105),
        b"gXYZ": b"XYZ \0\0\0\0" + _fixed(0.29198, 0.69225, 0.04189),
        b"bXYZ": b"XYZ \0\0\0\0" + _fixed(0.1571, 0.06657, 0.78407),
        b"rTRC": curve, b"gTRC": curve, b"bTRC": curve,
    }
    at, table, body = 128 + 4 + 12 * len(tags), struct.pack(">I", len(tags)), b""
    for name, data in tags.items():
        table += name + struct.pack(">II", at + len(body), len(data))
        body += data.ljust(-(-len(data) // 4) * 4, b"\0")
    head = struct.pack(">I4xI", at + len(body), 0x04300000) + b"mntrRGB XYZ " + struct.pack(">6H", 2026, 1, 1, 0, 0, 0)
    return (head + b"acsp" + bytes(28) + white).ljust(128, b"\0") + table + body
