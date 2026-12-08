# bgremove server

`uv run python src/serve.py` serves `POST /mask` (PNG or JPEG in, at most 25 MB and 2048 px a side; an L PNG mask of the
same size out) and `GET /health` on 127.0.0.1:7868 (`DOCK_SERVER_PORT` or `DOCK_BGREMOVE_PORT`). `BGREMOVE_THREADS` sets the
torch threads. Tests: `uv run pytest` (fake engine); `BGREMOVE_MODEL=1 uv run pytest tests/test_engine.py` loads the model.

## Phase 0 spike result

Backend A works on Python 3.15.2 (macOS arm64, CPU, 4 torch threads): `transformers` + `torch` + `torchvision` + `timm` + `einops`.
Backend B (onnxruntime) was not needed and not tried.

## Pinned versions (uv.lock)

torch 2.15.0, torchvision 0.29.2, transformers 5.27.0, timm 1.0.31, einops 0.8.2, pillow 13.0.0, numpy 2.5.5,
huggingface-hub 2.6.0, safetensors 0.8.0. All installed from wheels (no compiling).

## Models (official ZhengPeng7 HF repos only, `trust_remote_code=True`, revision pinned)

- `ZhengPeng7/BiRefNet` @ `e2bf8e4460fc8fa32bba5ea4d94b3233d367b0e4` (model.safetensors 424 MB, stored fp16)
- `ZhengPeng7/BiRefNet_lite` @ `aa62cd87eafb9cc43056d08ef3615a14628b831d` (model.safetensors 169 MB, stored fp16)

Remote code (`birefnet.py`, `BiRefNet_config.py`) is fetched from the same revision; pinning the revision pins the code.
Cache: weights in `~/.cache/huggingface/hub/models--ZhengPeng7--*`, remote code in
`~/.cache/huggingface/modules/transformers_modules/ZhengPeng7/`.

## What failed and why

- `kornia` (imported by BiRefNet's `birefnet.py` for a loss function only) pulls `kornia-rs`, which has no 3.15 wheel
  and fails to build from sdist: `failed to execute command: No such file or directory ... is cmake not installed?`
  (turbojpeg-sys needs cmake). Fix: do not install kornia; stub `kornia.filters.laplacian` in `sys.modules` before
  loading (`install_kornia_stub` in `src/engine.py`). Inference never calls it.
- First run: `RuntimeError: Input type (float) and bias type (c10::Half) should be the same`: the weights are fp16 and
  load as such. Fix: `from_pretrained(..., dtype=torch.float32)` plus `.float()`.

## Measured (spike script, since removed; its content now lives in `src/engine.py` and `tests/test_engine.py`)

Preprocessing: resize 1024x1024 bilinear, ImageNet normalize, sigmoid of last output, resize mask back (bilinear).
Quality: synthetic person-like shape (head, torso, arms) with texture over a textured background, 1536x1536, known mask,
IoU at 0.5. 12 MP path: 4000x3000 image, downscale to <=2048, infer, upscale mask.

| variant | weights | first load | warm 1024 | 12 MP full path | IoU |
|---|---|---|---|---|---|
| BiRefNet | 424 MB | 4.7 s (after download) | 15.5 s | 15.0 s | 0.9989 |
| BiRefNet_lite | 169 MB | 19.9 s (incl. download) | 7.2 s | 7.5 s | 0.9991 |

Load times include network download for the one that was fetched first; the inference runs 1024x1024 in either path,
so the 12 MP path costs the same as 1024 plus resizing.
The synthetic shape is easy: IoU says the pipeline is correct, not how the models rank on real photos.

## Recommendation

`BiRefNet_lite`: 7.5 s for a 12 MP image (target <=15 s, with margin), 169 MB, IoU 0.999 on the synthetic test.
Full `BiRefNet` sits right at the limit (15.0 s) on this machine, so it is not safe as the default; it could be an
opt-in "quality" variant. Real-photo quality (hair, fine edges) is not verified here; check with a portrait before
fixing the default.

Sample masks and the synthetic image are in the session scratchpad `bgremove-spike/`, not in the repo.
