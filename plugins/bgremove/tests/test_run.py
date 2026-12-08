"""The bgremove command over stdio against a stand-in server that answers a gradient mask."""


import types
from typing import cast

import pytest
from PIL import Image, JpegImagePlugin

from commands import run
from conftest import FakeServer, gradient, swapped_profile
from plugkit import cancel


def ok(h, answer):
    assert answer["result"]["exit_code"] == 0, h.said()


def refused(h, answer):
    return "error" in answer or answer["result"]["exit_code"] != 0


def jpeg(path, size=(120, 80)):
    Image.new("RGB", size, (200, 30, 30)).save(path, "JPEG", quality=95)


def test_a_jpeg_becomes_a_transparent_png_with_the_masks_alpha(host):
    h = host()
    jpeg(h.inn / "a.jpg")
    ok(h, h.run({"image": "a.jpg"}))
    assert h.files() == ["a.nobg.png"]  # no .part
    out = Image.open(h.cwd / "a.nobg.png")
    assert (out.mode, out.size) == ("RGBA", (120, 80))
    assert out.getchannel("A").tobytes() == gradient(120, 80).tobytes()
    assert h.leftovers() == []


def test_a_big_image_is_downscaled_for_the_server_and_the_mask_scaled_back(host):
    h = host()
    Image.new("RGB", (3000, 1500), (0, 90, 0)).save(h.inn / "big.png")
    ok(h, h.run({"image": "big.png"}))
    assert h.server and h.server.sizes == [(2048, 1024)]
    out = Image.open(h.cwd / "big.nobg.png")
    assert out.size == (3000, 1500)
    expected = gradient(2048, 1024).resize((3000, 1500), Image.Resampling.BICUBIC)
    assert out.getchannel("A").tobytes() == expected.tobytes()


def test_an_unsupported_extension_is_refused_without_calling_the_server(host):
    h = host()
    Image.new("RGB", (80, 80)).save(h.inn / "a.gif")
    assert refused(h, h.run({"image": "a.gif"}))
    assert ".png" in h.said() and h.files() == [] and h.server and h.server.calls == 0


def test_an_existing_cutout_is_never_overwritten(host):
    h = host()
    jpeg(h.inn / "a.jpg")
    (h.cwd / "a.nobg.png").write_bytes(b"mine")
    ok(h, h.run({"image": "a.jpg"}))
    assert h.files() == ["a.nobg-2.png", "a.nobg.png"]
    assert (h.cwd / "a.nobg.png").read_bytes() == b"mine"


def test_the_output_name_is_used_with_a_png_extension(host):
    h = host()
    jpeg(h.inn / "a.jpg")
    ok(h, h.run({"image": "a.jpg", "output": "me"}))
    assert h.files() == ["me.png"]


def test_a_60_megapixel_image_is_refused_before_the_server_is_called(host):
    h = host()
    Image.new("1", (10000, 6000)).save(h.inn / "huge.png")
    assert refused(h, h.run({"image": "huge.png"}))
    assert "megapixel" in h.said() and h.files() == [] and h.server and h.server.calls == 0


def test_a_failing_server_leaves_no_output_part_or_temp_file(host):
    h = host(fail=True)
    jpeg(h.inn / "a.jpg")
    assert refused(h, h.run({"image": "a.jpg"}))
    assert "engine broke" in h.said()
    assert h.files() == [] and h.leftovers() == []


def test_a_busy_server_is_retried(host):
    h = host(busy=1)
    jpeg(h.inn / "a.jpg")
    ok(h, h.run({"image": "a.jpg"}))
    assert h.files() == ["a.nobg.png"]


def test_an_unreachable_server_names_the_url_variable(host):
    h = host(url="http://127.0.0.1:1")
    jpeg(h.inn / "a.jpg")
    assert refused(h, h.run({"image": "a.jpg"}))
    assert "DOCK_BGREMOVE_URL" in h.said() and h.files() == []


def test_a_near_empty_mask_warns_but_still_writes(host):
    h = host(blank=True)
    jpeg(h.inn / "a.jpg")
    ok(h, h.run({"image": "a.jpg"}))
    assert any("no subject" in m for m in h.logs("warn"))
    assert h.files() == ["a.nobg.png"]


def red(path, size=(120, 80)):
    Image.new("RGB", size, (10, 200, 10)).save(path)


def test_bg_colour_fills_where_the_mask_is_zero(host):
    h = host()
    red(h.inn / "a.png")
    ok(h, h.run({"image": "a.png", "bg": "#ff0000"}))
    out = Image.open(h.cwd / "a.nobg.png")
    assert out.mode == "RGB" and out.getpixel((0, 40)) == (255, 0, 0)  # mask 0 at the left edge
    assert out.getpixel((119, 40)) == (10, 200, 10)  # mask 255 at the right edge


