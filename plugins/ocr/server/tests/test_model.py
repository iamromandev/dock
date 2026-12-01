import io
import os
import sys
import threading
import types

import pytest
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import model

RAW = (
    "<PAGE><BLOCK>title<LEVEL1>[78, 61, 418, 96]<FORK>Quarterly Report\n"
    "<BLOCK>text[75, 149, 754, 172]<FORK>The committee met.\n"
    "<BLOCK>title<LEVEL2>[76, 287, 241, 308]<FORK>Action items:\n"
    "<BLOCK>other[78, 320, 562, 412]<FORK>\n"
    "<BLOCK>text[78, 320, 470, 342]<FORK>1. Approve the forecast.\n"
    "<BLOCK>text[77, 355, 482, 377]<FORK>2. Hire two analysts.\n"
)


def encode(img, fmt, **kw):
    buf = io.BytesIO()
    img.save(buf, fmt, **kw)
    return buf.getvalue()


def test_tagged_blocks_become_markdown_headings_and_paragraphs():
    assert model.to_markdown(RAW) == (
        "# Quarterly Report\n\nThe committee met.\n\n## Action items:\n\n1. Approve the forecast.\n\n2. Hire two analysts.\n"
    )


def test_text_without_tags_is_returned_stripped():
    assert model.to_markdown("  plain text \n") == "plain text\n"


@pytest.mark.parametrize(
    ("level", "hashes"),
    [("0", "#"), ("7", "######"), ("99", "######"), ("9" * 5000, "######")],
    ids=["zero", "seven", "99", "huge"],
)
def test_title_level_is_clamped_to_1_through_6(level, hashes):
    assert model.to_markdown(f"<BLOCK>title<LEVEL{level}>[1, 2, 3, 4]<FORK>T") == f"{hashes} T\n"


def test_block_types_may_contain_a_dash():
    out = model.to_markdown("<BLOCK>sub-title<LEVEL2>[1, 2, 3, 4]<FORK>Part one")
    assert out == "Part one\n"


def test_stray_fork_does_not_leak_raw_tags():
    out = model.to_markdown("<BLOCK>text[1, 2, 3, 4]<FORK>one<FORK>two")
    assert "<" not in out
    assert "one" in out
    assert "two" in out


# decode


def test_decode_returns_rgb():
    img = model.decode(encode(Image.new("L", (8, 6), 7), "PNG"))
    assert (img.mode, img.size) == ("RGB", (8, 6))


def test_decode_flattens_transparency_onto_white():
    rgba = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    rgba.putpixel((5, 5), (0, 0, 0, 255))
    img = model.decode(encode(rgba, "PNG"))
    assert img.mode == "RGB"
    assert img.getpixel((0, 0)) == (255, 255, 255)
    assert img.getpixel((5, 5)) == (0, 0, 0)


def test_decode_flattens_palette_transparency_onto_white():
    pal = Image.new("P", (4, 4), 0)
    pal.putpalette([0, 0, 0] * 256)
    img = model.decode(encode(pal, "PNG", transparency=0))
    assert img.getpixel((1, 1)) == (255, 255, 255)


