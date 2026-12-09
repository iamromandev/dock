"""Phase 0 spike: MuseTalk v1.5 lip-sync of a 10 s clip on the CPU, end to end, with per-stage timings.

uv run python spike/run_spike.py --video clip.mp4 --audio new.wav --weights DIR --out OUT_DIR

DIR holds: musetalk/ (musetalk.json + unet.pth from the pinned HF snapshot), sd-vae/, whisper/, face-parse-bisent/,
yunet.onnx, 2dfan4.pth.tar (see README.md for the sources). Not part of the server."""

import argparse
import os
import queue
import resource
import subprocess
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

STAGES: dict[str, float] = {}

# resnet18, face-parse and 2D-FAN checkpoints are legacy-format pickles that torch>=2.6 refuses with weights_only=True.
# They are sha256-pinned in README.md, so the spike loads them with weights_only=False; the server should convert them
# to safetensors once instead.
_torch_load = torch.load
torch.load = lambda *a, **k: _torch_load(*a, **{**k, "weights_only": False})  # ty: ignore[invalid-assignment]


def sync():
    if hasattr(torch, "mps") and torch.backends.mps.is_available():
        torch.mps.synchronize()


class stage:
    def __init__(self, name):
        self.name = name

    def __enter__(self):
        sync()
        self.t = time.perf_counter()

    def __exit__(self, *a):
        sync()
        STAGES[self.name] = STAGES.get(self.name, 0.0) + time.perf_counter() - self.t


def rss_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20  # bytes on macOS


