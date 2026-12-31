# cross

A desktop client for the dock server (`apps/server`), written in Kotlin Multiplatform. It connects to the server over
its WebSocket protocol (version 2, see `apps/server/docs/SERVER_PROTOCOL.md`), lists the installed plugins, runs their
commands, shows their output, bars, tables and panels live, and answers their prompts and forms. A plugin may have a
screen of its own with lists and buttons. The app also installs,
updates and removes plugins when the server allows it.

## Toolchain

`proto install` in the repository root installs JDK 25 (and moon and uv) at the versions in `.prototools`. Gradle comes
from the wrapper in this folder.

## Run

Start the server with a token, then the client:

```
DOCK_SERVER_TOKEN=<a secret> moon run server:run
moon run cross:run
```

The client asks for the host, port and token on its connect screen.

## Finding a plugin

The list on the left has one row for each command of the installed plugins, sorted by name, with the command's summary,
the plugin's id and its version. A server that does not send versions gives rows without one. The search box keeps the
rows in which every typed word occurs, ignoring case, in the name, the command's name, the summary, a keyword or the
plugin's id. "Clear" shows all rows again.

"Refresh" asks the server for the list again, so that a plugin installed in a terminal shows up without connecting again.
The row of a list screen's command is named by the screen's title. The form of the chosen command keeps what you typed
and chose, and a run goes on, as long as the command's inputs and its form section stay the same. When they changed, the
form starts anew and says so; when the command is gone, the form closes and names it.

Below them, under "Not installed", are the plugins of the catalog that dock does not have yet (see "The catalog" in
`apps/server/docs/SERVER_PROTOCOL.md`), sorted and searched the same way. Opening one shows its description and version,
what it asks for and what other plugins it needs, and starts nothing. An installed plugin with a newer version in the
catalog shows it in its row ("0.2.3, update to 0.2.4") and above its form or screen, with what the new version adds. One that no
longer loads is listed only when there is an update for it.

## Installing, updating and removing

The app changes the installed plugins only when the server was started with `--allow-install`:

```
DOCK_SERVER_TOKEN=<a secret> moon run server:run -- --allow-install
```

Without the option the app shows `dock plugin install <id>` with a "Copy" button, which installs or updates in a terminal.
Press "Refresh" after running it. A plugin that is in several catalog folders has to be installed by its folder, so there
is no button and no install command for it. The group "Manage" above a form or screen then shows `dock plugin remove <id>`.

- **Install** first shows everything the plugin asks for, and which plugins it needs that are not installed; those are not
  installed with it. **Update** shows only what the new version adds, and updates at once when it adds nothing. Queued and
  scheduled flows that use an updated plugin have to be added again.
- A plugin's own program runs on your Mac, outside the container. A second question shows its command and port:
  "Allow and install" allows it, and "Install without it" installs the plugin and never starts the program. "Allow…" above
  the form or screen allows it later.
- What is sent is what the question showed. When the plugin changes in the catalog while a question is open, the question
  closes; when the server finds that it has changed, the app asks again. Escape cancels, and the arrow keys and Page Up and
  Page Down scroll a long question.
- The rest of the app works during a change, but only one change is made at a time, and the plugin that is changed cannot
  run. An update or a removal is refused while a run uses the plugin; an open list of the mac screen is such a run.
- After an install the plugin's form or screen opens, unless you went on to something else. Its image is built on the first run,
  which can take minutes. When the connection drops during a change, the list after connecting again shows the result.
- **Remove**, in the group "Manage" above a form or screen, always asks first. It stops the plugin's own program and drops the plugin,
  its image and its approval. The files it made and its downloaded models stay, and queued and scheduled flows that use it
  will fail. The question also says whether the catalog has the plugin, so that it can be installed again. After it the form
  closes, and what was typed or chosen in it is gone. When its folder cannot be moved aside, the app says why and the
  plugin stays installed. Files that cannot be deleted after that do not undo the removal: only the server's log names the
  folder that is left. The image of a plugin that no longer loads is not dropped. One that does not load and has no update is
  not in the list, so it is removed in a terminal.

