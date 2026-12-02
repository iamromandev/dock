# dev.dock.web

Fetches one web page and saves its main content (trafilatura) as readable Markdown in the current folder.

## Use

```
dock web <url> [-o name] [--no-links] [--no-images]
```

- `url`: http or https with a host. No scheme means `https://`. The fragment is dropped, the domain becomes punycode, spaces are percent-encoded. `user:password@` and any other scheme are refused (`web: only http(s) URLs are supported`).
- `-o name`: a plain name (no slash); `.md` is added if missing.
- `--no-links` keeps only the link text, `--no-images` drops images. Tables are kept; comments are not.
- Output: `# <title>`, then `Source: <final url>[ · Author: a][ · Date: d]`, then the body, with relative links and image URLs made absolute. The file is `<slug of the title>.md` (without a title: the last URL path segment, else the host). An existing file is never replaced: `-1`, `-2`, ... is used. Under 50 characters of content (a page that needs JavaScript) fails and writes no file.
- Progress lines: `fetching <host>…`, `extracting…`, `wrote <name> (<n> words)`. The flow output is `{"file": name}`. A cancel stops within 2 s and leaves no file.

## Safety

- Every address a host name resolves to must be public (loopback, private, link-local, multicast, reserved, unspecified and IPv4-mapped forms are refused with `web: <host> is a private address`). The connection goes to the address that passed the check, so DNS is never asked again (no rebinding); https checks the certificate against the host name.
- Redirects are followed by hand, at most 5, and each hop is checked again.
- Only status 200 with `text/html` or `application/xhtml+xml`; other types are an error (`use dm to download it`).
- The body is capped both as sent and after gzip or deflate decompression, and the whole fetch has a deadline (`DOCK_WEB_TIMEOUT`; a timer hangs up on the connection at the deadline, so a server that sends one byte at a time cannot extend it). A body shorter than its `Content-Length` is an error (`the page was cut off`).
- `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY` are ignored: the plugin connects directly to the addresses it has checked, so a proxy setting can never route a request around the check.
- Extraction (after the fetch) has its own fixed limit of 30 s, not what is left of `DOCK_WEB_TIMEOUT`; a cancel ends it at once. `<noscript>`, `<script>`, `<style>` and `<template>` content is ignored, so a page that only says "enable JavaScript" is reported as having no readable content.

| Env var | Default | Meaning |
|---|---|---|
| `DOCK_WEB_ALLOW_PRIVATE` | off | `1` or `true` allows private addresses (for a page on your own network) |
| `DOCK_WEB_MAX_BYTES` | 10485760 | largest body, compressed and decompressed |
| `DOCK_WEB_TIMEOUT` | 20 | seconds for the whole fetch |

Charset: the Content-Type header, then a `<meta>` tag in the first 4 KB, then UTF-8 with replacement characters.

## Tests

`uv run pytest tests` drives `src/main.py` over stdio and `fetch` against local HTTP servers; it needs no Docker or internet. The HTML fixtures in `tests/fixtures` are hand-made. `trafilatura` is pinned in the Dockerfile and in `pyproject.toml`.
