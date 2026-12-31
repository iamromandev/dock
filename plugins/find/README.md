# dev.dock.find

Shows the passages of the documents in a folder that match a query, and where each one is. It copies them from your files and writes nothing of its own. No model, no network. PDFs are read with `pypdfium2`; the rest uses the Python standard library.

**It matches words, not meaning.** A passage that shares no word with your query is not found, even when it is about the same thing. If a query misses, reword it with words the document is likely to use.

## Use

```
dock --in ~/notes find "when does the beta ship" [--path <file or folder>] [--max N] [-o name.md]
```

Put the query in quotes: an unquoted `?` is expanded by the shell.

```
1. meetings/2026-02-10.md, "Decisions"
   Agreed: beta goes out on 14 March, not 1 March.

2. calls/audit.srt, 00:12:41
   we can't open the beta before the audit is signed off
```

- `query` (required): words or a question, with at least one letter or digit, at most 2,000 characters (the first 32 distinct words that count are used).
- `--path`: one file or subfolder of the in folder, or of a flow's work folder. A path that goes through a symbolic link inside those folders is refused.
- `--max`: how many passages to show, 1 to 20 (default 8).
- `--output` / `-o`: also save the query and the results as a Markdown file in the current folder; `.md` is added when missing. An existing file is never replaced. In the saved file links, images, HTML and e-mail addresses outside the quoted passages are plain text, and each passage is quoted in a code block. A saved result is never searched again.

## In the app

The cross app shows a screen in place of a form: a search box, and the passages with file, place and the first 300
characters, best first, up to 20. A click on a passage opens its document with the system's default app. For a type that
the app does not open, such as `.docx`, the click shows the file in Finder.

## What is searched

The in folder (`--in`, `[paths] in`, else the out folder) and its subfolders: `.txt`, `.md`, `.srt` and `.vtt` files in UTF-8, `.pdf` files with a text layer and `.docx` files, the extension in any letter case. Hidden files and folders and symbolic links are ignored; files of other types are only counted. A file that can't be used is skipped and the run goes on: the first 10 are listed with the reason. Results saved by `find` are only counted.

Each result says where it is: the heading above (Markdown and Word; `no heading` if there is none), the start time (subtitles), the line (plain text) or the page (PDF). A heading with no text under it is a passage of its own. A heading longer than 200 characters is cut where it names a place.

In a Word file the text of paragraphs and tables is read, but not headers, footers or footnotes. A heading is a paragraph with a heading or Title style or an outline level; text that only looks like a heading is ordinary text.

| Skipped because | What it means |
|---|---|
| `no text, run ocr on it first` | a PDF of pictures, such as a scan: run `dock ocr` on it |
| `no text` | no letter or digit in the file |
| `needs a password` | an encrypted PDF or Word file |
| `damaged` | the file can't be parsed, or reading it failed |
| `takes too long to read` | a PDF or Word file that needs more than 30 seconds |
| `needs too much memory` | a PDF or Word file that needs more than 1 GB |
| `has too much text` | more than 200,000 passages in one file; a PDF or Word file of more than 20 million characters (each Word paragraph counts 50 more than its text); Word XML over 200 MB |
| `too large`, `cannot be read`, `changed while it was read`, `not UTF-8 text`, `name is not UTF-8` | as named |

Ranking ignores case, accents and English word endings ("ship" finds "shipping"). Words of the file's name and folders and of the heading count too. Common English words are ignored unless the query has no others. One file gives at most 5 results while other files still match, and the same text is shown once. Word search does not work for scripts written without spaces (Chinese, Japanese, Thai).

## Limits

| Limit | Value | Env var |
|---|---|---|
| Files in one run | 2,000 | `DOCK_FIND_MAX_FILES` |
| Size of one file | 20 MB | `DOCK_FIND_MAX_BYTES` |
| Size of all files | 100 MB | |
| Passages in one run | 1,000,000 | |
| Text of all passages in one run (UTF-8) | 150 MB | |
| Time to read one PDF or Word file | 30 seconds | |
| Memory to read one PDF or Word file | 1 GB | |
| Text of one PDF or Word file | 20 million characters | |
| Expanded XML of one Word file | 200 MB | |

Over the file count, the total size, the passages or the text of one run, the run fails: choose a smaller folder or use `--path`.

Result: `{"found": bool, "files": [paths, best first]}`, plus `"file"` with `-o`. In a flow a later step can use `{steps.1.file}` and `{steps.1.files[0]}`. The run exits 0 with or without results, and 1 when it fails.

Permissions: `fs:read:in`, `fs:write:cwd`.

## Develop

`make find-test`, `make find-check-ci` (no Docker or model needed; the memory-limit test runs on Linux only).
