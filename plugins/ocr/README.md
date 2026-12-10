# dock ocr plugin

Reads the text of an image or a PDF into a Markdown or plain text file with a local Unlimited-OCR server.

```
ocr <file> [--format md|txt] [-o name]
```

- `file`: a PNG, JPEG, WEBP, TIFF or PDF in the in folder.
  - PNG and JPEG are sent as they are.
  - WEBP is converted to PNG and a TIFF to one PNG per frame (Pillow, installed in the image).
  - A PDF is counted with `pdfinfo` and rendered at 150 dpi one page at a time with `pdftoppm` (poppler, in the image).
    Encrypted or damaged PDFs are refused.
- Output: `<file name>.md` (or `.txt`) in the current folder, or `-o name` (the extension is added when the name has none).
  An existing file is never replaced. Pages are joined with a blank line. If no page has any text, the run fails and no file is written.
- `--format md` (default) keeps the Markdown the server returns. `--format txt` strips the Markdown (headings, emphasis,
  code, links, quotes, list markers) and turns tables, including the server's HTML tables, into lines with cells
  separated by two spaces.
- The plugin runs in a container and calls the host server at `http://host.docker.internal:7863`; set
  `DOCK_OCR_URL` if it runs elsewhere. dock starts the server the first time you run `ocr` (after you approved `host:server` at install; log in
  `~/.dock/logs/dev.dock.ocr-server.log`). To run it yourself: `make ocr-server`
  (`uv run --project plugins/ocr/server python plugins/ocr/server/src/serve.py`, see `server/README.md`).
  A server you start by hand on another port (`DOCK_OCR_PORT`) is not seen by dock: when `host:server` is granted, dock starts its own on the manifest port (7863).

## Limits

- 20,000,000 bytes per file and per rendered or converted page image (the host server refuses request bodies over 28 MB and base64 adds a third).
- 100 pages per file (PDF pages or TIFF frames); a larger file is refused before any rendering or request.
- 40 megapixels and 10,000 pixels per side per image (the server's limits). A cold server needs about 12 s to load the
  model, then about 30 s per page.

## Weights from a paired machine

The model files (about 6.7 GB, the pinned revision) can come from another machine you paired with `dock mesh pair`, instead of the internet: run `dock mesh pull ocr`, or let dock do it before the server starts (`[mesh] weights_timeout` in `config.toml`, seconds, `0` turns it off). The other machine must have turned sharing on with `dock mesh share weights on` and be running `dock mesh serve`. Every file is checked against `weights.lock.json`.

## Security

The Markdown the server returns is untrusted model output: it is only written to the file, never executed or rendered.
