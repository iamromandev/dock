# dock mac plugin

Finds developer caches, app caches, logs and large or old files on a Mac, and removes the ones you choose, to the Trash by
default. Needs macOS 15 or later.
The plugin runs in a container, which cannot see your home folder, so a [helper](server/README.md) on the host does all
file work. The container only shows the list and asks the questions. Standard library only; permission `network` only (to
reach the helper).

## Usage

```sh
dock mac scan                       # list what can be removed; changes and asks nothing
dock mac scan dev xcode             # only these categories
dock mac clean                      # list, choose, confirm; the items go to the Trash
dock mac clean brew --permanent     # deletes for good: asks for a yes and then for the typed word delete
dock mac large ~/Movies ~/Downloads --min-mb 500    # large and old files in these folders
dock mac large ~/Movies --list      # only list them; asks nothing
dock schedule add --weekly mon 09:00 mac scan
```

`clean` lets you choose from a list. In the terminal the list is numbered, and you type numbers and ranges (`1,3-5`),
`all`, `none`, or Enter for the ones marked `selected`; `all` leaves out what is in use. After three wrong answers the
command ends and removes nothing. Once you have chosen, it asks for a yes. Anything but `y` or `yes` removes nothing. No option skips a
question, and when there is nobody to answer (a schedule, an empty input) the command removes nothing and exits 1.

The list has at most 1,000 items, the largest ones. When more were found, a line above it says how many are left out: name
a category to see fewer. Skipped folders are named above the list too.

`clean` and `large` need a dock that knows the `pick` question. An older one gets the message to update dock, nothing is
removed, and the exit code is 1. `scan` and `large --list` work there as well.

`--permanent` also shows the paths of the chosen items before it asks for the word.

A name can hold characters that you would not see. The list shows them as `␣` (a space that is not a single one between
two words) or as an escape such as `\u3164`, so that no name can look like another or like a line of the list.

Items moved to the Trash still use the disk until you empty the Trash. You can drag them back until then.

The list works for 10 minutes, or until the helper restarts. If you answer later, nothing more is removed and you have to run the command again.
Ctrl-C stops before the next item; a removal that has already begun is still finished, and the message names that item.

Exit codes: 0 done, nothing found or nothing chosen; 1 a failure or no answer; 130 cancelled.

## Categories

| Category | What | Folder | Selected |
|---|---|---|---|
| `dev` | uv | `~/.cache/uv` | yes |
| `dev` | Cargo | `~/.cargo/registry` | yes |
| `dev` | Go modules | `~/go/pkg/mod` | yes |
| `dev` | Gradle | `~/.gradle/caches` | yes |
| `dev` | Kotlin/Native | `~/.konan` | yes |
| `dev` | npm | `~/.npm/_cacache` | yes |
| `dev` | Maven | `~/.m2/repository` | no: it may hold packages you built here, which cannot be downloaded again |
| `brew` | Homebrew downloads | `~/Library/Caches/Homebrew` | yes |
| `xcode` | build products | `~/Library/Developer/Xcode/DerivedData` | yes |
| `xcode` | Simulator caches | `~/Library/Developer/CoreSimulator/Caches` | yes |
| `apps` | app caches | each entry of `~/Library/Caches`, without Apple's and Homebrew's | no |
| `logs` | logs | each entry of `~/Library/Logs`, without Apple's | no |

Developer tools download or build their caches again when they need them, which takes time and a network connection. An app
may keep more in its cache than it can get back, so look at the name before you choose one. Settings and
credentials next to these folders are never touched.

- **Moved folders are not found.** Only the folders above are looked at. A cache you moved with a setting such as
  `CARGO_HOME`, `GOPATH` or `UV_CACHE_DIR` is not listed, and one reached through a symbolic link is skipped.
- **Sizes** are the space used on disk, with a hard-linked file counted once. The space you get back can be less: copies
  made by APFS share their blocks, and the scan cannot see that.
- **`--permanent` can stop halfway.** When something in a folder cannot be deleted, what was deleted before it stays gone.
  The same happens when another program moves a folder out of the item meanwhile: the delete stops there and says so.
  The result then says that a part may be gone.
