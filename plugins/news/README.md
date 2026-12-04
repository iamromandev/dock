# dev.dock.news

Searches recent news on a topic and has the local model write a Markdown digest. Searches run on the plugin's own local SearXNG server (`server/`, port 7866), so no account or API key is needed.

## Use

```
dock news "<topic>" [--since 24h] [--max 20] [-o PATH]
```

- `topic`: 1 to 200 printable characters.
- `--since`: `<n>h` or `<n>d` from `1h` to `7d` (default `24h`).
- `--max`: 1 to 30 results (default 20).
- `-o PATH`: the output file name in the current folder (default `news-<topic-slug>-<YYYYMMDD>.md`, or `news-<YYYYMMDD>.md` when the topic has no ASCII letters or digits). An existing file is never overwritten: `-o` fails if the name is taken, and a default name gets `-2`, `-3` ... added.

## Output

The plugin searches the news on its SearXNG server (`DOCK_NEWS_SEARX_URL`, default `http://host.docker.internal:7866`), keeps http(s) stories dated inside the window with no duplicate links or titles (newest first, at most `--max`), and has the local model write a short English digest in themed `##` sections, each claim cited as `[n]`. Citations to numbers that are not in the list are removed (a warning says how many). If the model's answer has no valid citation it is asked once more, then the command fails.

The file is:

```
# News: <topic>
_<start> – <end> UTC, <n> stories_

<the digest>

## Sources
1. [title](url) — domain, YYYY-MM-DD
```

The Sources list is written from the search data, never by the model.

## No news

When no story is left (or every engine is down) the command fails with `no news for "<topic>" in the last <since>`, naming the engines that did not answer. No file is written and the model is not called.

## Privacy

The topic goes through your local SearXNG to outside news search engines (DuckDuckGo, Brave, Wikinews, Qwant, Mojeek), which see your IP address and the query. SearXNG removes nothing from the query text itself. Do not put anything secret in a topic.

## Server

`server/` is a uv project that installs SearXNG from git, pinned to one commit, and serves it with waitress on `127.0.0.1` (port from `DOCK_SERVER_PORT` or `PORT`, default 7866). It writes a fresh `settings.yml` with a random secret key into a temp folder on each start, with the JSON format on, the limiter off and only news engines enabled. The plugin finds it at `http://host.docker.internal:7866` by default; set `DOCK_NEWS_SEARX_URL` to another http(s) URL to override it (an invalid value fails with `DOCK_NEWS_SEARX_URL is not a valid http(s) URL`). The server answers only requests whose `Host` header is `127.0.0.1`, `localhost` or `host.docker.internal` (403 otherwise), and exits with a clear message when its port is already in use.

Dates: the server runs with `TZ=UTC`, so a result date without a zone is read as UTC, and a date without a time counts as noon UTC. Results with no date or an out-of-range one are dropped; when nothing is left the message says how many had no date.

Permissions: `llm`, `network`, `fs:write:cwd`.

## Develop

```
cd plugins/news && uv run pytest tests
cd plugins/news/server && uv run pytest
```
