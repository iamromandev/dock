"""The denoising engine: DeepFilterNet3 behind a small protocol, so the HTTP server can be tested with a fake."""

import dataclasses
import sys
import types
from typing import Protocol

import numpy as np

RATE = 48000  # Hz, the only rate DeepFilterNet3 takes


class Engine(Protocol):
    name: str

    def denoise(self, samples: np.ndarray, rate: int = RATE) -> np.ndarray:
        """float32 samples shaped (frames, channels) in, the same shape out."""
        ...


def install_shim():
    """deepfilternet 0.5.6 imports torchaudio.backend.common.AudioMetaData, which torchaudio 2.9+ removed. We use
    neither df.io nor its metadata, so a stub in sys.modules is enough for `import df`."""
    if "torchaudio.backend.common" in sys.modules:
        return
    backend = types.ModuleType("torchaudio.backend")
    common = types.ModuleType("torchaudio.backend.common")

    @dataclasses.dataclass
    class AudioMetaData:
        sample_rate: int = 0
        num_frames: int = 0
        num_channels: int = 0
        bits_per_sample: int = 0
        encoding: str = ""

    common.AudioMetaData = AudioMetaData  # ty: ignore[unresolved-attribute]
    backend.common = common  # ty: ignore[unresolved-attribute]
    sys.modules["torchaudio.backend"] = backend
    sys.modules["torchaudio.backend.common"] = common


class DfnEngine:
    """DeepFilterNet3, loaded once. Each channel is processed on its own, so stereo keeps both channels."""

    name = "dfn3"

    def __init__(self):
        install_shim()
        from df import init_df  # imported here so the module loads without torch

        self.model, self.state, _ = init_df()

    def denoise(self, samples: np.ndarray, rate: int = RATE) -> np.ndarray:
        import torch
        from df import enhance

        if rate != RATE:
            raise ValueError(f"DeepFilterNet3 needs {RATE} Hz audio")
        out = np.empty_like(samples, dtype=np.float32)
        for c in range(samples.shape[1]):
            channel = torch.from_numpy(np.ascontiguousarray(samples[:, c], dtype=np.float32))[None]
            out[:, c] = enhance(self.model, self.state, channel)[0].numpy()[: samples.shape[0]]
        return out
