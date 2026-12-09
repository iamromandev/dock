"""The model files: pinned by sha256, fetched only when missing from the cache, checkpoints converted once.

Every file is downloaded to a temp name of its own (so two servers starting at once do not share one), hashed on the
way, cut off if it passes its expected size and moved into place only when the hash matches, so a downloaded file in
the cache is always a verified one and a start with a full cache makes no request. The legacy pickle checkpoints
(which torch refuses with weights_only=True) are loaded once, right after that check, and stored again as safetensors
(or, for 2D-FAN, which its library loads with torch.load, as a zip-format state dict that weights_only=True accepts);
the original is not kept. A converted file has a `.sha256` sidecar written after the conversion and checked on every
start: a file that does not match it is deleted and built again.
"""

import hashlib
import os
import sys
import time
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

CHUNK = 1 << 20
TIMEOUT = 60  # seconds without data from the download server
MARGIN = 1 << 20  # bytes a download may pass its expected size before it is aborted
UNSIZED = 1 << 20  # bytes expected of an artifact with no size in the table (the small config files)
STALE = 3600  # seconds after which a `.download` temp file is a leftover of a crash
SIDECAR = ".sha256"

MUSETALK = (
    "https://huggingface.co/TMElyralab/MuseTalk/resolve/b32b9e5e6dcb70f4c9206ca35d094a6e9eec5975/musetalkV15"
)
VAE = "https://huggingface.co/stabilityai/sd-vae-ft-mse/resolve/31f26fdeee1355a5c34592e401dd41e45d25a493"
WHISPER = "https://huggingface.co/openai/whisper-tiny/resolve/169d4a4341b33bc18d8881c4b69c2e104e1cc0af"
YUNET = "https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet"
FACE_PARSE = "https://drive.usercontent.google.com/download?id=154JgKpzCPW82qINcVieuPH3fZ2e0P812&export=download&confirm=t"
RESNET = "https://download.pytorch.org/models/resnet18-5c106cde.pth"
FAN = "https://www.adrianbulat.com/downloads/python-fan/2DFAN4-11f355bf06.pth.tar"


@dataclass(frozen=True)
class Artifact:
    name: str  # path in the cache, as stored (after any conversion)
    url: str
    sha256: str  # of the downloaded file
    convert: str | None = None  # "safetensors" or "pt": store the checkpoint's state dict in that format
    size: int | None = None  # bytes of the downloaded file; None for a small config file


ARTIFACTS = (
    Artifact(
        "musetalk/musetalk.json",
        f"{MUSETALK}/musetalk.json",
        "5b6923aee04d71692e0e9846c471e0a4ea07a4f686d39545e472bd4ba17e1b47",
    ),
    Artifact(
        "musetalk/unet.safetensors",
        f"{MUSETALK}/unet.pth",
        "7ebf6c98c181e20838e4c0054e96e944ac60d5d692cc01db42839fe11b787007",
        "safetensors",
        3_400_074_924,
    ),
    Artifact(
        "sd-vae/config.json",
        f"{VAE}/config.json",
        "92d3dfb746fca211a2c9e019e285f8597412211728dce3c5bcf4eda0f2d62e7e",
    ),
    Artifact(
        "sd-vae/diffusion_pytorch_model.safetensors",
        f"{VAE}/diffusion_pytorch_model.safetensors",
        "a1d993488569e928462932c8c38a0760b874d166399b14414135bd9c42df5815",
        size=334_643_276,
    ),
    Artifact(
        "whisper/config.json",
        f"{WHISPER}/config.json",
        "ffdccec4f3211f4c63310f2b7098f309fe70f3952cedc5e4d11e43f5b2379b98",
    ),
    Artifact(
        "whisper/preprocessor_config.json",
        f"{WHISPER}/preprocessor_config.json",
        "9b5cd03a36fbb8a627c64d98a5b5b126ead95a77720723944487311f0110b666",
    ),
    Artifact(
        "whisper/model.safetensors",
        f"{WHISPER}/model.safetensors",
        "7ebd0e69e78190ffe1438491fa05cc1f5c1aa3a4c4db3bc1723adbb551ea2395",
        size=151_061_672,
    ),
    Artifact(
        "face-parse/79999_iter.safetensors",
        FACE_PARSE,
        "468e13ca13a9b43cc0881a9f99083a430e9c0a38abd935431d1c28ee94b26567",
        "safetensors",
        53_289_463,
    ),
    Artifact(
        "face-parse/resnet18.safetensors",
        RESNET,
        "5c106cde386e87d4033832f2996f5493238eda96ccf559d1d62760c4de0613f8",
        "safetensors",
        46_827_520,
    ),
    Artifact(
        "yunet.onnx",
        f"{YUNET}/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
        size=232_589,
    ),
    Artifact(
        "2dfan4.pt",
        FAN,
        "11f355bf0693120222f5955ce3f9dc8fb5763ebb30a47d7906e509490d32e4aa",
        "pt",
        95_641_761,
    ),
)