- For the Hugging Face cache and dock's own files, use `dock clean`.

## Large and old files

`dock mac large <folder> ...` lists files of at least `--min-mb` MB (default 100), and files of any size that were neither
changed nor opened for `--days` days (default 365). Both take 1 to 1,000,000. It shows the 200 that use the most space and
says how many more matched. Nothing is preselected, Enter means none, and the chosen files always go to the Trash:
`--permanent` is refused. Without `--list` the command needs somebody to answer, so use `--list` in a schedule.

- The folder has to be inside your home folder. The home folder itself, `~/Library`, `~/.Trash`, hidden folders and dock's
  own folders are refused. Hidden folders, packages (such as apps and photo libraries), links and other disks inside the
  folder are not searched, and neither are files that are only in the cloud.
- Packages are known by their ending, by the Finder's own mark, or by a file that apps have in them. A package type that
  is not on the list and has neither can't be recognised: it is searched like any folder, so a file from inside
  something the Finder shows as one file can be in the list. Look at the path before you choose.
- A relative folder starts from the folder you run dock in, or from the out folder when you set one (`--out` or
  `[paths] out`). A `~` works only when your terminal's shell replaces it, so not in quotes. dock's own shell
  (`dock shell`) never does: type the full path there, such as `/Users/you/Movies`.
- "Opened" is what macOS recorded. A backup or search program that reads a file makes it look used.
- A file with hard links has several names. Moving one to the Trash frees no space while its other names exist.
  The list and the result say so, and the total does not count such a file, even when you chose all its names.
- macOS may keep dock out of Downloads, Documents or Desktop. The folder is then listed as skipped. Allow the app you
  started dock from in System Settings > Privacy & Security > Files and Folders, run `dock server stop dev.dock.mac`, and
  try again.

## In use

An item is `in use`, and cannot be chosen, while a program runs from it or has a file in it open, or while its app is
running. This is checked in the scan and again just before the removal. When it cannot be checked, the item counts as in
use.

**Not everything can be recognised:**

- The app of a cache or log is guessed from the entry's name (a bundle id such as `com.example.app`, a part of one, or
  the app's name). A cache whose name does not resemble its app is protected only by the check for open files, so
  it can be offered while the app runs. Quit an app before you remove its cache.
- Only your own programs are seen, not those of another user or of the system.
- A program that opens a file now and then is not seen in between, and one that starts right after the check is missed.

Every running `uv run` or `uvx` program keeps a file in the uv cache open, and that includes dock's other plugin servers.
The uv cache stays `in use` until they end: `dock server list` shows the servers, `dock server stop <id>` stops one. The
helper of this plugin does not run under `uv run`, so it does not cause this.

## Safety

- The helper listens on `127.0.0.1` only and needs a token, which it makes anew at each start and writes to a file that
  only you can read, in the plugin's data folder. dock mounts that folder in this plugin's container and in no other.
- The token keeps out other plugins, web pages and other users of the Mac. It does not keep out a program that already
  runs as you: that could read the token, but it could also delete the files itself.
- The helper removes only what is in the table above, or a file it found in a folder you named for `large`. It takes an id
  from a scan, never a path. Just before the removal it checks again that the item is the same file or folder, is yours
  and is reached through no link. A swap in the instant between that check and the removal is very unlikely, but possible.
- The helper is never shared with other machines (`local_only`), and jobs from paired machines that use this plugin are
  refused.

## The helper

dock starts it the first time you run `mac`, after you approved `host:server` with a typed yes at install. It keeps running
afterwards; `dock server stop dev.dock.mac` ends it. Do that too when a removal hangs, for example on a disk that does not
answer: a removal has no time limit, and no other one can start meanwhile. Then look what is left of the item. Its log, `~/.dock/logs/dev.dock.mac-server.log`, holds no file names.

## Tests

`make mac-test`, or `cd plugins/mac && uv run pytest tests`. The end-to-end tests run the real helper with a temporary
home folder and stand-ins for `trash`, `lsof` and `ps`; they never see your home or your Trash. The helper has its own
tests in `server/`.
