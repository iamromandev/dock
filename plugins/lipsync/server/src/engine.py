"""The lip-sync engine: MuseTalk v1.5 behind a small protocol, so the HTTP server can be tested with a fake.

The pipeline is the one measured in the phase 0 spike: YuNet + 2D-FAN find the face box (CPU), a batched VAE encodes
the 256 px face crops, Whisper-tiny features of the audio steer the UNet, the VAE decodes the new mouth region on the
device, and a worker thread parses the face and blends the result back into the frame while the next batch decodes.

Memory: frames arrive as JPEG bytes and are decoded lazily, one at a time. The detection pass keeps only the face box
and the 256 px crop of each frame; the blend worker decodes the frame again when its result is ready and encodes the
blended frame to JPEG at once, so no more than a few full frames are ever decoded (see wire.MAX_PIXELS).
"""

import json
import os
import queue
import sys
import threading
from typing import Any, Protocol

import weights

EXTRA_MARGIN = 10  # px added below the chin box, as MuseTalk's default
VAE_BATCH = 8
UNET_BATCH = 8
MIN_BOX = 8  # px: a smaller face box is not a usable face
QUEUE = 64  # decoded crops waiting for the blend worker
DEVICES = ("cpu", "mps", "cuda")
DTYPES = ("fp16", "fp32")
JPEG_QUALITY = 95


class Engine(Protocol):
    name: str

    def sync(
        self, frames: list[bytes], audio16k: bytes, fps: float, pad: tuple[int, int] = (0, 0)
    ) -> list[bytes | None]:
        """JPEG frames and the s16le mono 16 kHz audio for exactly those frames in (`pad` samples of neighbouring
        audio at its start and end, context for the audio features only); per frame the JPEG with the mouth redrawn,
        or None where no face was found (the caller sends the frame back unchanged)."""
        ...


def consume(q, one, done, failed):
    """Runs `one(i, crop)` (a JPEG of the blended frame) for the (i, crop) items of `q` until None; the results go to
    `done[i]`, a failure to `failed` as (i, exception): a frame that cannot be blended keeps its original."""
    while (item := q.get()) is not None:
        i, crop = item
        try:
            done[i] = one(i, crop)
        except Exception as e:
            failed.append((i, e))


def choose(device, dtype, mps, cuda):
    """(device, dtype) names: the DOCK_LIPSYNC_DEVICE / DOCK_LIPSYNC_DTYPE overrides if given, else MPS fp16 when MPS is
    there, CUDA fp16 when CUDA is, and CPU fp32 otherwise."""
    device = device or ("mps" if mps else "cuda" if cuda else "cpu")
    if device not in DEVICES:
        raise ValueError(f"DOCK_LIPSYNC_DEVICE must be one of {', '.join(DEVICES)}, not {device!r}")
    dtype = dtype or ("fp32" if device == "cpu" else "fp16")
    if dtype not in DTYPES:
        raise ValueError(f"DOCK_LIPSYNC_DTYPE must be one of {', '.join(DTYPES)}, not {dtype!r}")
    return device, dtype


