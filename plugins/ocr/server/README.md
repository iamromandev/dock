# dock ocr server

Host-side server that wraps [baidu/Unlimited-OCR-2](https://huggingface.co/baidu/Unlimited-OCR-2) (3B, MIT; page
image to Markdown) on Apple MPS. The model needs the host GPU, so this cannot run in a container; the ocr plugin
(in a container) calls it at `http://host.docker.internal:7863`.

## Start

```sh
uv run --project plugins/ocr/server python plugins/ocr/server/src/serve.py
```

Binds `127.0.0.1` only; port from `DOCK_OCR_PORT` (default 7863). Apple Silicon only (the project resolves for
`darwin`/`arm64` only). The weights (about 6 GB, not gated) download from Hugging Face on the first request, which
also loads the model (about 12 s once cached). Even with the weights cached, the model's metadata and remote code are
resolved against Hugging Face on every start; set `HF_HUB_OFFLINE=1` to load from the cache only.

The model repo ships remote code, so loading it runs code from the repo (`trust_remote_code=True`). The repo is pinned
to the commit in `REVISION` in `src/model.py` (both `from_pretrained` calls pass it). Before bumping it, review the
repo's `.py` files at the new sha (the modeling, configuration, encoder and attention files) for anything beyond model
code.

Tests (no torch or weights needed): `uv run --project plugins/ocr/server pytest`

## API

- `POST /ocr` body `{"image":"<base64 PNG or JPEG>"}`. The value must be valid base64 whose bytes start with a PNG or
  JPEG signature, else 400 `{"error":...}`. 200 `{"markdown":"..."}`. Body over 28000000 bytes: 413; model failure:
  500 `{"error":"<Type>: msg"}` (at most 500 characters, traceback on stderr). One page at a time: the server allows
  one running plus one waiting request and answers 503 `{"error":"busy: a request is already waiting"}` to any more.
  `POST /ocr` needs `Content-Type: application/json` (parameters such as `; charset=utf-8` allowed), else 415.
  Every route rejects a `Host` header other than `127.0.0.1`, `localhost` or `host.docker.internal` (with or without
  a port; missing too) with 403 `{"error":"forbidden host"}`, which blocks browser and DNS-rebinding requests. Other
  methods get 405; a stalled client is dropped after 30 s.
  Images over 40000000 pixels or 10000 pixels per side, and images that cannot be decoded (truncated, corrupt), get 400.
  Transparency is flattened onto white and EXIF orientation is applied.
- There is no inference timeout: a hung page blocks the server until it is restarted.
- The returned Markdown is untrusted: it is model output about an arbitrary page and may contain raw HTML. Consumers
  must not render or execute it.
- `GET /health` gives `{"ok":true,"models":["unlimited-ocr-2"]}`.

## Spike findings (checked 2026-12-01, Python 3.15.2 darwin/arm64)

Machine: MacBookPro17,1 (M1), 16 GB.

- Working pins: `torch==2.15.0`, `torchvision==0.29.2`, `transformers==4.52.1`, `tokenizers==0.21.4`,
  `huggingface-hub==0.36.0` (the card's tested versions), `pillow==13.0.0`, `addict==2.4.0`, `einops==0.8.2`,
  `easydict==1.14`, `requests==2.34.2`, `tqdm==4.70.1`. All resolve on 3.15.2 darwin/arm64.
- `transformers` 5.x does not work: the remote code imports `is_torch_fx_available`, which 5.x removed.
- The remote code needs `requests` and `triton` installed (transformers checks the imports of the modeling files).
  `triton` does not exist for macOS, but its kernels only run when `q.is_cuda`, so a stub `triton` module is
  registered before loading (after importing torchvision, because `torch._dynamo` probes triton).
- The remote code hard-codes `.cuda()` in two places (vision embedding scatter); `torch.Tensor.cuda` is patched to
  `.to("mps")`. No flash-attn needed. bfloat16 works on MPS.
- Loading: `AutoTokenizer.from_pretrained(name, trust_remote_code=True)`, `AutoModel.from_pretrained(name,
  trust_remote_code=True, use_safetensors=True, torch_dtype=torch.bfloat16).eval().to("mps")`.
- Call: `model.infer(tokenizer, prompt="Multi page parsing.", image_file=<PIL image>, eval_mode=True)`. A single
  page uses gundam tiling by default; `eval_mode=True` turns the token streamer off. The remote code prints a lot of
  `[PageAwareKL ...]` debug lines to stdout.
- Device: MPS. Load: 12.4 s with the weights cached (weights are 6.2 GB in the HF cache).
- Per page (A4 at 150 dpi, about 9 lines of text): 26.7 s and 26.8 s (the first call is no slower). A denser page
  has more output tokens and will take longer.
- Memory: MPS driver allocation 8.2 GiB after two pages; process RSS stays under 1 GiB.
- Output quality: the text was read exactly (numbers, `8.5%`, `1,240,000 EUR`, list items). The output is not plain
  Markdown but tagged blocks: `<PAGE>` then lines like `<BLOCK>title<LEVEL1>[x0, y0, x1, y1]<FORK>Quarterly Report`
  and `<BLOCK>text[x0, y0, x1, y1]<FORK>...`, plus an empty `other` container block. `model.py` converts these to
  Markdown (title level to `#`, others to paragraphs).
