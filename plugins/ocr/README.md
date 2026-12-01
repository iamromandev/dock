# dock ocr plugin

Reads the text of an image into a Markdown file with a local Unlimited-OCR server.

```
ocr <file> [--format md] [-o name]
```

- `file`: a PNG or JPEG in the in folder (at most 20,000,000 bytes: the host server refuses request bodies over 28 MB and base64 adds a third).
- Output: `<file name>.md` in the current folder, or `-o name` (`.md` is added when the name has no extension).
  An existing file is never replaced.
- The plugin runs in a container and calls the host server at `http://host.docker.internal:7863`; set
  `DOCK_OCR_URL` if it runs elsewhere. Start the server with
  `uv run --project plugins/ocr/server python plugins/ocr/server/src/serve.py` (see `server/README.md`).
- Server limits: images up to 40 megapixels and 10,000 pixels per side. A cold server needs about 12 s to load
  the model, then about 30 s per page.
- The Markdown the server returns is untrusted model output: it is only written to the file.

## Not ready yet (phase 3)

- PDF input (needs poppler, already in the image).
- WEBP and TIFF input.
- `--format txt`.
