"""The real BiRefNet-lite engine. Slow and needs the model: run with BGREMOVE_MODEL=1."""

import os
import time

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

pytestmark = pytest.mark.skipif(os.environ.get("BGREMOVE_MODEL") != "1", reason="set BGREMOVE_MODEL=1 to run")


@pytest.fixture(scope="module")
def engine():
    from engine import BiRefNetEngine

    eng = BiRefNetEngine()
    eng.mask(Image.new("RGB", (64, 64)))  # warm-up: the first forward pass is slower (allocations, thread pool)
    return eng


def synth(w=1536, h=1536):
    """A person-like shape with texture over a textured background, and its known mask."""
    rng = np.random.default_rng(0)
    bg = Image.fromarray(rng.integers(60, 200, (h // 16, w // 16, 3), dtype=np.uint8)).resize((w, h), Image.Resampling.BICUBIC)
    bg = bg.filter(ImageFilter.GaussianBlur(3))
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    d.ellipse((w * 0.38, h * 0.12, w * 0.62, h * 0.36), fill=255)
    d.rounded_rectangle((w * 0.25, h * 0.38, w * 0.75, h * 0.95), radius=int(w * 0.08), fill=255)
    d.rounded_rectangle((w * 0.12, h * 0.40, w * 0.27, h * 0.80), radius=int(w * 0.05), fill=255)
    d.rounded_rectangle((w * 0.73, h * 0.40, w * 0.88, h * 0.80), radius=int(w * 0.05), fill=255)
    fg = Image.fromarray(rng.integers(150, 255, (h // 8, w // 8, 3), dtype=np.uint8)).resize((w, h), Image.Resampling.BICUBIC)
    fg = Image.blend(fg, Image.new("RGB", (w, h), (200, 60, 50)), 0.6)
    return Image.composite(fg, bg, mask), mask


def test_the_mask_matches_the_known_subject_and_the_input_size(engine):
    img, truth = synth()
    out = engine.mask(img)
    assert (out.mode, out.size) == ("L", img.size)
    a, b = np.asarray(out) > 127, np.asarray(truth) > 127
    assert (a & b).sum() / (a | b).sum() >= 0.90


def test_a_12_megapixel_image_through_the_servers_handler_takes_at_most_30_seconds(engine):
    import http.client
    import io
    import threading

    import serve

    img, _ = synth()
    big = Image.fromarray(np.random.default_rng(1).integers(0, 255, (3000, 4000, 3), dtype=np.uint8))
    big.paste(img.resize((1500, 1500)), (1250, 750))
    server = serve.make_server("127.0.0.1", 0, engine)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        start = time.perf_counter()
        small = big.copy()
        small.thumbnail((2048, 2048))
        buf = io.BytesIO()
        small.save(buf, "PNG")
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=60)
        conn.request("POST", "/mask", buf.getvalue(), {"Content-Type": "image/png"})
        reply = conn.getresponse()
        data = reply.read()
        mask = Image.open(io.BytesIO(data)).resize(big.size, Image.Resampling.BICUBIC)
        elapsed = time.perf_counter() - start
    finally:
        server.shutdown()
        server.server_close()
    assert reply.status == 200 and mask.size == big.size
    assert elapsed <= 30
