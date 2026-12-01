"""Adapter for baidu/Unlimited-OCR-2 on Apple MPS: load() once, then read_page(png) -> Markdown.

Only this module imports torch and transformers, and only inside functions, so importing it is cheap.
See README.md ("Spike findings") for why the triton stub and the .cuda() patch are needed.
"""

import contextlib
import gc
import importlib.machinery
import io
import os
import re
import sys
import threading
import types
import warnings

NAME = "baidu/Unlimited-OCR-2"
# The repo ships Python that runs on load (trust_remote_code), so it is pinned to a reviewed commit.
REVISION = "cb16b920ec2249c4b280f3aa67942e00b5099122"
MAX_PIXELS = 40_000_000
MAX_SIDE = 10_000
PROMPT = "Multi page parsing."  # the card's prompt; also used for a single page
_lock = threading.Lock()
_state = None  # (tokenizer, model) once loaded
_BLOCK = re.compile(r"([\w-]+)(?:<LEVEL(\d*)>)?(?:\[[^\]]*\])?<FORK>(.*)", re.DOTALL)


class _TooBig(ValueError):
    pass


def _stub_triton():
    """The remote code imports triton (CUDA kernels, never run on MPS); macOS has none, so register a stub."""
    if "triton" in sys.modules:
        return
    tr = types.ModuleType("triton")
    tl = types.ModuleType("triton.language")
    tr.__spec__ = importlib.machinery.ModuleSpec("triton", None)
    tl.__spec__ = importlib.machinery.ModuleSpec("triton.language", None)
    tr.__path__ = []
    setattr(tr, "jit", lambda *a, **k: a[0] if a and callable(a[0]) else (lambda f: f))  # noqa: B010
    setattr(tl, "constexpr", object)  # noqa: B010
    setattr(tr, "language", tl)  # noqa: B010
    sys.modules["triton"], sys.modules["triton.language"] = tr, tl


def load():
    """Load the tokenizer and model onto MPS once and return (tokenizer, model); later calls return at once."""
    global _state
    with _lock:
        if _state is None:
            _state = _load()
        return _state


def _load():
    import torch
    import torchvision  # noqa: F401  # imported before the stub: torch._dynamo probes triton
    from transformers import AutoModel, AutoTokenizer

    if not torch.backends.mps.is_available():
        raise RuntimeError("MPS is not available")
    _stub_triton()
    torch.Tensor.cuda = lambda self, *a, **k: self.to("mps")  # the remote code hard-codes .cuda()
    tok = AutoTokenizer.from_pretrained(NAME, revision=REVISION, trust_remote_code=True)
    model = AutoModel.from_pretrained(
        NAME, revision=REVISION, trust_remote_code=True, use_safetensors=True, torch_dtype=torch.bfloat16
    )
    return tok, model.eval().to("mps")


def to_markdown(raw):
    """Turn the model's tagged blocks (<BLOCK>type<LEVELn>[bbox]<FORK>text) into Markdown."""
    parts = []
    for chunk in raw.replace("<PAGE>", "").split("<BLOCK>"):
        m = _BLOCK.fullmatch(chunk.strip())
        text = (m.group(3) if m else chunk).replace("<FORK>", " ").strip()
        if not text:
            continue
        if m and m.group(1) == "title":
            level = int(m.group(2)[:2] or 1)  # two digits at most: no huge int()
            text = "#" * max(1, min(level, 6)) + " " + text
        parts.append(text)
    return "\n\n".join(parts) + "\n"


def decode(data):
    """Decode PNG or JPEG bytes into an upright RGB image, or raise ValueError("image cannot be decoded").

    Rejects images over MAX_PIXELS or MAX_SIDE from the header, before any pixels are decoded.
    """
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)  # the size check below rejects it
            img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS or max(img.size) > MAX_SIDE:
            raise _TooBig(f"image must have at most {MAX_PIXELS} pixels and {MAX_SIDE} pixels per side")
        img.load()
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "PA", "RGBa", "La") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            flat = Image.new("RGB", rgba.size, "white")
            flat.paste(rgba, mask=rgba.getchannel("A"))
            return flat
        return img.convert("RGB")
    except _TooBig:
        raise
    except (Image.UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as e:
        raise ValueError("image cannot be decoded") from e


def _free_mps_cache():
    import torch

    gc.collect()
    if torch.backends.mps.is_available():
        torch.mps.empty_cache()


def read_page(image):
    """OCR one decoded page (a PIL image) and return Markdown. Loads the model on first use."""
    tok, model = load()
    # one page at a time (the model is shared); the remote code prints debug lines to stdout
    with _lock, open(os.devnull, "w") as null, contextlib.redirect_stdout(null):
        try:
            raw = model.infer(tok, prompt=PROMPT, image_file=image, eval_mode=True)
        finally:
            _free_mps_cache()
    return to_markdown(raw)
