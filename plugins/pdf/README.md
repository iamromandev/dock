# dev.dock.pdf

Works on PDF files from the in folder with pikepdf; results go to the current folder and never replace a file (`-1`, `-2`, ... is used).

## Use

```
dock pdf info <file>
dock pdf merge <file> <file>... [-o name]
dock pdf split <file> [--every N]
dock pdf pages <file> <range> [-o name]
dock pdf rotate <file> <90|180|270> [--pages range] [-o name]
dock pdf compress <file> [--quality low|medium|high] [-o name]
dock pdf decrypt <file> [-o name]
dock pdf encrypt <file> [-o name]
dock pdf images <image> <image>... [-o name]
```

- `range` is a comma list of `N`, `A-B` (A above B reverses) and `A-` (to the end), 1-based; repeats are allowed.
- `split` writes `<name>-pages/<name>-001.pdf`, ... into a new folder (`-1`, `-2` if it exists); `-o` is refused.
- `merge` takes at most 200 files and at most `DOCK_PDF_MAX_PAGES` pages in all; a range may select at most that many pages.
- `pages`, `merge` and `split` build new files, so bookmarks and document info (title, author) are not carried over; `rotate` edits the file as it is and keeps them.
- A file that is damaged or truncated is refused. Only `info` repairs it to read what it can, and then adds a `recovered` row (the page count may be incomplete).
- An input with owner restrictions (printing/copying) opens, but the new file has none; the plugin warns about it.
- `compress` recompresses the images of a scanned PDF as JPEG and downsamples the ones above 100, 150 or 220 dpi (`--quality` low, medium (default) or high), and packs the file. Images with a mask, in a color space other than RGB or gray, drawn inside a form, or in a format such as JBIG2 are left as they are; the plugin says how many. When the result is not smaller than the input nothing is written and the answer is `{"file": null}`. Bookmarks and links are kept; encryption is not (see below).
- `decrypt` writes an unencrypted copy of a file that is encrypted (an error for one that is not). `encrypt` writes an AES-256 copy with the same password for opening and for owner rights.
- `images` makes one page per picture, in the order given, each sized to its picture at 72 dpi. JPEG, PNG, WebP, BMP and TIFF (first frame) are accepted; a gif is refused, and so is a picture of more than 100 million pixels. EXIF rotation is applied, transparency goes onto white, and a JPEG is embedded as it is unless it needs rotating.
- A file that needs a password asks for it through a form, for any action, up to 3 times; cancelling the form cancels the run. `encrypt` asks for the new password twice. Passwords are never an input (so never on a command line), and never appear in a log, message, error or file name. The output of every action but `encrypt` carries no encryption, even when the input had owner restrictions or a password; the plugin warns about it.

| Env var | Default | Meaning |
|---|---|---|
| `DOCK_PDF_MAX_BYTES` | 524288000 | largest input file; merge reads at most 4 times this in all |
| `DOCK_PDF_MAX_PAGES` | 5000 | most pages in one input file, in one merge, or in one range |
| `DOCK_PDF_MAX_PICTURE_BYTES` | 1073741824 | most raw pixel bytes (width x height x channels) all the pictures of one `images` run may add up to; the run fails above it |

## Tests

`uv run pytest tests` drives `src/main.py` over stdio against PDFs that `tests/conftest.py` generates; it needs no Docker.
