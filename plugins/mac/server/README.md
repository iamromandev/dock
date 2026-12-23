# mac helper

The host side of the [mac plugin](../README.md): a small HTTP API on `127.0.0.1:7870` (`DOCK_SERVER_PORT`) that scans the
known cache and log folders, or searches folders for large and old files, and removes the items the user chose. macOS 15 or later, Python 3.15.2, standard library only.

dock starts it with `server/start.sh`, which runs a bare Python instead of `uv run`: a `uv run` keeps the uv cache in use
for as long as it runs. The first start may download Python.

To start it by hand from a checkout, name the data folder of the installed plugin, where it puts the token:

```sh
make mac-server      # plugins/mac/server/start.sh --data-dir ~/.dock/data/dev.dock.mac (or under $DOCK_HOME)
```

## API

`GET /health` answers `{"ok": true}`. Every other request is a POST with a JSON body of at most 64 KB, holding exactly the
keys below, and the token in `X-Dock-Token`. A foreign `Host` or any `Origin` gets 403, a wrong token 401.

| Request | Answer |
|---|---|
| `/scan` `{"categories": ["dev", "brew", "xcode", "apps", "logs"]}` (at least one) | `{"scan": id}`; 409 while a scan runs |
| `/scan` `{"large": {"folders": [full path, ..], "min_mb": n, "days": n}}` (1 to 1,000,000) | the same; 400 with the reason when one of the folders is refused |
| `/scan/poll` `{"scan": id}` | `{"done": false, "files", "bytes"}` or `{"done": true, "items", "skipped", "more"}` |
| `/remove` `{"item": id, "mode": "trash" or "delete"}` | `{"result": "moved", "deleted", "skipped" or "failed", "reason", "bytes"}`; 409 while another item is being removed (the id still works); 400 for `delete` on a large file |

`more` counts the large files that matched besides the 200 in `items`. An item is `{"id", "category", "name", "path",
"size", "state", "reason"}`; the state is `selected`, `not selected` or `in use`, and the reason can be set for the last two.
A removal is `skipped` when the client hung up before it began.

Other errors are `{"error": reason}` with 400, 404, 410 (an id that was used, is older than 10 minutes or is unknown),
413 or 500. A scan nobody polls for 4 s stops. `/remove` answers when the removal has ended, which can take minutes.

| Module | What it does |
|---|---|
| `serve.py` | HTTP, and the checks of `Host`, `Origin` and the token |
| `secret.py` | the token file |
| `places.py` | the table of folders that may be removed |
| `apps.py` | which entries of the app caches and logs may be offered |
| `large.py` | large and old files: which folders may be searched, and the search |
| `scans.py` | scans and item ids |
| `sizes.py` | the disk space a folder uses |
| `inuse.py` | open files (`lsof`), running apps (`ps`) and mounted disks (`mount`) |
| `guard.py` | the check just before a removal |
| `remove.py` | `/usr/bin/trash`, or deleting |

## Tests

`cd plugins/mac/server && uv run pytest tests`, and `uv run ruff check && uv run ty check`. They use a temporary home folder
and fake system programs.
