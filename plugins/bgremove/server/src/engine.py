"""The segmentation engine: BiRefNet-lite behind a small protocol, so the HTTP server can be tested with a fake."""

import os
import sys
import types
from typing import Protocol

from PIL import Image

REPO = "ZhengPeng7/BiRefNet_lite"
REVISION = "aa62cd87eafb9cc43056d08ef3615a14628b831d"  # pins the weights and the remote code
SIZE = 1024  # the side of the square the model sees
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)


class Engine(Protocol):
    name: str

    def mask(self, img: Image.Image) -> Image.Image:
        """An RGB image in, an L mask of the same size out (255 = subject)."""
        ...


def install_kornia_stub():
    """BiRefNet's remote code imports kornia.filters.laplacian for a loss function only, and kornia has no wheel for
    Python 3.15.2. Inference never calls it, so a stub in sys.modules is enough."""
    if "kornia" in sys.modules:
        return
    filters = types.ModuleType("kornia.filters")

    def laplacian(*args, **kwargs):
        raise RuntimeError("kornia is stubbed: only inference is supported")

    filters.laplacian = laplacian  # ty: ignore[unresolved-attribute]
    kornia = types.ModuleType("kornia")
    kornia.filters = filters  # ty: ignore[unresolved-attribute]
    sys.modules["kornia"] = kornia
    sys.modules["kornia.filters"] = filters


def load_pretrained(loader, **kw):
    """The model from the local Hugging Face cache (the same pinned revision), and only when it is not cached from
    the network: a start with the weights on disk makes no request at all. Telemetry stays off either way."""
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    try:
        return loader(REPO, local_files_only=True, **kw)
    except OSError:  # transformers says OSError for a model that is not in the cache
        return loader(REPO, local_files_only=False, **kw)


class BiRefNetEngine:
    """BiRefNet-lite in float32 on the CPU, loaded once."""

    name = "birefnet-lite"

    def __init__(self):
        install_kornia_stub()
        import torch
        from transformers import AutoModelForImageSegmentation

        threads = os.environ.get("BGREMOVE_THREADS")
        if threads and threads.isdigit() and int(threads) > 0:
            torch.set_num_threads(int(threads))
        model = load_pretrained(
            AutoModelForImageSegmentation.from_pretrained, trust_remote_code=True, revision=REVISION, dtype=torch.float32
        )
        self.model = model.float().eval()

    def mask(self, img: Image.Image) -> Image.Image:
        import numpy as np
        import torch

        x = np.asarray(img.convert("RGB").resize((SIZE, SIZE), Image.Resampling.BILINEAR), np.float32) / 255
        x = (x - np.array(MEAN, np.float32)) / np.array(STD, np.float32)
        tensor = torch.from_numpy(np.ascontiguousarray(x.transpose(2, 0, 1))).unsqueeze(0)
        with torch.no_grad():
            out = self.model(tensor)[-1].sigmoid()[0, 0].numpy()
        small = Image.fromarray((out * 255).round().astype(np.uint8), "L")
        return small.resize(img.size, Image.Resampling.BILINEAR)
