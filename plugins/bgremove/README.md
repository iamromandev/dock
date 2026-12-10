# bgremove

Cuts the subject out of an image and saves it with a transparent background, or puts it on a colour, another image or a blurred copy of the original. Plugin id `dev.dock.bgremove` 0.1.0. Needs the `network`, `fs:read:in` and `fs:write:cwd` permissions and the BiRefNet server (`DOCK_BGREMOVE_URL`, port 7868).

    bgremove <image> [--bg COLOR|IMAGE] [--blur N] [-o name]

The image is `.png`, `.jpg`, `.jpeg` or `.webp` in the in folder. `--bg` and `--blur` cannot be used together. The host's manifest inputs cannot have an optional value, so `--blur` always needs a number (`--blur 20`, not a bare `--blur`).

## Examples

    bgremove photo.jpg                       # photo.nobg.png, RGBA with a transparent background
    bgremove photo.jpg --bg '#ff0000'        # photo.nobg.jpg on red (#rgb, #rrggbb or a CSS name such as navy)
    bgremove photo.jpg --bg beach.png        # photo.nobg.jpg on beach.png, scaled to cover and centre cropped
    bgremove photo.webp --blur 20 -o portrait  # portrait.webp, the background blurred with radius 20 (1 to 100)

`--bg` is read as a colour first; if it is not one, it is the name of an image in the in folder (same checks as the main image: it must stay inside the in folder, a symlink out of it is refused, only the supported extensions). A value that is neither is an error that names both readings. Alpha forms (`#rgba`, `rgba()`) and functions (`rgb()`, `hsl()`) are not colours here.

## How it works

1. The image is opened safely (size limits, EXIF orientation, 16-bit and palette modes to 8-bit RGB).
2. A copy of at most 2048 px on its longest side goes to the server, which answers a mask of the same size.
3. The mask is scaled up to the full image with BICUBIC and used as the alpha (cutout) or as the composite mask over the colour, the background image (scaled to cover the frame, centre cropped) or the Gaussian blur of the original. Above 4 MP the blur runs on a reduced copy with the radius scaled the same, and is scaled back up.
4. The result is encoded in memory, written to a hidden `.part` file and linked to its name when done.

## The server

`server/` is a small stdlib HTTP server around BiRefNet_lite (`GET /health`, `POST /mask`), pinned to revision `aa62cd87eafb9cc43056d08ef3615a14628b831d` of `ZhengPeng7/BiRefNet_lite`. It binds 127.0.0.1 on port 7868. The first start downloads the model (about 170 MB) into the Hugging Face cache (`~/.cache/huggingface`); after that it works offline. The host starts it from the `[server]` section of `plugin.toml` (start timeout 900 s, since the first start also builds the environment). The plugin reaches it at `http://host.docker.internal:7868`, or at `DOCK_BGREMOVE_URL`. See `server/README.md` for pinned versions and what was tried.

## Formats and output naming

| Mode | Output |
| --- | --- |
| no `--bg`, no `--blur` | `<stem>.nobg.png`, RGBA PNG |
| `--bg` or `--blur`, PNG in | `<stem>.nobg.png`, RGB PNG (no alpha) |
| `--bg` or `--blur`, JPEG in | `<stem>.nobg.jpg`, JPEG quality 92 |
| `--bg` or `--blur`, WebP in | `<stem>.nobg.webp`, WebP quality 90 |

The ICC profile of the input is kept when it describes RGB. Nothing else is copied: EXIF orientation is applied to the pixels and the rest of the metadata (EXIF, XMP, GPS) is dropped, for every output. A `--bg` colour and a `--bg` image are converted into the profile of the input (an image or colour without a profile counts as sRGB; an input without one gets sRGB). If the name is taken the run writes `<stem>.nobg-2.<ext>` and so on; nothing is ever overwritten. `-o name` uses that name and adds the extension if missing; an `-o` that ends in another image extension than the result (`-o x.png` for a JPEG result) is a usage error. `--blur` outside 1 to 100 is a usage error too.

## Limits

At most 50 megapixels and 100 MB per image (also for the `--bg` image), at least 64 px on a side, and at most 2048 px on the longest side goes to the model (the mask is scaled up from that). Animated files use their first frame, with a warning. An image with transparency (RGBA, gray with alpha, palette with transparency), as the input or as the `--bg` image, is flattened onto white before use, so transparent pixels become white, not black. Only a `.png`, `.jpg`, `.jpeg` or `.webp` can be a `--bg` image.

Memory at 50 MP: the loaded RGB image is 150 MB. A cutout adds a 200 MB RGBA result; a colour needs a 150 MB result plus 150 MB for the colour layer and a 50 MB mask; a blur works on a reduced copy (about 12 MB) plus the 150 MB result. A background image is opened only after the server has answered, resized once straight to the frame (the crop is computed in the source, so no larger intermediate exists) and released before compositing: the peak is while it is being opened (its own RGB, up to 150 MB, next to the 150 MB subject and the 50 MB mask) and then the subject, mask, fitted copy and result (about 500 MB). Plan for roughly 0.5 to 0.7 GB per run.

## Timing

About 7 to 13 s per image on a CPU (the model run dominates); compositing takes a fraction of a second, a blur on a 50 MP image a few seconds.

## Cancel and failure

On a cancel or a failure (the server is down, it is busy, an image is unreadable) the `.part` file is removed and nothing is left in the output folder. An unreachable server error names `DOCK_BGREMOVE_URL`. A mask with under 0.5% foreground warns that no subject was found.

## Known limits

- Edge colour: the soft edge of the mask keeps the colour of the old background, so a thin halo can show when the new background is very different. Removing it (blur fusion) needs per-pixel float maths that Pillow alone does not do cheaply, and the plugin container has no numpy, so it is not done.
- The server keeps working on a request after the client hangs up (a cancel); the next request waits for it.
- `--blur` always needs a value.

## Weights from a paired machine

The model files (about 170 MB, the pinned revision) can come from another machine you paired with `dock mesh pair`, instead of the internet: run `dock mesh pull bgremove`, or let dock do it before the server starts (`[mesh] weights_timeout` in `config.toml`, seconds, `0` turns it off). The other machine must have turned sharing on with `dock mesh share weights on` and be running `dock mesh serve`. Every file is checked against `weights.lock.json`.

## Tests

`uv run pytest` in this folder runs the tests against a stand-in server. In `server/`, `uv run pytest` runs the HTTP tests with a fake engine; `BGREMOVE_MODEL=1 uv run pytest tests/test_engine.py` also runs the real BiRefNet_lite model.