def test_bg_image_is_centre_cropped_to_the_frame(host):
    h = host()
    red(h.inn / "a.png")
    bg = Image.new("RGB", (400, 80))
    bg.paste((0, 0, 255), (0, 0, 200, 80))
    bg.paste((255, 255, 0), (200, 0, 400, 80))
    bg.save(h.inn / "bg.jpg", quality=100, subsampling=0)
    ok(h, h.run({"image": "a.png", "bg": "bg.jpg"}))
    out = Image.open(h.cwd / "a.nobg.png")
    assert out.size == (120, 80)
    r, _, b = cast(tuple[int, int, int], out.getpixel((0, 40)))
    assert b > 200 and r < 60  # the crop starts at x=140 of 400: still the blue half


def test_bg_that_is_neither_colour_nor_file_names_both_readings(host):
    h = host()
    red(h.inn / "a.png")
    assert refused(h, h.run({"image": "a.png", "bg": "nope"}))
    assert "not a colour" in h.said() and "no image named nope" in h.said()
    assert h.files() == [] and h.server and h.server.calls == 0


def test_bg_with_an_unsupported_extension_says_so(host):
    h = host()
    red(h.inn / "a.png")
    Image.new("RGB", (80, 80)).save(h.inn / "bg.gif")
    assert refused(h, h.run({"image": "a.png", "bg": "bg.gif"}))
    assert ".png/.jpg/.jpeg/.webp" in h.said() and "no image named" not in h.said()
    assert h.files() == [] and h.server and h.server.calls == 0


def test_bg_may_be_the_input_file_itself(host):
    h = host()
    red(h.inn / "a.png")
    ok(h, h.run({"image": "a.png", "bg": "a.png"}))
    assert Image.open(h.cwd / "a.nobg.png").size == (120, 80)


def test_a_transparent_bg_image_shows_white_where_it_is_transparent(host):
    h = host()
    red(h.inn / "a.png")
    Image.new("RGBA", (120, 80), (0, 0, 0, 0)).save(h.inn / "bg.png")
    ok(h, h.run({"image": "a.png", "bg": "bg.png"}))
    assert Image.open(h.cwd / "a.nobg.png").getpixel((0, 40)) == (255, 255, 255)


@pytest.mark.parametrize("bg", ["#ff0000", "bg.png"])
def test_a_background_is_converted_into_the_subjects_profile(host, bg):
    profile = swapped_profile()
    h = host()
    Image.new("RGB", (120, 80), (10, 200, 10)).save(h.inn / "a.png", icc_profile=profile)
    Image.new("RGB", (120, 80), (255, 0, 0)).save(h.inn / "bg.png")  # no profile: sRGB
    ok(h, h.run({"image": "a.png", "bg": bg}))
    out = Image.open(h.cwd / "a.nobg.png")
    assert out.info.get("icc_profile") == profile
    assert out.getpixel((0, 40)) != (255, 0, 0)  # the sRGB red was converted, not copied


def test_a_bg_profile_is_converted_to_srgb_for_a_subject_without_one(host):
    h = host()
    red(h.inn / "a.png")
    Image.new("RGB", (120, 80), (255, 0, 0)).save(h.inn / "bg.png", icc_profile=swapped_profile())
    ok(h, h.run({"image": "a.png", "bg": "bg.png"}))
    assert Image.open(h.cwd / "a.nobg.png").getpixel((0, 40)) != (255, 0, 0)


def test_bg_outside_the_in_folder_is_refused(host, tmp_path):
    h = host()
    red(h.inn / "a.png")
    red(tmp_path / "x.jpg")
    (h.inn / "link.jpg").symlink_to(tmp_path / "x.jpg")
    for bg in ("../x.jpg", "link.jpg"):
        assert refused(h, h.run({"image": "a.png", "bg": bg}))
    assert h.files() == [] and h.server and h.server.calls == 0


def test_the_output_keeps_the_input_format_with_a_background(host):
    h = host()
    jpeg(h.inn / "a.jpg")
    Image.new("RGB", (120, 80), "blue").save(h.inn / "b.webp")
    ok(h, h.run({"image": "a.jpg", "bg": "white"}))
    ok(h, h.run({"image": "b.webp", "bg": "white"}))
    assert h.files() == ["a.nobg.jpg", "b.nobg.webp"]
    assert JpegImagePlugin.get_sampling(cast(JpegImagePlugin.JpegImageFile, Image.open(h.cwd / "a.nobg.jpg"))) == 0  # 4:4:4
    assert Image.open(h.cwd / "a.nobg.jpg").format == "JPEG" and Image.open(h.cwd / "b.nobg.webp").format == "WEBP"


def test_an_output_name_with_another_extension_is_a_usage_error(host):
    h = host()
    jpeg(h.inn / "a.jpg")
    assert refused(h, h.run({"image": "a.jpg", "bg": "white", "output": "o.png"}))
    assert h.files() == [] and h.server and h.server.calls == 0