**What the option gives away:** anyone who has the server's token can then install every plugin of the catalog with all it
asks for, have its own program started on your Mac as you, and remove every plugin. The server cannot tell whether a person
saw the questions. It takes no folder or path from a client, so only what is in the catalog's folders can be installed. So
the option is off by default. The full rules are in `apps/server/docs/SERVER_PROTOCOL.md` under "Installing plugins" and
"Removing plugins".

## Forms

A command's form has one field per declared input, or one box for a JSON object when the command declares none. A plugin
can shape it with `[commands.ui]` in its `plugin.toml` (see `docs/PLUGINS.md`): a title and a button text, labels and help,
groups that are closed at first, a box of several lines, a slider or a list of choices. A group with a wrong value opens
when the button is pressed. In a box of several lines, also one with an entry per line, Tab and Shift+Tab move on. The
arrow keys move a slider by one step, Page Down and Page Up by about a tenth of its range and at least one step, and its
maximum can be chosen also when it lies between two steps. The message and the button stay in sight below the fields.
Leaving an optional choice unset is called "Default", or "Default (not set)" where the plugin has a choice "Default" of
its own.

## Questions

A yes or no question has the buttons Yes and No; Escape and closing the dialog end the input. A question that one button
answers has that button and Cancel, which cancels the run; so do Escape and closing the dialog. In both, a click outside
does nothing, No or Cancel has the keyboard at first, and the other button takes no click for half a second.

## List screens

A plugin can declare a screen in `[app]` of its `plugin.toml` (see "A list screen for the cross app" in
`docs/PLUGINS.md`). Choosing such a plugin opens that screen in place of its form. `radio`, `find` and `record` have one,
so the app has no form for them. It has a search with filters, tabs with rows and buttons, and a status bar at the
bottom.

- A filter is a text box that takes any text. Suggestions, where the plugin has them, are asked for when the box first
  gets the keyboard, and narrow as you type. Escape hides them.
- While a run is active the buttons that start one are off, and Cancel ends the screen's own run. You can still type,
  scroll, change tabs and open files. A run that only loads suggestions turns nothing off: an action cancels it.
- A click on a row or a button acts on what that row shows. A file opens with the system's default app; for a type that
  the app does not open, the row offers Show in Finder. A file that the server has not confirmed has no such action.
- Result files are listed as under a form. Of the run's messages only warnings and errors are shown. A failure has "Try
  again", which starts the same run with the same values, and "Allow…" (or the install command) when the plugin's own
  program is not allowed yet.
- What you typed, the tab, the rows and the scroll position stay while you look at another plugin. They are gone when the
  connection ends or the plugin's screen changes.

**The recording bar.** A question with a clock takes the place of the status bar: the plugin's message, the time, the
button that answers it (Stop for `record`) and Cancel, which asks first.

**The banner.** While a run of a list screen is active and another plugin is shown, a banner names the plugin and leads
back to it. It has Cancel, except for a run with a clock. A question of that run without a clock is asked wherever you
are.

## Choosing files

A plugin can give an input a file field (see `docs/PLUGINS.md`). When the server was started with `--pick-files`, the
field is a button, "Choose file…" or "Choose files…", that opens the system's file dialog:

```
DOCK_SERVER_TOKEN=<a secret> moon run server:run -- --pick-files
```

Each chosen file is listed with its name, its folder and a "Remove" button. A new choice replaces the file of a field that
takes one, and adds to the list of a field that takes several. Where the plugin names extensions, the dialog on macOS
offers only those files, and another file is refused when the run is started. The choice stays after a run.
One run takes at most 100 picked files, counted over all its file fields; with more, the run is not started.

Without the option the field is a text box, as before: it takes the names of files in the server's in folder (`--in`).

**What the option gives away:** anyone who has the server's token can then read any file that you can read, except those
in dock's own folder, by running a plugin with a file field. The server cannot tell a path chosen in the dialog from one
that another program sends. A plugin sees only the chosen files, read-only; one that may also write to the out folder can
change a chosen file that lies there. So the option is off by default. The full rules are in
`apps/server/docs/SERVER_PROTOCOL.md` under "Picked files".

