# dock radio server

Host-side server for the radio plugin: plays internet radio through the Mac's speakers with `ffplay`, keeps favorite
stations and remembers the plugin's last search. The sound must come out of the host, so this cannot run in a
container; the radio plugin (in a container) calls it at `http://host.docker.internal:7864`.

Standard library only at runtime (no dependencies).

## Start

```sh
uv run --project plugins/radio/server python plugins/radio/server/src/serve.py
```

Binds `127.0.0.1` only; port from `DOCK_RADIO_PORT` (default 7864). Apple Silicon macOS only (the project resolves for
`darwin`/`arm64`). `SIGTERM` and `SIGINT` stop the player before the server exits.

Requires `ffplay` on `PATH`: `brew install ffmpeg`. Without it `POST /play` answers 500 `ffplay not found; install ffmpeg`. `ffplay` runs with stdin closed and
`-protocol_whitelist http,https,tcp,tls,crypto` (no `file:`, `concat:` and the like), its output is discarded, and the
URL is its last argument.

Tests (no ffplay or network needed): `cd plugins/radio/server && uv run pytest tests`

## API

A station is `{"name": str, "url": str, "country": str, "tags": str, "bitrate": int}`. `name` and `url` are required;
`country` and `tags` default to `""` and `bitrate` to `0`. Types are checked on every input (bad ones: 400). `name`,
`country` and `tags` are cleaned (control characters and escape sequences dropped, whitespace collapsed, at most 200
characters); a `url` with spaces or control characters is refused.

- `GET /health` gives `{"ok":true}`.
- `POST /play` body `{"station": Station}`. The URL must be http(s), without user info, at most 2000 characters, with
  no `#`, `\`, space or control character and a port other than 0 (a non-ASCII host becomes punycode, scheme and host
  are lowercased), and every address its host resolves to must be public (no loopback, private, link-local, multicast, reserved or
  unspecified address, IPv4 or IPv6, including IPv4-mapped IPv6). Redirects are followed by the server (HEAD, or a
  ranged GET when HEAD is refused with 405 or 501; at most 5 hops, 15 s for all hops and name lookups together; each
  `Location` is checked for unsafe characters before and after it is resolved against the URL) and each hop is checked
  the same way, connecting to the vetted address. The final URL, rebuilt from the vetted parts, is what `ffplay` opens
  and what `/now` reads the title from. A Shoutcast v1 `ICY 200 OK` reply counts as reachable. 200 `{"playing": Station}`; bad URL 400 with the reason; no `ffplay` 500; a stream
  that `ffplay` leaves within about 2 s 502 `{"error":"stream could not be opened"}`; at most 2 checks and title
  lookups run at once, more get 503 `busy`; any other failure 500 `{"error":"<Type>: message"}` (at most 500
  characters, the traceback goes to stderr). A new play replaces the running one.
- `POST /stop` gives `{"stopped": bool}` (whether something was playing). It needs no body and no `Content-Length`.
- `GET /now` gives `{"station": Station|null, "title": str|null}`. The title is the stream's ICY `StreamTitle`, read from
  the final URL that `ffplay` plays, vetted again, over a connection to a vetted address (no redirects followed, at
  most 5 s for lookup, connection, headers and reads together, and 64 KB) only while playing; Shoutcast v1 replies are
  read too. It is null when the stream has no ICY metadata or on any problem, and is reused for 5 s per URL. 503
  `busy` when 2 lookups already run. `station` is null once `ffplay` has exited (for example when the stream dropped).
- `PUT /last` body `{"stations": [Station, ...]}` (at most 20) stores the plugin's last search in memory (lost on
  restart); `GET /last` gives `{"stations": [...]}`.
- `GET /favorites` gives `{"favorites": [{"name","station"}, ...]}`; `POST /favorites` body `{"name","station"}` gives
  200 `{"saved": ...}`, 409 for an existing name (names are case-sensitive), 400 beyond 200 favorites;
  `DELETE /favorites` body `{"name"}` gives 200 `{"removed": name}` or 404. Favorites live in
  `~/.config/dock/radio.json`, written atomically; a file with invalid JSON or an invalid shape is renamed `radio.json.bad-<UTC timestamp>` (never
  overwriting an earlier one) and replaced by an empty list (a note goes to stderr); a read error such as a permission
  problem is a 500 and leaves the file alone. Writes are flushed to disk (file and directory); `~/.config/dock` is
  created with mode 0700 (an existing one keeps its mode).
- Every route rejects a `Host` header other than `127.0.0.1`, `localhost` or `host.docker.internal` (with or without a
  port; missing too) with 403, which blocks browser and DNS-rebinding requests to the server itself. Every `POST`,
  `PUT` and `DELETE` needs `Content-Type: application/json` (else 415, which also stops cross-site form posts), a
  `Content-Length` of at most 65536 (else 413), valid JSON and fields (else 400). Other methods get 405 and unknown
  paths 404; a stalled client is dropped after 30 s. Control characters and Unicode format characters (bidi overrides,
  zero-width) are dropped from station names and titles.

## Known gaps

- HLS: `ffplay` plays HLS (`.m3u8`) playlists, but the playlist's segment and key URLs are fetched by `ffplay` itself and
  are never checked against the public-address rule, and an HLS stream has no ICY title (`title` is null). Playlist
  files (`.pls`, `.m3u`) are not resolved either: pass the stream URL.
- DNS rebinding race: the host is resolved by the check and again by `ffplay` when it connects. A DNS server that
  answers a public address first and a private one next can make `ffplay` open a private address. The same applies to
  each redirect hop. The server's own requests (checks and title) do connect to the vetted address. Closing the gap
  for `ffplay` would need it to connect to the vetted address.
- `ffplay` follows redirects itself, so a server can answer the checker with a public stream and `ffplay` with a
  redirect to a private address (or answer differently by User-Agent). Only the first URL and the checker's view of
  the redirect chain are vetted.
- A hard kill of the server (`SIGKILL`, a crash) can leave `ffplay` running: it lives in its own session and is only
  stopped by `/stop`, `/play` or the `SIGTERM`/`SIGINT`/exit handlers.
- IPv6 addresses that embed an IPv4 one: IPv4-mapped ones are judged by the IPv4 address; NAT64 (`64:ff9b::/96`), 6to4
  and Teredo ones are refused as reserved or non-global by the standard library.
- A TLS handshake that drips bytes is only bounded per read, not by the overall deadline.