def test_decode_applies_exif_orientation():
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise to display
    img = model.decode(encode(Image.new("RGB", (30, 10), "red"), "JPEG", exif=exif))
    assert img.size == (10, 30)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_decode_truncated_image_is_value_error(fmt):
    data = encode(Image.effect_noise((200, 200), 80).convert("RGB"), fmt)
    with pytest.raises(ValueError, match="image cannot be decoded"):
        model.decode(data[: len(data) // 2])


def test_decode_rejects_too_many_pixels_from_the_header():
    data = encode(Image.new("1", (7000, 7000)), "PNG")  # 49 MP, tiny on disk
    with pytest.raises(ValueError, match="40000000"):
        model.decode(data)


def test_decode_rejects_a_side_over_the_limit():
    data = encode(Image.new("1", (10_001, 1)), "PNG")
    with pytest.raises(ValueError, match="10000"):
        model.decode(data)


def test_decode_limit_makes_pillow_raise_not_warn():
    model.decode(encode(Image.new("L", (2, 2)), "PNG"))
    assert Image.MAX_IMAGE_PIXELS == model.MAX_PIXELS


# loading and inference with a fake torch


class FakeModel:
    def __init__(self, fail=False):
        self.fail, self.stdout_seen = fail, None

    def eval(self):
        return self

    def to(self, device):
        return self

    def infer(self, tok, **kw):
        self.stdout_seen = sys.stdout
        print("debug line")
        if self.fail:
            raise RuntimeError("boom")
        return "<BLOCK>text[1, 2, 3, 4]<FORK>hello"


@pytest.fixture
def fake_torch(monkeypatch):
    log: dict = {"cache": 0, "from_pretrained": []}

    class Tensor:
        pass

    def empty_cache():
        log["cache"] += 1

    torch = types.SimpleNamespace(
        backends=types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: True)),
        mps=types.SimpleNamespace(empty_cache=empty_cache),
        Tensor=Tensor,
        bfloat16="bf16",
    )

    class Auto:
        def __init__(self, name):
            self.name = name

        def from_pretrained(self, *a, **kw):
            log["from_pretrained"].append((self.name, a, kw))
            return FakeModel() if self.name == "model" else "tok"

    transformers = types.SimpleNamespace(AutoModel=Auto("model"), AutoTokenizer=Auto("tok"))
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "torchvision", types.ModuleType("torchvision"))
    monkeypatch.setitem(sys.modules, "transformers", transformers)
    monkeypatch.setattr(model, "_stub_triton", lambda: None)
    monkeypatch.setattr(model, "_state", None)
    return log


def test_both_loaders_get_the_pinned_revision_and_trust_remote_code(fake_torch):
    model.load()
    calls = fake_torch["from_pretrained"]
    assert [c[0] for c in calls] == ["tok", "model"]
    for _, args, kw in calls:
        assert args == (model.NAME,)
        assert kw["revision"] == model.REVISION == "cb16b920ec2249c4b280f3aa67942e00b5099122"
        assert kw["trust_remote_code"] is True


def test_load_runs_once_across_threads_and_returns_the_state(monkeypatch):
    monkeypatch.setattr(model, "_state", None)
    calls, results = [], []

    def slow_load():
        calls.append(1)
        threading.Event().wait(0.1)
        return ("tok", "model")

    monkeypatch.setattr(model, "_load", slow_load)
    threads = [threading.Thread(target=lambda: results.append(model.load())) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(calls) == 1
    assert results == [("tok", "model")] * 5


def test_failing_load_leaves_state_unset_and_the_next_call_retries(monkeypatch):
    monkeypatch.setattr(model, "_state", None)
    outcomes = [RuntimeError("no network"), ("tok", "model")]

    def flaky():
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(model, "_load", flaky)
    with pytest.raises(RuntimeError, match="no network"):
        model.load()
    assert model._state is None
    assert model.load() == ("tok", "model")


def test_read_page_returns_markdown_and_clears_the_mps_cache(fake_torch, capsys):
    out = model.read_page(Image.new("RGB", (4, 4)))
    assert out == "hello\n"
    assert fake_torch["cache"] == 1
    assert "debug line" not in capsys.readouterr().out


def test_failed_inference_restores_stdout_clears_cache_and_releases_the_lock(fake_torch):
    tok, _ = model.load()
    model._state = (tok, FakeModel(fail=True))
    before = sys.stdout
    with pytest.raises(RuntimeError, match="boom"):
        model.read_page(Image.new("RGB", (4, 4)))
    assert sys.stdout is before
    assert fake_torch["cache"] == 1
    assert model._lock.acquire(blocking=False)
    model._lock.release()


def test_cache_clear_is_skipped_when_mps_is_unavailable(fake_torch):
    sys.modules["torch"].backends.mps.is_available = lambda: False
    model._state = ("tok", FakeModel())
    model.read_page(Image.new("RGB", (4, 4)))
    assert fake_torch["cache"] == 0


def test_stub_triton_is_idempotent(monkeypatch):
    monkeypatch.setitem(sys.modules, "triton", None)
    monkeypatch.setitem(sys.modules, "triton.language", None)
    monkeypatch.delitem(sys.modules, "triton")
    monkeypatch.delitem(sys.modules, "triton.language")
    model._stub_triton()
    first = sys.modules["triton"]
    model._stub_triton()
    assert sys.modules["triton"] is first
    assert hasattr(first, "jit")


def test_stub_triton_keeps_an_existing_triton(monkeypatch):
    real = types.ModuleType("triton")
    monkeypatch.setitem(sys.modules, "triton", real)
    model._stub_triton()
    assert sys.modules["triton"] is real
