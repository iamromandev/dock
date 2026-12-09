"""SyncNet audio-video sync score (offset, confidence, min distance), a minimal port of syncnet_python's pipeline.
Used by the gated test_engine.py only (python_speech_features is a dev dependency).

Same math as SyncNetInstance.evaluate: 224x224 face crops (crop box as in run_pipeline.py: cs=0.4 around a
median-smoothed face box), 25 fps BGR, 5-frame lip windows against 20 MFCC steps (13 coeffs, 100 Hz), pairwise distance
over +-15 frames, offset = 15 - argmin(mean dist), confidence = median(mean dist) - min(mean dist). The audio is the
video's own track (16 kHz mono). SyncNet reads 25 fps, so other rates are resampled first."""

import math
import subprocess
from pathlib import Path

import cv2
import numpy as np
import torch
from scipy import signal
from scipy.io import wavfile

from syncnet_model import S

VSHIFT = 15


def load_video_25fps(path: str, tmp: Path):
    tmp.mkdir(parents=True, exist_ok=True)
    v = tmp / "v25.avi"
    wav = tmp / "a.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", path, "-an", "-vf", "fps=25", "-c:v", "ffv1", str(v)],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(wav),
        ],
        check=True,
    )
    cap = cv2.VideoCapture(str(v))
    frames = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        frames.append(f)
    return frames, wav


def face_crops(frames, yunet: str, cs: float = 0.4):
    h, w = frames[0].shape[:2]
    det = cv2.FaceDetectorYN.create(yunet, "", (w, h), 0.6)
    boxes = []
    for f in frames:
        _, r = det.detect(f)
        if r is None:
            boxes.append(boxes[-1] if boxes else None)
            continue
        b = max(r, key=lambda b: b[2] * b[3])
        boxes.append((b[0] + b[2] / 2, b[1] + b[3] / 2, max(b[2], b[3]) / 2))
    first = next(b for b in boxes if b is not None)
    boxes = np.array([b if b is not None else first for b in boxes], dtype=np.float64)
    # tracker smoothing as in run_pipeline.py: median filter of 13 frames on x, y, size
    boxes = np.stack([signal.medfilt(boxes[:, k], kernel_size=13) for k in range(3)], axis=1)
    out = []
    for f, (x, y, bs) in zip(frames, boxes, strict=True):
        bsi = int(bs * (1 + 2 * cs))
        fp = np.pad(f, ((bsi, bsi), (bsi, bsi), (0, 0)), "constant", constant_values=110)
        my, mx = y + bsi, x + bsi
        face = fp[
            int(my - bs) : int(my + bs * (1 + 2 * cs)), int(mx - bs * (1 + cs)) : int(mx + bs * (1 + cs))
        ]
        out.append(cv2.resize(face, (224, 224)))
    return out


def score(model, crops, wav: Path, batch: int = 20):
    from python_speech_features import mfcc

    rate, audio = wavfile.read(str(wav))
    m = np.stack([np.array(i) for i in zip(*mfcc(audio, rate), strict=True)])
    cct = torch.from_numpy(np.expand_dims(np.expand_dims(m, 0), 0).astype(np.float32))
    imtv = torch.from_numpy(
        np.expand_dims(np.stack(crops, axis=3), 0).transpose(0, 3, 4, 1, 2).astype(np.float32).copy()
    )  # 1,3,T,H,W
    n = min(len(crops), math.floor(len(audio) / 640))
    last = n - 5
    lip, aud = [], []
    with torch.no_grad():
        for i in range(0, last, batch):
            idx = range(i, min(last, i + batch))
            lip.append(model.forward_lip(torch.cat([imtv[:, :, v : v + 5] for v in idx])))
            aud.append(model.forward_aud(torch.cat([cct[:, :, :, v * 4 : v * 4 + 20] for v in idx])))
    f1, f2 = torch.cat(lip), torch.cat(aud)
    f2p = torch.nn.functional.pad(f2, (0, 0, VSHIFT, VSHIFT))
    win = VSHIFT * 2 + 1
    d = [
        torch.nn.functional.pairwise_distance(f1[[i], :].repeat(win, 1), f2p[i : i + win])
        for i in range(len(f1))
    ]
    mdist = torch.stack(d, 1).mean(1)
    minval, minidx = torch.min(mdist, 0)
    return int(VSHIFT - minidx), float(torch.median(mdist) - minval), float(minval), len(f1)


def load_model(weights: str):
    """The SyncNet model from the official syncnet_v2.model state dict (loaded with weights_only=True)."""
    model = S()
    model.load_state_dict(torch.load(weights, map_location="cpu", weights_only=True))
    return model.eval()


def confidence(model, video: str, yunet: str, tmp: Path):
    """(AV offset, confidence) of a video file with its own audio track."""
    frames, wav = load_video_25fps(video, tmp)
    offset, conf, _, _ = score(model, face_crops(frames, yunet), wav)
    return offset, conf
