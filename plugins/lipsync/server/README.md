# lipsync server

The host-side half of the lipsync plugin: MuseTalk v1.5 behind a small HTTP API on `127.0.0.1`. The plugin
(`../src`) decodes the video, sends it chunk by chunk and writes the result. Start it with
`uv run --project plugins/lipsync/server python plugins/lipsync/server/src/serve.py`; it downloads missing weights
(about 4 GB, once), loads the models, then opens the port. Port: `DOCK_SERVER_PORT` (set by dock), else
`DOCK_LIPSYNC_PORT`, else 7869. Tests: `uv run pytest`; lint: `uv run ruff check .`, `uv run ruff format .`,
`uv run ty check`.

## Endpoints

- `POST /sync`, `Content-Type: application/x-tar`: a chunk in (format in `src/wire.py`, a copy of the plugin's
  `src/clients/wire.py`), the same number of frames out (JPEG) with a `found` flag each. A frame without a face comes
  back as the exact bytes it came in. Errors are `{"error": "..."}`: 400 bad body or frames, 403 foreign Host header,
  413 declared body over the limit, 415 wrong content type, 503 busy, 500 engine failure.
- `GET /health`: `{"ok": true, "engine": "musetalk", "busy": bool}`. The plugin asks before it uploads a body and
  waits (backoff, cancel-aware) while `busy`. A 503 is only sent after the body has been read and discarded, so a
  client still uploading gets the answer instead of a broken pipe.

One chunk at a time (the model is shared).

## Limits

| what | limit |
|---|---|
| body | 200 MB (the plugin packs at most 150 MB; a larger `Content-Length` is a 413 without reading) |
| frames per request | 300 and 10 s of frames at the request's fps |
| frame | JPEG, at most 4096 px a side, all of one size |
| pixels per request | 300 million (width x height x frames): 720p 325 frames, 1080p 144, 4K 36; the plugin cuts chunks to fit, so a 4K chunk is shorter than 10 s |
| `Content-Length` | at most 12 digits |
| upload | whole body within 120 s |
| answer | at most 400 MB |
| audio | 16 kHz mono 16-bit WAV, the frames' span plus `pad` samples on each side |

Memory arithmetic (NFR5) is in the comment in `src/wire.py`; the engine decodes frames lazily, one at a time, and keeps
only face crops and JPEG bytes. Chunk edges: the plugin sends about 0.2 s of real neighbouring audio on each side
(`meta.pad`, in samples), Whisper sees it, and the engine drops its features so they still line up with the frames.

## Device

MPS fp16 by default when MPS is available, CUDA fp16 when CUDA is, CPU fp32 otherwise.
`DOCK_LIPSYNC_DEVICE` (`cpu`, `mps`, `cuda`) and `DOCK_LIPSYNC_DTYPE` (`fp16`, `fp32`) override them; fp16 is only the
default off the CPU. Unset ops fall back to the CPU (`PYTORCH_ENABLE_MPS_FALLBACK=1`). Output is always 25 fps.

## Weights

Cache: `DOCK_LIPSYNC_CACHE`, else `~/.cache/dock/lipsync`. Each file is downloaded to a temp name of its own, capped at
its expected size plus 1 MB, checked against the pinned sha256 and only then moved into place (two servers starting at
once are safe). The pickle checkpoints (torch refuses them with `weights_only=True`) are loaded once after that check
and stored as safetensors (2D-FAN as a zip-format state dict); the original is not kept. Converted files have a
`.sha256` sidecar, checked on every start: a mismatch deletes the file and rebuilds it.

| file | source @ revision | size | sha256 / pin | licence |
|---|---|---|---|---|
| `musetalkV15/unet.pth` (converted), `musetalk.json` | `huggingface.co/TMElyralab/MuseTalk` @ `b32b9e5e6dcb70f4c9206ca35d094a6e9eec5975` | 3,400,074,924 B | `7ebf6c98...7007` | MIT |
| `diffusion_pytorch_model.safetensors`, `config.json` | `huggingface.co/stabilityai/sd-vae-ft-mse` @ `31f26fdeee1355a5c34592e401dd41e45d25a493` | 334,643,276 B | `a1d99348...5815` | MIT |
| `model.safetensors`, `config.json`, `preprocessor_config.json` | `huggingface.co/openai/whisper-tiny` @ `169d4a4341b33bc18d8881c4b69c2e104e1cc0af` | 151,061,672 B | `7ebd0e69...2395` | Apache-2.0 |
| `79999_iter.pth` (BiSeNet face parsing, converted) | Google Drive id `154JgKpzCPW82qINcVieuPH3fZ2e0P812` (MuseTalk's `download_weights.sh`; `zllrunning/face-parsing.PyTorch`) | 53,289,463 B | `468e13ca...6567` | MIT |
| `resnet18-5c106cde.pth` (converted) | `download.pytorch.org/models/resnet18-5c106cde.pth` | 46,827,520 B | `5c106cde...13f8` | BSD-3 |
| `face_detection_yunet_2023mar.onnx` (YuNet) | `github.com/opencv/opencv_zoo` @ `48b10fa505aeb51fbd127fc60a5c660040e823b7` | 232,589 B | `8f2383e4...2fa4` | MIT |
| `2DFAN4-11f355bf06.pth.tar` (2D-FAN, converted) | `www.adrianbulat.com/downloads/python-fan/2DFAN4-11f355bf06.pth.tar` | 95,641,761 B | `11f355bf...e4aa` | BSD-3 (code) |

The full hashes are in `src/weights.py`. MuseTalk code (MIT, Tencent Music Entertainment Group) is vendored under
`src/musetalk/` from `github.com/TMElyralab/MuseTalk` @ `c7513c27150a86d8c11222a5058940269fd06196` (one edit: the
face-parse weight paths come from `MUSETALK_FACE_PARSE_DIR`). mmpose/DWPose is replaced by YuNet (box) and 2D-FAN
(68 landmarks) in `src/landmarks.py`, with MuseTalk's own crop formula (`mmcv` and `onnxruntime` have no cp315 wheels).

## Spike 2 results (the gated model test, `LIPSYNC_MODEL=1`)

- Sync, SyncNet confidence: **6.6** for the output against **0.6** for the unsynced baseline (the original mouth, the new
  audio); natural speech (calibration) scores **7.7**. The test asks for at least 4.0 and a gain of 3.0.
- Speed, 10 s of 1280x720 (250 frames): **272 s on MPS fp16** against **1336 s on the CPU**. The NFR1 test allows 300 s.
- Phase 0 (CPU fp32, 4 threads) peaked at 10.6 GB RSS; most of the time went to the VAE and the UNet.

## Pinned Python packages

`uv.lock`: torch 2.15.0, diffusers 0.43.0, transformers 5.27.0, opencv-python-headless 5.1.0.95, numpy 2.5.5, librosa
1.0.1, face-alignment 1.5.0, safetensors 0.8.0. `face-alignment` pulls full `opencv-python`, which clashes with the
headless wheel, so `pyproject.toml` excludes it with an `override-dependencies` marker.

`spike/` holds the phase 0/2 scripts (`run_spike.py`, `sync_metric.py`); they are not part of the server.
