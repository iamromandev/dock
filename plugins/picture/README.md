# dev.dock.picture

Converts, resizes, compresses, crops, rotates and cleans still images: one, several or a whole folder. The originals are never changed, and new files carry no location or other hidden data unless you ask for it. No model, no network. Images are read and written with `Pillow` and `pillow-heif`.

## Use

```
dock --in ~/Downloads picture info IMG_2041.HEIC
dock --in ~/Downloads picture convert IMG_2041.HEIC
dock --in ~/Downloads picture resize . --size 1600
dock --in ~/Downloads picture compress scan.png --to webp --under 500KB
dock --in ~/Downloads picture crop team.jpg --shape 1:1
dock --in ~/Downloads picture rotate scan.png --turn 90
dock --in ~/Downloads picture strip photo.jpg
```

| Action | What it does |
|---|---|
| `info` | shows format, width and height as the picture is seen, file size, and whether it holds a location and other hidden data. It never shows the location itself, and writes no file |
| `convert` | saves as JPEG, or as `--to` says |
| `resize` | needs `--size`: `1600` (longest side), `1200x` (width), `x800` (height) or `1200x800` (exactly that: scaled to cover it, the overhang cut evenly). A smaller image is not enlarged without `--enlarge` |
| `compress` | saves with medium quality, and only if the file gets smaller |
| `crop` | needs `--shape W:H` (the largest area of that shape, from the middle) or `--box X,Y,W,H` (pixels from the top left of the picture as it is seen) |
| `rotate` | needs `--turn 90`, `180` or `270`, clockwise |
| `strip` | removes the hidden data of a JPEG, PNG or WEBP file without re-saving the picture: every pixel stays the same |

Options for all but `info` and `strip`:

- `--to`: `jpg`, `png`, `webp` or `avif`. Without it the extension of `-o` decides, else the format stays the same; HEIC then becomes JPEG and TIFF becomes PNG.
- `--quality`: `low`, `medium` or `high` (default `high`, for `compress` `medium`). It has no effect on PNG.
- `--under`: the most a file may be, such as `500KB` or `2MB` (1 KB is 1000 bytes). It lowers the quality below the usual one, never the dimensions, and can't be combined with `--quality`.
- `--keep-metadata`: keeps the EXIF and XMP data, such as the date, the camera and the location.

## Where the results go

Into the current folder, or dock's `--out` folder, which must be on a disk that has hard links (exFAT, common on USB sticks and SD cards, has none). An existing file or folder is never replaced: a taken name gets the next free number (`photo-2.jpg`).

- **Files:** `convert` keeps the name with the new extension. The others add `-resized`, `-compressed`, `-cropped`, `-rotated` or `-clean`.
- **A folder** (`.` is the in folder itself): all results go into one new folder, such as `Downloads-resized`, and keep their names. Only images directly in the folder are used; `--subfolders` adds the rest and keeps the subfolders. Hidden files and symbolic links are ignored, and other files are only counted.
- **`-o`** names the file when there is one image, and else a new folder for all of them, where they keep their names. A folder together with anything else needs it.

`resize . --subfolders` run twice in the same folder also picks up the results of the first run, since those are ordinary images.

If an image can't be done, the others go on; the first 10 that were not done are listed with the reason. The run fails only when no image was done. A cancelled run, or one that fills up the disk, leaves nothing behind, except a new folder in which something else has put a file meanwhile, and whatever has taken the place of a result.

## What is removed and what is kept

| | New files | With `--keep-metadata` | `strip` |
|---|---|---|---|
| EXIF (location, date, camera), XMP | removed | kept, without maker notes | removed |
| Embedded previews, which can show the uncropped photo | removed | removed | removed |
| IPTC, comments, text chunks (AI prompts too), data after the image | removed | removed | removed |
| Colour profile | kept if it still applies | the same | kept |
| Rotation mark | the picture itself is turned upright | the same | kept if the picture needs it |

`strip` doesn't find data hidden inside the compressed picture data or the colour profile, since it keeps both as they are. `info` doesn't either, nor bytes in a TIFF that none of its tags point to.

XMP data that holds a preview or is UTF-16 is removed even with `--keep-metadata`, and so is metadata too large for a JPEG, with a note.

Transparent parts stay in PNG, WEBP and AVIF and become white in JPEG. CMYK becomes RGB, and more than 8 bits per channel becomes 8. The run says so each time, except for AVIF files with 10 bits, which can't be told apart. The extra brightness layer of an HDR photo is dropped. Colours described in a way the plugin can't carry over, such as HDR ones, get a note that they may look different.

## Formats and limits

It reads HEIC/HEIF, JPEG, PNG, WEBP, TIFF and AVIF, and goes by the content, not the extension; in a folder the extension decides which files are looked at. Animated and multi-page images and camera RAW files are not supported.

| Limit | Value | Env var |
|---|---|---|
| Images in one run | 2,000, at most 10,000 | `DOCK_PICTURE_MAX_FILES` |
| Size of one file | 100 MB | |
| Pixels of one image, before and after | 100 megapixels | |
| Longest side of a result | 65,500 pixels as JPEG, 16,383 as WEBP | |
| Time for one image | 120 seconds | |
| Memory for one image | 1.5 GB | |
| Size of one result | 1 GB | |

An AVIF of more than about 30 megapixels needs too much memory to write; use `--to webp` or `jpg`. Each image is opened in a process of its own, so a damaged or hostile file can't end the run.

Result: `{"files": [paths, in input order], "file": the first, "count": N}`, plus `"folder"` when a new folder was made; `info` gives only `count`. In a flow a later step can use `{steps.1.file}` and `{steps.1.files[0]}`, but it only finds the file if the in and out folders are the same or the result is in the flow's work folder.

Permissions: `fs:read:in`, `fs:write:cwd`.

## Develop

`make picture-test`, `make picture-check-ci` (no Docker needed; the memory-limit test runs on Linux only).