def read_frames(path):
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS)
    frames = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        frames.append(f)
    cap.release()
    return frames, fps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--weights", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--extra-margin", type=int, default=10)
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--device", default="cpu", choices=["cpu", "mps"])
    ap.add_argument("--dtype", default="fp32", choices=["fp32", "fp16"])
    ap.add_argument("--vae-batch", type=int, default=8)
    a = ap.parse_args()
    if a.threads:
        torch.set_num_threads(a.threads)
    W = Path(a.weights)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    t_all = time.perf_counter()
    cpu0 = time.process_time()

    from transformers import WhisperModel

    from landmarks import COORD_PLACEHOLDER, FaceTracker
    from musetalk.models.unet import PositionalEncoding, UNet
    from musetalk.models.vae import VAE
    from musetalk.utils.audio_processor import AudioProcessor
    from musetalk.utils.blending import get_image
    from musetalk.utils.face_parsing import FaceParsing

    device = torch.device(a.device)
    dtype = torch.float16 if a.dtype == "fp16" else torch.float32
    with stage("load models"):
        vae = VAE(model_path=str(W / "sd-vae"))
        unet = UNet(
            unet_config=str(W / "musetalk" / "musetalk.json"),
            model_path=str(W / "musetalk" / "unet.pth"),
            device=device,
        )
        unet.model.eval()  # ty: ignore[unresolved-attribute]
        pe = PositionalEncoding(d_model=384).eval()
        ap_ = AudioProcessor(feature_extractor_path=str(W / "whisper"))
        whisper = WhisperModel.from_pretrained(str(W / "whisper")).eval()
        whisper.requires_grad_(False)
        fp = FaceParsing(
            left_cheek_width=90, right_cheek_width=90
        )  # model_init reads from ./models, see README
        tracker = FaceTracker(str(W / "yunet.onnx"), str(W / "2dfan4.pth.tar"))
        vae.vae.to(device=device, dtype=dtype)  # ty: ignore[missing-argument]
        unet.model.to(device=device, dtype=dtype)  # ty: ignore[missing-argument, unresolved-attribute]
        pe.to(device=device, dtype=dtype)
        whisper.to(device=device, dtype=dtype)
    print(f"models loaded, rss {rss_mb():.0f} MB", flush=True)

    frames, fps = read_frames(a.video)
    frames = frames[: int(a.seconds * fps)]
    h, w = frames[0].shape[:2]
    print(f"{len(frames)} frames {w}x{h} @ {fps}", flush=True)

    # audio trimmed to the clip length
    wav = out / "audio.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            a.audio,
            "-t",
            str(len(frames) / fps),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-y",
            str(wav),
        ],
        check=True,
    )

    t_proc = time.perf_counter()
    with torch.no_grad():
        with stage("whisper features"):
            feats, n = ap_.get_audio_feature(str(wav))
            chunks = ap_.get_whisper_chunk(feats, device, dtype, whisper, n, fps=fps)
        print(f"whisper chunks {tuple(chunks.shape)}", flush=True)

        with stage("face landmarks+bbox"):
            coords, lms = [], []
            for f in frames:
                bbox, lm = tracker.track(cv2.cvtColor(f, cv2.COLOR_BGR2RGB))
                coords.append(bbox)
                lms.append(lm)
        ok = [c != COORD_PLACEHOLDER for c in coords]
        print(f"faces found in {sum(ok)}/{len(frames)} frames", flush=True)
        if not any(ok):
            raise SystemExit("no face found")

        def box(i):
            x1, y1, x2, y2 = coords[i]
            return x1, y1, x2, min(y2 + a.extra_margin, h)

        with stage("vae encode crops"):
            idxs = [i for i in range(len(frames)) if ok[i]]
            crops = []
            for i in idxs:
                x1, y1, x2, y2 = box(i)
                crops.append(
                    cv2.resize(frames[i][y1:y2, x1:x2], (256, 256), interpolation=cv2.INTER_LANCZOS4)
                )
            latents = []
            for s0 in range(0, len(crops), a.vae_batch):
                # same maths as VAE.get_latents_for_unet, a batch at a time: top half kept, bottom half zeroed before the
                # [-1, 1] normalisation, masked latents first, reference latents second
                x = (
                    torch.from_numpy(
                        np.stack([cv2.cvtColor(c, cv2.COLOR_BGR2RGB) for c in crops[s0 : s0 + a.vae_batch]])
                    )
                    .permute(0, 3, 1, 2)
                    .float()
                    / 255.0
                )
                masked = x.clone()
                masked[:, :, 128:, :] = 0
                both = torch.cat([masked, x]).sub(0.5).div(0.5).to(device=device, dtype=dtype)
                z = vae.scaling_factor * vae.vae.encode(both).latent_dist.sample()
                n_ = len(x)
                latents.extend(torch.cat([z[:n_], z[n_:]], dim=1)[k : k + 1] for k in range(n_))

        # MuseTalk cycles forward then backward so a clip shorter than the audio loops without a jump
        frames_c = frames + frames[::-1]
        coords_c = list(range(len(frames))) + list(range(len(frames)))[::-1]
        lat_c = latents + latents[::-1]
        ts = torch.tensor([0], device=device)
        silent = out / "synced_noaudio.mp4"
        ff = subprocess.Popen(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "bgr24",
                "-s",
                f"{w}x{h}",
                "-r",
                str(fps),
                "-i",
                "-",
                "-c:v",
                "libx264",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                str(silent),
            ],
            stdin=subprocess.PIPE,
        )

        def blend_all(q: queue.Queue[tuple[int, np.ndarray] | None]):
            """CPU worker: face parse + blend each decoded frame in order, overlapping the GPU decode of later batches."""
            busy = 0.0
            while (item := q.get()) is not None:
                t0 = time.perf_counter()
                i, r = item
                fi = i % len(frames_c)
                x1, y1, x2, y2 = box(coords_c[fi])
                try:
                    r = cv2.resize(r.astype(np.uint8), (x2 - x1, y2 - y1))
                    comb = get_image(frames_c[fi].copy(), r, [x1, y1, x2, y2], mode="jaw", fp=fp)
                except Exception as e:
                    print("blend failed", i, e)
                    comb = frames_c[fi]
                ff.stdin.write(np.ascontiguousarray(comb).tobytes())  # ty: ignore[unresolved-attribute]
                busy += time.perf_counter() - t0
            STAGES["(blend cpu busy, overlapped)"] = busy

        q: queue.Queue[tuple[int, np.ndarray] | None] = queue.Queue(maxsize=64)
        worker = threading.Thread(target=blend_all, args=(q,))
        worker.start()
        with stage("unet + vae decode (+ blend overlapped)"):
            for s in range(0, len(chunks), a.batch):
                wb = chunks[s : s + a.batch]
                lb = torch.cat([lat_c[(s + k) % len(lat_c)] for k in range(len(wb))], dim=0)
                pred = unet.model(  # ty: ignore[call-non-callable]
                    lb,
                    ts,
                    encoder_hidden_states=pe(wb),
                ).sample
                for k, r in enumerate(vae.decode_latents(pred)):
                    q.put((s + k, r))
                print(
                    f"  batch {s // a.batch + 1}/{-(-len(chunks) // a.batch)}  rss {rss_mb():.0f} MB",
                    flush=True,
                )
            q.put(None)
            worker.join()
        ff.stdin.close()  # ty: ignore[unresolved-attribute]
        ff.wait()
    with stage("mux"):
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(silent),
                "-i",
                str(wav),
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-shortest",
                str(out / "synced.mp4"),
            ],
            check=True,
        )
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                a.video,
                "-i",
                str(wav),
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-t",
                str(len(frames) / fps),
                "-c:v",
                "libx264",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(out / "baseline.mp4"),
            ],
            check=True,
        )

    wall = time.perf_counter() - t_all
    print("\n--- timings (s) ---")
    for k, v in STAGES.items():
        print(f"{k:24s} {v:8.1f}")
    print(f"{'pipeline (no load)':24s} {time.perf_counter() - t_proc:8.1f}")
    print(f"{'total wall':24s} {wall:8.1f}")
    print(f"cpu time (process)       {time.process_time() - cpu0:8.1f}")
    print(f"peak rss                 {rss_mb():8.0f} MB")
    if device.type == "mps":
        print(f"mps driver allocated     {torch.mps.driver_allocated_memory() / 2**20:8.0f} MB")
    print(
        f"torch {torch.__version__} threads {torch.get_num_threads()} device {device} os.cpu_count {os.cpu_count()}"
    )
    np.save(out / "landmarks.npy", np.array([m if m is not None else np.zeros((68, 2)) for m in lms]))


if __name__ == "__main__":
    main()
