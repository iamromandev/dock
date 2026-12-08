# denoise server

Backend A works on Python 3.15.2 (macOS arm64, CPU): `deepfilternet` with torch. Backends B (ONNX) and C
(`deep-filter` binary) were not needed and not tried.

## Pinned versions (uv.lock)

deepfilternet 0.5.6, deepfilterlib 0.5.6 (built from sdist, needs a Rust toolchain; about 1 min),
numpy 1.26.4 (built from sdist, pulled by deepfilternet; no 3.15 wheel), torch 2.15.0, torchaudio 2.11.1.

## Model

DeepFilterNet3 ships inside the `deepfilternet` wheel/sdist (no download). On first `init_df()` it is
extracted to `~/Library/Caches/DeepFilterNet/DeepFilterNet3` (8.3 MB, checkpoint `model_120.ckpt.best`).
Loaded with `df.init_df()` (returns model, DF state, suffix); `df.enhance(model, st, tensor[ch, n])`
takes 48 kHz float32 and returns the same length.

## What failed and why

- `import df` fails with `ModuleNotFoundError: No module named 'torchaudio.backend'`: deepfilternet 0.5.6
  imports `torchaudio.backend.common.AudioMetaData`, removed in recent torchaudio. `deepfilternet` also
  does not declare torch/torchaudio, so they must be added by hand.
- Workaround: `src/engine.py` injects a stub `torchaudio.backend.common.AudioMetaData` into `sys.modules`
  before `import df`. The server must do the same (we use neither `df.io` load/save nor its metadata).
- `uv add deepfilternet` needs to compile deepfilterlib and numpy 1.26.4 (works, slow first install).

## Server

`src/serve.py` (stdlib `http.server`, binds 127.0.0.1 only, port `DOCK_SERVER_PORT` / `DOCK_DENOISE_PORT` / 7867):

- `GET /health` answers `{"ok": true, "engine": "dfn3"}`.
- `POST /denoise` takes a WAV (48 kHz, 16-bit int or 32-bit float, 1 or 2 channels, at most 61 s) and answers a
  32-bit float WAV with the same frames and channels, or 400 `{"error": ...}`.

`src/engine.py` holds the `Engine` protocol and `DfnEngine` (model loaded once; each channel is processed on its own).
It installs the torchaudio stub itself before `import df`.

## Measured (Phase 0 spike, since removed from the repo)

8.44 s macOS `say` speech at 48 kHz mono plus white noise at 5 dB SNR (SNR against the clean signal):

- SNR before 5.00 dB, after 17.43 dB (gain 12.4 dB)
- Processing 0.198 s after warm-up, RTF 0.024 (about 40x real time); output length equals input.

## Tests

`uv run pytest tests` runs the HTTP tests with a fake engine. `DENOISE_MODEL=1 uv run pytest tests` also runs
`tests/test_engine.py` against the real model (needs macOS `say` and `afconvert` for the speech sample).
