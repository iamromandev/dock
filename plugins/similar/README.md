# dev.dock.similar

Finds photos in a folder that show nearly the same picture, such as burst shots, exact copies and resized or re-saved versions, and writes one HTML page that shows each group side by side with a suggested photo to keep. It never deletes, moves or changes a photo: you do that yourself, in Finder.

It compares the pictures with plain maths: no model, no network. About 800 photos take a minute (measured on an M1 with 16 GB).

## Use

```
dock plugin install plugins/similar
dock --in ~/Downloads similar Holiday
dock --in ~/Downloads similar . --subfolders
dock --in ~/Downloads similar Holiday --match strict -o trip
```

- `files`: one or more images and folders in the in folder (`.` is the in folder itself). All of them are compared with each other. Only images directly in a folder are used; `--subfolders` adds the rest. Hidden files and symbolic links are ignored, and other files are only counted.
- `--match`: how alike the photos have to be: `strict`, `normal` (the default) or `loose`.
- `--output` / `-o`: the name of the page; `.html` is added when missing.

Then open the page in a browser.

## The page

Each group shows the photos with their name, size in pixels, file size and the date they were taken, and marks one as "Suggested to keep". The suggested one has the most pixels; among equals it is the clearly sharper one, then one with a date, then the larger file. Files with the same content are marked as exact copies.

- **The suggestion is only a hint.** It can't tell who blinked or smiled.
- **The page holds small copies of your photos** (at most 320 pixels a side), so whoever gets the page can see them. They hold no location, camera or other hidden data.
- The page works offline, has no scripts and no links to the originals. Look a photo up by its name to open or delete it.
- Images that can't be read are listed at the end with the reason.

It goes into the current folder, or dock's `--out` folder, which must be on a disk that has hard links (exFAT, common on USB sticks and SD cards, has none). The name is `<folder>-similar.html` for one folder and else `similar.html`. An existing file is never replaced: a taken name gets the next free number (`Holiday-similar-2.html`). If nothing is similar, the run says so and writes no page.

## How far to trust it

- In a trial on 796 photos the user judged 10 groups of each setting, and all 30 were right. `strict` found 68 groups, `normal` 97 and `loose` 129.
- **Groups can be missing.** Nobody has counted the look-alikes that were not found. Try `--match loose` if you miss some.
- Every photo in a group matches the suggested one. A photo that only resembles another one of the group is left out, and is not shown if it matches nothing else.
- Pictures that are alike by nature, such as screenshots of one app or scanned pages, can end up in one group.
- Turned and mirrored copies are not found. A photo that is only stored sideways, with a rotation mark, is. **A copy cropped by a few percent can be grouped**; one that is cropped more usually isn't.

## Formats and limits

It reads HEIC/HEIF, JPEG, PNG, WEBP, TIFF and AVIF. A named file goes by its content; in a folder the extension decides which files are looked at. Animated and multi-page images, videos and camera RAW files are not supported.

| Limit | Value | Env var |
|---|---|---|
| Images in one run | 2,000 | `DOCK_SIMILAR_MAX_FILES` |
| Size of one file | 100 MB | |
| Pixels of one image | 100 megapixels | |
| Time to read one image | 60 seconds | |
| Memory to read one image | 1.5 GB, four images at a time | |

Each image is opened in a process of its own, so a damaged or hostile file can't end the run. The run fails if fewer than two images can be read.

Result: `{"file": path of the page, "groups": number of groups, "extras": photos besides the suggested ones}`; `file` is left out when no page was written, so a flow step that uses `{steps.1.file}` needs a folder with look-alikes. Such a step only finds the page if the in and out folders are the same or the page is in the flow's work folder.

Permissions: `fs:read:in`, `fs:write:cwd`.

## Develop

`make similar-test`, `make similar-check-ci` (no Docker needed; the memory-limit test runs on Linux only).
