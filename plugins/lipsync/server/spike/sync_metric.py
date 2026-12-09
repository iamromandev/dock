"""Sync metric without SyncNet: Pearson correlation between the audio RMS envelope and the inner-mouth opening per
frame (2D-FAN landmarks 62-66, 61-67, 63-65, divided by the face width), with a small lag search.

uv run python spike/sync_metric.py VIDEO.mp4 --weights DIR [--audio WAV]   (audio defaults to the video's own track)"""

import argparse
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


def mouth_opening(lm: np.ndarray) -> float:
    d = sum(np.linalg.norm(lm[a] - lm[b]) for a, b in ((62, 66), (61, 67), (63, 65))) / 3
    return float(d / np.linalg.norm(lm[0] - lm[16]))


def audio_envelope(path: str, fps: float, n: int) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True,
        check=True,
    ).stdout
    x = np.frombuffer(raw, dtype=np.float32)
    hop = 16000 / fps
    x = np.pad(
        x, (0, max(0, int((n + 1) * hop) - len(x)))
    )  # an aac track can end a few samples before the last frame
    return np.array([np.sqrt(np.mean(x[int(i * hop) : int((i + 1) * hop)] ** 2) + 1e-12) for i in range(n)])


def corr(a, b):
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--audio")
    ap.add_argument("--weights", required=True)
    a = ap.parse_args()
    from landmarks import FaceTracker

    W = Path(a.weights)
    tr = FaceTracker(str(W / "yunet.onnx"), str(W / "2dfan4.pth.tar"))
    cap = cv2.VideoCapture(a.video)
    fps = cap.get(cv2.CAP_PROP_FPS)
    opening = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        _, lm = tr.track(cv2.cvtColor(f, cv2.COLOR_BGR2RGB))
        opening.append(mouth_opening(lm) if lm is not None else np.nan)
    opening = np.array(opening)
    opening = np.where(np.isnan(opening), np.nanmean(opening), opening)
    env = audio_envelope(a.audio or a.video, fps, len(opening))
    # smooth the envelope a little: the mouth does not follow every pitch pulse
    k = np.ones(3) / 3
    env = np.convolve(env, k, mode="same")
    res = {
        lag: corr(env[max(0, -lag) : len(env) - max(0, lag)], opening[max(0, lag) : len(env) - max(0, -lag)])
        for lag in range(-12, 13)
    }
    best = max(res, key=lambda k: res[k])
    # null: the same mouth track against the envelope rotated by 1..9 s, i.e. against speech it does not belong to
    null = np.array([corr(np.roll(env, sh), opening) for sh in range(25, len(env) - 25, 5)])
    z = (res[0] - null.mean()) / (null.std() + 1e-12)
    print(
        f"  null corr mean {null.mean():.3f} std {null.std():.3f}  z(corr@0) {z:.2f}  z(best lag) {(res[best] - null.mean()) / (null.std() + 1e-12):.2f}"
    )
    print(
        f"{a.video}: frames {len(opening)}  corr@0 {res[0]:.3f}  best lag {best} frames corr {res[best]:.3f}  mouth open mean {opening.mean():.3f} std {opening.std():.3f}"
    )


if __name__ == "__main__":
    main()
