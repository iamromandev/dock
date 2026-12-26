# dev.dock.describe

Has a local vision model describe your images, and writes one Markdown file with a description, keywords and any short readable text for each. `find` can then search that file: `dock find "red drum"` leads to `IMG_0123.HEIC`. The images are never changed.

**It takes about 25 seconds per image** (measured on an M1 with 16 GB), so 200 images take about 1 hour 25 minutes. A stopped run goes on where it was.

## Before the first run

```
ollama pull qwen2.5vl:7b
dock plugin install plugins/llm
dock plugin install plugins/describe
```

The model is a 6 GB download and needs about 5.3 GB of memory while it works. `describe` needs the `llm` plugin 0.2.0 or newer and a dock that can pass images to it; with an older one the run stops and says which to update.

## Use

```
dock --in ~/Downloads describe IMG_2041.HEIC
dock --in ~/Downloads describe Holiday
dock --in ~/Downloads describe . --subfolders -o downloads
dock describe --forget
```

- `files`: one or more images and folders in the in folder (`.` is the in folder itself). Only images directly in a folder are used; `--subfolders` adds the rest. Hidden files and symbolic links are ignored, and other files are only counted.
- In the cross app the images can be picked from anywhere, when the server runs with `--pick-files`. Then only files can be picked, at most 100 for a run: for a folder, or for more images, use the command line or a server without `--pick-files`. Of two picked images with one name, the second is called `x-2.jpg` in the result.
- `--model`: another vision model of your Ollama (default `qwen2.5vl:7b`).
- `--output` / `-o`: the name of the Markdown file; `.md` is added when missing.
- `--forget`: removes everything remembered (see below). It stands alone.

An entry:

```markdown
## IMG_0123.HEIC

A red drum with a white drumhead and two wooden drumsticks resting on it.

Keywords: drum, red, drumsticks, music, percussion, instrument

Text: PEARL EXPORT
```

With one image the entry is also printed. During a longer run the bar shows how many images are done and, from the third on, about how long is left. Keep the Mac awake for it (`caffeinate -i dock ...`): asleep, the run pauses, or the image in work fails by its time limit.

## Where the result goes

Into the current folder, or dock's `--out` folder, which must be on a disk that has hard links (exFAT, common on USB sticks and SD cards, has none). The name is `<folder>-descriptions.md` for one folder, `<image>-description.md` for one image, and else `descriptions.md`. An existing file is never replaced: a taken name gets the next free number (`Holiday-descriptions-2.md`).

**A second run writes a second full file**, with the entries of the first one in it. As long as both lie in the folder you search, `find` shows each match twice: delete the older one.

If an image can't be described, the others go on, and each one that was not described is listed with the reason; the next run tries it again. The run fails, and writes no file, when no image was described, when the model can't be used (Ollama is off, the model is missing or can't see images), or when the model fails on 5 images in a row. The same command then goes on after those 5. A cancelled run writes no file either. What such a run finished is remembered.

## How far to trust it

- **A wrong description can't be detected.** In a trial with 20 macOS pictures 19 were right, and one drawing of a river was called an abstract landscape. Those pictures were easier than most snapshots.
- **The trial had no pictures of people.** The model is told to describe them only in general terms ("a man holding a baby") and never to name anyone or guess at ethnicity, religion or health, but how well it keeps to that is untested.
- Descriptions and keywords are in English, whatever the picture shows; the text in the picture stays in its own language. It is at most about 15 words: use `ocr` for full pages.
- An answer that is empty, incomplete or in another script is asked for once more, and then the image is listed as not described.

## What is remembered

Each description is kept at once in the plugin's private folder in the dock home, which only you can read: the description, the keywords and the text, under a hash of the image's content, the model and the version of the prompt. For an image the model failed on, only that is kept, under the same kind of hash. Neither an image nor its name or folder is kept. The same image is then not asked for again, also under another name; the run says how many came from memory.

`dock describe --forget` removes all of it. Files already written stay. If you `ollama pull` a newer version of a model under the same name, the old descriptions are still used: run `--forget` first to have them made again.

If the memory is damaged or can't be written, the images are described again and a note says so.

## Where the images go

To the model only, as a copy of at most 1024 pixels without location, date, camera or other hidden data. The model runs in this Mac's Ollama, or on the paired machine if you chose one with `dock mesh use llm`; the copies are then sent there.

## Formats and limits

It reads HEIC/HEIF, JPEG, PNG, WEBP, TIFF and AVIF. A named file goes by its content; in a folder the extension decides which files are looked at. Animated and multi-page images, videos and camera RAW files are not supported.

| Limit | Value | Env var |
|---|---|---|
| Images in one run | 2,000 | `DOCK_DESCRIBE_MAX_FILES` |
| Size of one file | 100 MB | |
| Pixels of one image | 100 megapixels | |
| Time to read one image | 120 seconds | |
| Memory to read one image | 1.5 GB | |
| Time for one answer of the model | 180 seconds | |

Each image is opened in a process of its own, so a damaged or hostile file can't end the run.

Result: `{"file": path of the Markdown file, "count": images described}`; `--forget` gives only `count`, the number removed. In a flow a later step can use `{steps.1.file}`, but it only finds the file if the in and out folders are the same or the result is in the flow's work folder.

Permissions: `llm`, `fs:read:in`, `fs:write:cwd`.

## Develop

`make describe-test`, `make describe-check-ci` (no Docker, Ollama or model needed; the memory-limit test runs on Linux only).