class MuseTalkEngine:
    """MuseTalk v1.5 on MPS, CUDA or the CPU, loaded once."""

    name = "musetalk"

    def __init__(self, cache=None):
        os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
        import torch
        from safetensors.torch import load_file
        from transformers import WhisperModel

        from landmarks import FaceTracker
        from musetalk.models.unet import PositionalEncoding
        from musetalk.models.vae import VAE
        from musetalk.utils.audio_processor import AudioProcessor
        from musetalk.utils.face_parsing import FaceParsing

        paths = weights.ensure(weights.ARTIFACTS, cache or weights.cache_dir())
        root = paths["yunet.onnx"].parent
        device, dtype = choose(
            os.environ.get("DOCK_LIPSYNC_DEVICE"),
            os.environ.get("DOCK_LIPSYNC_DTYPE"),
            torch.backends.mps.is_available(),
            torch.cuda.is_available(),
        )
        self.device = torch.device(device)
        self.dtype = torch.float16 if dtype == "fp16" else torch.float32
        from diffusers import UNet2DConditionModel

        self.vae = VAE(model_path=str(root / "sd-vae"))
        self.vae.vae.to(device=self.device, dtype=self.dtype)  # ty: ignore[missing-argument]
        unet: Any = UNet2DConditionModel(
            **json.loads((root / "musetalk" / "musetalk.json").read_text())
        )  # diffusers has a dummy twin of each class
        unet.load_state_dict(load_file(str(paths["musetalk/unet.safetensors"])))
        self.unet = unet.eval().to(device=self.device, dtype=self.dtype)
        self.pe = PositionalEncoding(d_model=384).eval().to(device=self.device, dtype=self.dtype)
        self.audio = AudioProcessor(feature_extractor_path=str(root / "whisper"))
        self.whisper = WhisperModel.from_pretrained(str(root / "whisper")).eval()
        self.whisper.requires_grad_(False)
        self.whisper.to(device=self.device, dtype=self.dtype)
        os.environ["MUSETALK_FACE_PARSE_DIR"] = str(root / "face-parse")
        self.parser = FaceParsing(left_cheek_width=90, right_cheek_width=90)
        self.tracker = FaceTracker(
            str(paths["yunet.onnx"]), str(paths["2dfan4.pt"])
        )  # landmarks stay on the CPU
        self.lock = threading.Lock()

    def _box(self, rgb, w, h):
        """The crop box (x1, y1, x2, y2) of the largest face, or None."""
        from landmarks import COORD_PLACEHOLDER

        try:
            box, _ = self.tracker.track(rgb)
        except Exception:  # a face half out of the frame or in profile can break the landmark step: no face
            return None
        if tuple(box) == COORD_PLACEHOLDER:
            return None
        x1, y1, x2, y2 = box
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2 + EXTRA_MARGIN)
        return (x1, y1, x2, y2) if x2 - x1 >= MIN_BOX and y2 - y1 >= MIN_BOX else None

    def _features(self, pcm, count, fps, pad=(0, 0)):
        """Whisper chunks, one per frame. The pad (neighbouring audio) is run through Whisper for context and its
        frames' chunks are dropped, so chunk k belongs to frame k. Audio too short for the frames is padded with
        silence."""
        import numpy as np
        import torch

        samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768.0
        rate = max(1, int(fps))  # as MuseTalk's feature indexing
        skip = round(pad[0] * rate / 16000)  # frames of pad before the first frame
        need = -(-(skip + count) * 16000 // rate) + 1  # samples that give a chunk to each of the frames
        if len(samples) < need:
            samples = np.concatenate([samples, np.zeros(need - len(samples), np.float32)])
        step = 30 * 16000  # Whisper takes 30 s windows
        feats = [
            self.audio.feature_extractor(
                samples[i : i + step], return_tensors="pt", sampling_rate=16000
            ).input_features
            for i in range(0, len(samples), step)
        ]
        chunks = self.audio.get_whisper_chunk(
            feats, self.device, self.dtype, self.whisper, len(samples), fps=fps
        )
        if len(chunks) < skip + count:  # a float floor can drop the last frame of an exact-length clip
            chunks = torch.cat([chunks, chunks[-1:].expand(skip + count - len(chunks), -1, -1)])
        return chunks[skip : skip + count]

    def _latents(self, crops):
        """Masked and reference VAE latents of each 256 px RGB face crop, a batch at a time (as
        VAE.get_latents_for_unet)."""
        import numpy as np
        import torch

        out = []
        for s in range(0, len(crops), VAE_BATCH):
            x = torch.from_numpy(np.stack(crops[s : s + VAE_BATCH])).permute(0, 3, 1, 2).float() / 255.0
            masked = x.clone()
            masked[:, :, 128:, :] = 0  # the lower half is what the model redraws
            both = torch.cat([masked, x]).sub(0.5).div(0.5).to(device=self.device, dtype=self.dtype)
            z = self.vae.scaling_factor * self.vae.vae.encode(both).latent_dist.sample()
            n = len(x)
            out.extend(torch.cat([z[:n], z[n:]], dim=1)[k : k + 1] for k in range(n))
        return out

    def sync(self, frames, audio16k, fps, pad=(0, 0)):
        import cv2
        import numpy as np
        import torch

        from musetalk.utils.blending import get_image

        def decode(i):  # BGR, as the frame was sent (no EXIF turning)
            return cv2.imdecode(
                np.frombuffer(frames[i], np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION
            )

        with self.lock:
            n = len(frames)
            boxes: list[tuple[int, int, int, int] | None] = []
            crops = []
            for i in range(n):  # one decoded frame at a time: keep the box and the crop only
                bgr = decode(i)
                h, w = bgr.shape[:2]
                box = self._box(np.ascontiguousarray(bgr[:, :, ::-1]), w, h)
                boxes.append(box)
                if box:
                    x1, y1, x2, y2 = box
                    crop = cv2.resize(bgr[y1:y2, x1:x2], (256, 256), interpolation=cv2.INTER_LANCZOS4)
                    crops.append(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))
                del bgr
            idx = [i for i in range(n) if boxes[i] is not None]
            if not idx:
                return [None] * n
            done: dict[int, bytes] = {}
            failed: list[tuple[int, Exception]] = []
            q: queue.Queue[tuple[int, np.ndarray] | None] = queue.Queue(maxsize=QUEUE)

            def blend(i, crop):
                x1, y1, x2, y2 = boxes[i]
                crop = cv2.resize(crop.astype(np.uint8), (x2 - x1, y2 - y1))
                out = get_image(decode(i), crop, [x1, y1, x2, y2], mode="jaw", fp=self.parser)
                ok, data = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
                if not ok:
                    raise RuntimeError("JPEG encoding failed")
                return data.tobytes()

            worker = threading.Thread(target=consume, args=(q, blend, done, failed), daemon=True)
            worker.start()
            try:
                with torch.no_grad():
                    chunks = self._features(audio16k, n, fps, pad)
                    latents = self._latents(crops)
                    del crops
                    ts = torch.tensor([0], device=self.device)
                    for s in range(0, len(idx), UNET_BATCH):
                        batch = idx[s : s + UNET_BATCH]
                        wb = chunks[torch.tensor(batch)]
                        lb = torch.cat(latents[s : s + len(batch)], dim=0)
                        pred = self.unet(lb, ts, encoder_hidden_states=self.pe(wb)).sample
                        for i, crop in zip(batch, self.vae.decode_latents(pred), strict=True):
                            q.put((i, crop))
            finally:
                q.put(None)
                worker.join()
            if failed:
                print(
                    f"lipsync: {len(failed)} of {len(idx)} frames could not be blended and keep the original "
                    f"(first: {type(failed[0][1]).__name__}: {failed[0][1]})",
                    file=sys.stderr,
                    flush=True,
                )
            return [done.get(i) for i in range(n)]
