"""Size, shape and direction of an upright image."""

from PIL import Image

from image.errors import Refused
from image.load import MAX_PIXELS

TURNS = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}  # Pillow turns left


def resize(img, size, enlarge):
    """`img` in the size (longest side, width, height), of which only the wanted ones are given. With a width and a
    height it is scaled to cover them, and the overhang is cut evenly."""
    longest, width, height = size
    if width and height:
        if (width > img.width or height > img.height) and not enlarge:
            raise Refused("small")
        return _scaled(img, (width, height), _middle(img, (width, height)))
    if longest:
        width, height = (longest, None) if img.width >= img.height else (None, longest)
    now, wanted = (img.width, width) if width else (img.height, height)
    if wanted == now or (wanted > now and not enlarge):
        return img
    return _scaled(img, (width or _part(img.width, wanted, now), height or _part(img.height, wanted, now)))


def crop_shape(img, shape):
    """The largest area of the shape (width, height), from the middle of `img`."""
    width, height = (max(1, round(side)) for side in _cover(img, shape))
    left, top = (img.width - width) // 2, (img.height - height) // 2
    return img.crop((left, top, left + width, top + height))


def crop_box(img, box):
    """The pixels of the box (x, y, width, height), counted from the top left."""
    x, y, width, height = box
    if x < 0 or y < 0 or width < 1 or height < 1 or x + width > img.width or y + height > img.height:
        raise Refused("box")
    return img.crop((x, y, x + width, y + height))


def turn(img, degrees):
    """`img` turned clockwise by 90, 180 or 270 degrees."""
    return img.transpose(TURNS[degrees])


def _part(side, wanted, now):
    return max(1, round(side * wanted / now))


def _cover(img, shape):
    """Width and height of the largest area of `shape` in `img`. One of them is the whole side, exactly."""
    width, height = shape
    if img.width * height >= img.height * width:
        return img.height * width / height, img.height
    return img.width, img.width * height / width


def _middle(img, shape):
    width, height = _cover(img, shape)
    left, top = (img.width - width) / 2, (img.height - height) / 2
    return left, top, min(left + width, img.width), min(top + height, img.height)


def _scaled(img, size, box=None):
    if size[0] * size[1] > MAX_PIXELS:
        raise Refused("pixels")
    return img.resize(size, Image.Resampling.LANCZOS, box=box)
