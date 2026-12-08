"""The bgremove command: checks the image, has the server cut out the subject and writes <name>.nobg.png with a
transparent background. Structure after plugins/denoise's run.py (checks, worker, client, part + link)."""

import io
import os

from PIL import Image

from clients import client
from files import names, output
from image import color, compose, icc, load
from plugkit import cancel, net, rpc, ui
from plugkit.cancel import Cancelled, Failure
from plugkit.files import resolve_source

DEFAULT_URL = "http://host.docker.internal:7868"
MAX_SIDE = 2048  # the longest side of the copy that goes to the server
EMPTY_SHARE = 0.005  # a mask with less foreground than this is probably a miss
MIN_BLUR, MAX_BLUR = 1, 100
USAGE = -32602  # the host answers a usage error with this code, not a plain failure


def options(inputs, ctx):
    """The background mode as (kind, value): ("cutout", None), ("color", rgb), ("image", path) or ("blur", radius).
    Raises Failure (a usage error) for a bad combination or value, before any work."""
    bg, blur = inputs.get("bg"), inputs.get("blur")
    if bg is not None and blur is not None:
        raise Failure("bgremove: --bg and --blur cannot be used together", USAGE)
    if blur is not None:
        if isinstance(blur, bool) or not isinstance(blur, int) or not MIN_BLUR <= blur <= MAX_BLUR:
            raise Failure(f"bgremove: --blur takes a whole number from {MIN_BLUR} to {MAX_BLUR}", USAGE)
        return "blur", blur
    if bg is None:
        return "cutout", None
    if not isinstance(bg, str) or not bg:
        raise Failure("bgremove: --bg takes a colour or an image name", USAGE)
    try:
        return "color", color.parse(bg)
    except ValueError:
        pass
    root = ctx.in_dir or ctx.work
    exists = bool(root) and os.path.lexists(os.path.join(root, bg))
    if exists and os.path.splitext(bg)[1].lower() not in names.SUPPORTED:
        raise Failure(f"bgremove: --bg {bg}: only {'/'.join(names.SUPPORTED)} can be a background", USAGE)
    if not exists:
        raise Failure(f"bgremove: --bg {bg} is not a colour, and no image named {bg} in the in folder", USAGE)
    return "image", resolve_source(bg, ctx.in_dir, ctx.work, "bgremove")


def foreground_share(mask):
    """The share of the mask's pixels above 127."""
    hist = mask.histogram()
    return sum(hist[128:]) / max(1, sum(hist))


def produce(ctx, src, base, final, again, mode=("cutout", None)):
    """Runs in a thread: load, ask the server, compose and write. Returns the result dict."""
    call = ctx.call

    def check():
        if call.cancelled():
            raise Cancelled()

    ui.bar(0)
    kind, value = mode
    loaded = load.open_image(src)
    for warning in loaded.warnings:
        ui.say("warn", warning)
    check()
    small = loaded.img
    if max(small.size) > MAX_SIDE:
        small = small.copy()
        small.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)  # a downscale: BICUBIC is only for the mask upscale
    buf = io.BytesIO()
    small.save(buf, "PNG", compress_level=1)
    ui.bar(10)
    check()
    mask = client.mask(base, buf.getvalue(), small.size, ctx.call)
    del buf
    ui.bar(80)
    check()
    if foreground_share(mask) < EMPTY_SHARE:
        ui.say("warn", "no subject was found (under 0.5% of the image); the result is almost fully transparent")
    # Memory at 50 MP: the upright RGB image is 150 MB and the RGBA result 200 MB. The copy sent to the server and
    # the loader's image are released before the result is encoded, so only the result (and its PNG) stay.
    profile = loaded.icc
    if kind == "color":
        result = compose.over_color(loaded.img, mask, icc.color(value, profile))
    elif kind == "image":
        # The backdrop is opened only now (after the server answered), fitted to the frame and released before the
        # composite, so the original and the composite never coexist. Peak: subject + mask + fitted backdrop + result.
        backdrop = load.open_image(value)
        for warning in backdrop.warnings:
            ui.say("warn", warning)
        check()
        fitted = compose.cover(backdrop.img, loaded.img.size)
        fitted = icc.convert(fitted, backdrop.icc, profile)
        del backdrop
        check()
        result = compose.over_image(loaded.img, mask, fitted)
        del fitted
    elif kind == "blur":
        result = compose.over_blur(loaded.img, mask, value)
    else:
        result = compose.cutout(loaded.img, mask)
    del loaded, small, mask
    check()
    # The long encode runs in memory: no .part exists while a cancel may leave this thread behind (the answer does
    # not wait for it). The part is only created for the quick write and removed in the finally.
    encoded = io.BytesIO()
    ext = os.path.splitext(final)[1].lower()
    if ext in (".jpg", ".jpeg"):
        result.save(encoded, "JPEG", quality=92, optimize=True, subsampling=0, icc_profile=profile)
    elif ext == ".webp":
        result.save(encoded, "WEBP", quality=90, icc_profile=profile)
    else:
        result.save(encoded, "PNG", icc_profile=profile)
    del result
    check()
    part = output.make_part(ctx.cwd, final)
    try:
        with open(part, "wb") as f:
            f.write(encoded.getbuffer())
        del encoded
        path = output.publish(part, final, call, again)
    finally:
        output.remove(part)  # a no-op after publish, which has removed it
    ui.bar(100, done=True)
    ui.say("info", f"wrote {os.path.basename(path)}")
    return {"file": path}


def run(inputs, ctx):
    source = rpc.require_str(inputs, "image")
    override = inputs.get("output") or None
    if not isinstance(override, str | None):
        raise Failure("output must be a string", USAGE)
    name = os.path.basename(source.rstrip("/")) or "image"
    in_ext = names.extension(name)
    mode = options(inputs, ctx)
    out_ext = names.output_extension(in_ext, mode[0] != "cutout")
    base = (os.environ.get(client.URL_VAR) or DEFAULT_URL).rstrip("/")
    net.check_url(base, client.URL_VAR)
    src = resolve_source(source, ctx.in_dir, ctx.work, "bgremove")
    stem = os.path.splitext(name)[0]

    def again():
        return names.output(stem, out_ext, ctx.cwd, override)

    args = (ctx, src, base, again(), again, mode)
    return cancel.run_worker(produce, args, ctx.call, "bgremove")
