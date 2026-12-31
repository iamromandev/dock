# dock radio plugin

Searches internet radio stations (the [Radio Browser](https://www.radio-browser.info) directory) and plays them on this
Mac through the local [radio server](server/README.md). The plugin runs in a container, so the sound comes from the
host-side server, not from the plugin. Standard library only; permission `network` only.

## Usage

```sh
dock radio search jazz --country GB --tag soul   # numbered list of up to 20 stations, best known first
dock radio play 2                                # station 2 of the last search
dock radio play "My favorite"                    # a saved favorite (exact name), else the top directory result
dock radio now                                   # what is playing, with the stream's current title
dock radio stop
dock radio fav add 2 "my station"                # save station 2 of the last search as a favorite
dock radio fav list
dock radio fav remove "my station"
```

`search` needs words, `--country` (a name, or a 2-letter code) or `--tag`. Quote any name or search of several
words: `dock radio search "smooth jazz"`, `dock radio fav add 3 "Jazz FM"`. The host passes at most 4 positional words, so
unquoted words beyond that are rejected or lost. A number for `play` is a list number only if a search is stored and the
number is within it; otherwise it is looked up as a favorite, then as a station name.
`search` stores its list on the server (in memory), which is what `play <n>` and `fav add <n>` read. If the server is
down, `search` still prints the list with a note.

A station can also be named by its id in the directory, and a favorite by exactly its name, also one that is a number.
The app's screen uses these:

```sh
dock radio play --station <id>                   # the station with this id
dock radio fav add "my station" --station <id>   # save it
dock radio play 2 --favorite                     # the favorite named "2", not the second of the list
```

When the station or the favorite is gone, the run fails and nothing else plays.

## In the app

The cross app shows a screen in place of a form: a search with the filters Country and Genre, both with the 30 biggest
values as suggestions (any other text can be searched). Stations has the results: click one to play it, or "Save" to make
it a favorite. Favorites plays one on a click and has "Remove". The bar at the bottom shows what is playing, with "Stop".
Lists of languages are only in the terminal.

## Browse channels

```sh
dock radio channels                      # the 30 genres with most stations, with counts
dock radio channels genres jazz          # genres whose name contains "jazz", any case (also: countries, languages)
dock radio channels jazz                 # the top 20 stations of the genre "jazz"
dock radio channels country DE           # a country, by name or 2-letter code
dock radio channels country United Kingdom
dock radio channels language german
```

A filter word is matched against the whole list (all of about 11,500 genres), not only the top 30. Station lists are
numbered and stored like `search` results, so `dock radio play 2` plays station 2. A genre of several words needs
quotes: `dock radio channels "smooth jazz"`; a country or language may take two words unquoted. `--country` and
`--tag` belong to `search`, not `channels`. A genre literally named `genres`, `countries`, `languages`, `country` or
`language` cannot be listed by name (the word selects a list instead).

## The server

dock starts it for you the first time you run `radio` (after you approved `host:server` at install; log in
`~/.dock/logs/dev.dock.radio-server.log`). To run it yourself on the host (see [server/README.md](server/README.md)):

```sh
make radio-server
```

The plugin reaches it at `http://host.docker.internal:7864`; set `DOCK_RADIO_URL` for another address. Playing needs
`ffplay` on the host: `brew install ffmpeg`. Favorites live in `~/.config/dock/radio.json`.

A server you start by hand on another port (`DOCK_RADIO_PORT`) is not seen by dock: when `host:server` is granted, dock starts its own on the manifest port (7864).

`DOCK_RADIO_DIRECTORY` sets one directory base URL (http or https, a host, no user:password, query or fragment; no fallback). Mirror names from the list
are used only if they end in `.api.radio-browser.info`. Without it the plugin asks
`all.api.radio-browser.info` for the mirrors and tries them in order, falling back to `de1.api.radio-browser.info`.

## Limits

- At most 20 results per search; 10 s per directory request; a directory reply over 2 MB is refused.
- Only the last search is remembered, and only while the server runs.
- Playlist files (`.pls`, `.m3u`) are not resolved; see the server's known gaps.

## Station data is untrusted

Names, tags, countries, URLs and stream titles come from a public directory or a radio stream. The plugin strips control
and escape characters from everything it prints, keeps only http(s) stream URLs, and the server checks each URL again
before `ffplay` opens it. Treat a station as unvetted content all the same.

## Tests

`make radio-test`, or `cd plugins/radio && uv run pytest tests`. They use stand-in HTTP servers for the player and the
directory: no `ffplay`, container or internet needed.
