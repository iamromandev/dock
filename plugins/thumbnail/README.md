# dev.dock.thumbnail

Makes a thumbnail PNG: a picture from the local image server (`dev.dock.image`) with a title drawn on it.

## Use

```
dock thumbnail <title|file> [--format youtube|square|vertical] [--title T] [--prompt P] [--no-text] [--seed N] [-o name.png]
```

- `<title|file>`: a title of 1 to 80 printable characters, or a `.txt` or `.md` file in the in folder (at most 200 KB, not empty; the first 12,000 characters go to the model). A name ending in `.txt` or `.md` (no spaces) that does not exist in the in folder is refused (use `--title` to draw it); one that exists but is not a readable file (outside the in folder, a folder) is refused.
- `--title T`: the title to draw (1 to 80 printable characters). It replaces the input title and the model's title.
- `--prompt P`: the image prompt (1 to 400 printable characters), used as given. Without it the local model writes one (a scene with no text, letters or logos). A title input with `--prompt` makes no model call.
- `--no-text`: draws nothing; the picture is the plain crop. For a file input the model is asked only for the prompt.
- `--seed N`: 0 to 4294967295, passed to the image server. The seed used is reported.
- `-o name.png`: the output name in the current folder (must end in `.png`). Default `thumbnail-<slug>.png` (lowercase ASCII words of the title, at most 50 characters, or `thumbnail.png` when none are left; for `--no-text` with a file and no title, the file name). A taken default name gets `-2`, `-3` ... ; an existing `-o` file is an error. A file is never overwritten, and a cancelled or failed run leaves none.

For a file input the model also writes a title of 6 words or fewer unless `--title` or `--no-text` is given. The input text is marked as untrusted data in the model prompt; the model's reply is used only as the prompt (control characters removed, at most 400 characters) and the title (quotes and one trailing period removed, at most 80 characters). An empty or invalid reply is asked for once more, then the command fails.

## Formats

| format | size | generated at |
|---|---|---|
| `youtube` (default) | 1280x720 | 1280x720 |
| `square` | 1080x1080 | 1088x1088 |
| `vertical` | 1080x1920 | 1088x1936 |

The image server needs multiples of 16, so the picture is generated a little larger, then the centre is cropped and resized to the exact size with LANCZOS. The plugin refuses anything that is not a PNG of the requested size, decodes at most 8,000,000 pixels and reads at most 30 MB from the server. The server is at `DOCK_IMAGE_URL` (default `http://host.docker.internal:7860`); when it is down the error names it.

## Text style

DejaVu Sans Bold, white with a black stroke of 6% of the font size, on a black band at 55% opacity (the text block plus padding). The font size starts at 11% of the height and shrinks in steps of 4% of the height down to 4%; at each size the title wraps on words into at most 3 lines that fit within 90% of the width. At the smallest size a word that still does not fit is broken, and text past three lines is cut with an ellipsis. The block's bottom sits at 92% of the height for `youtube` and `square`; for `vertical` the block is centred at 30% of the height.

## Latin script only

The bundled font has no Chinese, Japanese, Korean, Arabic, Hebrew or emoji glyphs (it covers Latin, Greek, Cyrillic and more). A title with a character the font cannot draw (checked with the font's own character map, via fontTools) fails with `the title uses characters the font cannot draw; use --no-text or a Latin-script --title`, before any image is requested. Use `--no-text` or give a Latin-script `--title`.

## Font licence

`src/fonts/DejaVuSans-Bold.ttf` is DejaVu Sans Bold. Its licence (Bitstream Vera and DejaVu, free to use, copy and distribute) is `src/fonts/LICENSE`, the `LICENSE_DEJAVU` file shipped with matplotlib. The image copies the whole `src/` folder, so both ship together.