## Result files

When a run ends with files, the app lists each one below the run's output with its name and size. PNG, JPEG, WebP, GIF
(first frame) and BMP files are shown as pictures; `.txt`, `.md`, `.srt`, `.vtt`, `.json` and `.csv` files as text, of
which only the first 256 KiB is shown. In a text, a stretch of more than 1000 characters without a place to break the
line, such as base64 data, is shortened, and the app says so. Pictures over 50 MB or 64 megapixels are not shown, and
larger ones are kept at 2048 pixels on their longest side.

**Show in Finder** ("Show in folder" on other systems) is offered for every file. **Open**, which uses the system's
default app, is offered for the types above, PDF, audio (`wav mp3 m4a aac flac ogg opus`) and video
(`mp4 mov mkv webm`), and for no other type. The app reads the files from disk, so it must run on the same machine as the
server.

## The mac screen

When the server has the plugin `dev.dock.mac`, choosing it in the sidebar opens a screen of its own instead of the plain
form. It has two tabs:

- **Caches**: scan, tick the caches and logs to remove, and move them to the Trash.
- **Large files**: add folders with the system's folder chooser, set the smallest size in MB and the age in days, and
  press Find. Nothing is ticked at first, and what you tick always goes to the Trash. A run never clears the folders and
  the values, but they are not saved when the app closes.

The screen needs:

- the dock server running on the same Mac, from a dock whose server knows the `pick` question;
- the `mac` plugin 0.2.0 or later. With an older one the screen says that the plugin needs an update, and ends the run
  without an answer: run `dock plugin install plugins/mac` and restart the server.

Nothing is removed before the button on the confirmation is pressed. Enter and Escape stop there. A list works for 10
minutes after the scan; then the clean button goes off and only a new scan helps. An open list keeps the connection's one
run busy, so commands of other plugins have to wait until it is used or closed; the ticks stay while you look at another
plugin or the other tab. When the connection drops before the end, the list is gone and the screen does not claim a
result: search again to see what is there. A result that was complete stays until the next search.

A row of the list has one line, so a long path loses its middle. The full text is in a tooltip, and under the list for the
row that has the keyboard focus.

**Delete for good**, on the Caches tab, is off each time the app starts and is not saved. It applies to the next scan, and
changing it closes an open list. The buttons then say that items are deleted for good, and after the confirmation mac
lists them and asks for a word: the app sends what you type as it is, and never fills it in. Anything but the word mac asks
for removes nothing, and Stop ends the run without an answer. Items deleted this way are not in the Trash.

**The disk bar** on the Caches tab shows the used and free space of the disk with your home folder, as the system reports
it, which can differ from the Finder. It is read at the start and after each scan and clean. After a clean it also shows
what was free before, and after a move mac's own line about how much is in the Trash and when that space is freed. Without
a reading there is no bar.

## Tasks

Run from the repository root (`moon run cross:<task>`).

| Task | What it does |
|---|---|
| `check` | Lints (kotlinter) and compiles; no tests |
| `test` | The unit tests of `shared` and `desktopApp`; no server or container runtime needed |
| `test-live` | Runs the client against a real `apps/server` with the server's fixture plugins. Needs uv and a running Docker or Podman (the first run builds the fixture images). Not part of `check` or `test` |
| `run` | Starts the desktop app |

## Layout

- `shared/`: the client core (`dev.dock.cross`): protocol frames, state reduction, `DockClient`, the JVM WebSocket
  transport; `src/jvmLiveTest` holds the live-server tests
- `desktopApp/`: the Compose Desktop UI

## Token storage

The desktop app can remember the token in the operating system's keychain (macOS Keychain, Windows Credential Manager,
or the Secret Service on Linux), under the service name `dock-cross`. The token is never written to a file, and the
client keeps it only long enough to send the `hello` frame.