def test_blur_keeps_the_subject_and_blurs_the_rest(host):
    h = host()
    img = Image.new("RGB", (200, 80))
    for x in range(200):
        img.paste((0, 0, 0) if x // 2 % 2 else (255, 255, 255), (x, 0, x + 1, 80))
    img.save(h.inn / "a.png")
    ok(h, h.run({"image": "a.png", "blur": 20}))
    out = Image.open(h.cwd / "a.nobg.png")
    assert out.mode == "RGB"
    assert out.getpixel((199, 40)) == img.getpixel((199, 40))  # mask 255
    assert out.crop((0, 0, 20, 80)).tobytes() != img.crop((0, 0, 20, 80)).tobytes()
    r, _, _ = cast(tuple[int, int, int], out.getpixel((10, 40)))
    assert 100 < r < 156  # 2 px black and white stripes blur to mid gray


def test_blur_with_bg_or_out_of_range_is_a_usage_error(host):
    h = host()
    jpeg(h.inn / "a.jpg")
    for extra in ({"blur": 5, "bg": "white"}, {"blur": 0}, {"blur": 101}):
        assert refused(h, h.run({"image": "a.jpg", **extra}))
        assert h.said()
    assert h.files() == [] and h.server and h.server.calls == 0


def test_the_icc_profile_is_written_to_the_output(host):
    from PIL import ImageCms

    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    h = host()
    Image.new("RGB", (100, 100), "red").save(h.inn / "a.png", icc_profile=profile)
    ok(h, h.run({"image": "a.png"}))
    assert Image.open(h.cwd / "a.nobg.png").info.get("icc_profile") == profile


def test_a_cancel_while_the_server_works_answers_cancelled_and_leaves_nothing(host):
    h = host(delay=3)
    jpeg(h.inn / "a.jpg")
    answer = h.run({"image": "a.jpg"}, cancel_in_flight=True)
    assert answer["error"]["code"] == -32800
    assert h.files() == [] and h.leftovers() == []


def test_a_cancel_during_the_png_save_leaves_no_part_file(tmp_path, monkeypatch):
    server = FakeServer()
    cwd = tmp_path / "out"
    cwd.mkdir()
    src = tmp_path / "a.png"
    Image.new("RGB", (120, 80), "red").save(src)
    seen = []
    real_save = Image.Image.save

    def save(self, *args, **kw):
        if self.mode == "RGBA":  # the long write of the result: a cancel arrives and the worker is not waited for
            seen.append(sorted(p.name for p in cwd.iterdir()))
            cancel.cancelled.set()
        return real_save(self, *args, **kw)

    monkeypatch.setattr(Image.Image, "save", save)
    ctx = types.SimpleNamespace(call=cancel.Call(), cwd=str(cwd))
    final = str(cwd / "a.nobg.png")
    try:
        with pytest.raises(cancel.Cancelled):
            run.produce(ctx, str(src), server.url, final, lambda: final)
    finally:
        cancel.cancelled.clear()
        server.close()
    assert seen == [[]]  # nothing was on disk while the result was being encoded
    assert list(cwd.iterdir()) == []


def test_a_cancel_after_the_mask_stops_before_compositing_and_the_bg_loads_after_the_server(tmp_path, monkeypatch):
    server = FakeServer()
    cwd = tmp_path / "out"
    cwd.mkdir()
    src, bg = tmp_path / "a.png", tmp_path / "bg.png"
    Image.new("RGB", (120, 80), "red").save(src)
    Image.new("RGB", (200, 100), "blue").save(bg)
    events = []
    real_open, real_mask, real_cover = run.load.open_image, run.client.mask, run.compose.cover

    def open_image(path):
        events.append(("open", path))
        return real_open(path)

    def mask(*args, **kw):
        events.append(("mask",))
        return real_mask(*args, **kw)

    def cover(img, size):
        cancel.cancelled.set()  # a cancel arrives while the backdrop is being fitted
        return real_cover(img, size)

    monkeypatch.setattr(run.load, "open_image", open_image)
    monkeypatch.setattr(run.client, "mask", mask)
    monkeypatch.setattr(run.compose, "cover", cover)
    monkeypatch.setattr(run.compose, "over_image", lambda *a: events.append(("composite",)))
    ctx = types.SimpleNamespace(call=cancel.Call(), cwd=str(cwd))
    final = str(cwd / "a.nobg.png")
    try:
        with pytest.raises(cancel.Cancelled):
            run.produce(ctx, str(src), server.url, final, lambda: final, ("image", str(bg)))
    finally:
        cancel.cancelled.clear()
        server.close()
    assert events == [("open", str(src)), ("mask",), ("open", str(bg))]  # the backdrop opens after the server answered
    assert list(cwd.iterdir()) == []