def cache_dir():
    """DOCK_LIPSYNC_CACHE, else ~/.cache/dock/lipsync."""
    return Path(os.environ.get("DOCK_LIPSYNC_CACHE") or Path.home() / ".cache" / "dock" / "lipsync")


class TooLarge(Exception):
    """A download passed its size limit."""


def download(url, dest, sha256, limit=None):
    """Fetches url into dest, hashing as it goes; removes dest and raises if the file is over `limit` bytes (by its
    Content-Length or by what arrives) or its hash is not sha256."""
    shown = url.split("?")[0]
    digest = hashlib.sha256()
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "dock-lipsync/1.0"})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as r, open(dest, "wb") as f:
            declared = r.headers.get("Content-Length")
            if limit is not None and declared and declared.isdigit() and int(declared) > limit:
                raise TooLarge
            total = 0
            while chunk := r.read(CHUNK):
                total += len(chunk)
                if limit is not None and total > limit:
                    raise TooLarge
                digest.update(chunk)
                f.write(chunk)
    except TooLarge:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"{shown} is larger than expected (over {limit} bytes), refusing it") from None
    except OSError as e:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"cannot download {shown}: {getattr(e, 'reason', e)}") from None
    if digest.hexdigest() != sha256:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"{shown} does not match its pinned sha256, refusing it")


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def sidecar(path):
    return path.with_name(path.name + SIDECAR)


def intact(path):
    """Whether a converted file matches the hash written next to it after the conversion."""
    try:
        return sidecar(path).read_text().strip() == file_sha256(path)
    except OSError:
        return False


def convert(src, dest, kind):
    """Writes the state dict of the legacy checkpoint src (already verified by its hash) to dest as `kind`."""
    import torch

    state = torch.load(src, map_location="cpu", weights_only=False)  # only reached after the sha256 check
    if not isinstance(state, dict) or not all(isinstance(v, torch.Tensor) for v in state.values()):
        raise RuntimeError(f"{dest.name}: the checkpoint is not a plain state dict")
    if kind == "safetensors":
        from safetensors.torch import save_file

        save_file({k: v.detach().contiguous().clone() for k, v in state.items()}, str(dest))
    else:
        torch.save(state, dest)


def fetch(a, cache):
    final = cache / a.name
    final.parent.mkdir(parents=True, exist_ok=True)
    print(f"downloading {a.name}", file=sys.stderr, flush=True)
    unique = f"{os.getpid()}.{uuid.uuid4().hex[:8]}"  # a second server starting at once has its own files
    part = final.with_name(f"{final.name}.{unique}.download")
    done = final.with_name(f"{final.name}.{unique}.part")
    mark = final.with_name(f"{final.name}.{unique}.mark")
    try:
        download(a.url, part, a.sha256, (a.size or UNSIZED) + MARGIN)
        if a.convert:
            convert(part, done, a.convert)
            mark.write_text(file_sha256(done))
        else:
            os.replace(part, done)
        os.replace(done, final)  # atomic: a reader sees the old file or the whole new one
        if a.convert:
            os.replace(mark, sidecar(final))
    finally:
        for temp in (part, done, mark):
            temp.unlink(missing_ok=True)


def clean_stale(cache, now=None):
    """Deletes `.download` temp files older than STALE seconds (left by a crash): a younger one may be the live
    download of a server starting at the same time."""
    now = time.time() if now is None else now
    for p in cache.rglob("*.download"):
        try:
            if p.is_file() and now - p.stat().st_mtime > STALE:
                p.unlink()
        except OSError:
            pass


def ensure(artifacts, cache):
    """{name: path} of every artifact in `cache`, downloading (and converting) only the ones that are missing. A
    converted file that does not match its sidecar hash is deleted and built again. Stale `.download` files go first."""
    clean_stale(cache)
    paths = {}
    for a in artifacts:
        path = cache / a.name
        if a.convert and path.is_file() and not intact(path):
            path.unlink()
            sidecar(path).unlink(missing_ok=True)
        if not path.is_file():
            fetch(a, cache)
        paths[a.name] = path
    return paths
