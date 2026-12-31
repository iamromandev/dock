# dock record plugin

Records this Mac's microphone to an `.m4a` file. Needs macOS and ffmpeg (`brew install ffmpeg`).
The plugin runs in a container, which cannot reach a microphone, so a [helper](server/README.md) on the host does the
recording. The container asks the questions, shows the clock and saves the file. Permissions: `network` (to reach the
helper) and `fs:write:cwd` (to save the file).

## Usage

```sh
dock record                         # press Enter to start, and Enter again to stop
dock record --minutes 30            # press Enter to start; a clock runs, and it stops by itself (1 to 240)
dock record --mic macbook -o idea.m4a
dock record mics                    # list the microphones; records nothing
dock record recover                 # save interrupted recordings to the current folder
dock record discard                 # delete them, after a yes
dock record kept                    # list them; saves and deletes nothing
dock record --device <id>           # the microphone with exactly this id, as the app does
dock flow run notes                 # record, transcribe and summarize
```

**Tell the people around you that you are recording.** In many places you need their consent.

- The microphone stays off until you press Enter (or type `y`). Any other answer records nothing. When nobody can answer
  (a schedule, the queue, a pipe), nothing is recorded and the exit code is 1.
- Without `--minutes` there is no clock, because dock shows nothing new while a question is open. You see when it
  started and when it stops by itself: after 4 hours. The file is saved once you press Enter.
- With `--minutes`, Ctrl-C ends it early; then use `dock record recover`.
- Ctrl-Z only suspends dock: the recording goes on. Closing the terminal ends it, and its audio is kept.
- The file is called `recording-<date>-<time>.m4a` unless you use `-o`. It is mono, about 30 MB per hour, and never
  replaces another file.
- `--mic` takes a part of the name. Without it, the Mac's default input is used. Microphones with the same name are
  numbered, and then you may have to choose one with `--mic`. The question names the microphone.
- `--device` takes a microphone's id, not a part of its name, and does not go with `--mic`. When that microphone is not
  connected, nothing is recorded.
- It hears only the microphone. In a call with headphones, the others are not recorded.
- dock does not run this plugin with your home folder itself as the current folder: use a folder in it, or `--out`.

Exit codes: 0 saved, or nothing to do; 1 a failure, silence or no answer; 2 wrong usage; 130 cancelled.

## In the app

The cross app shows a screen in place of a form, with two tabs:

- **Microphones**: the Mac's microphones, the default one marked, each with "Record". It asks "Record with <name>?", and
  the microphone stays off until you press "Start". "Cancel" records nothing.
- **Interrupted**: the kept recordings with start time and length, with "Save all" and "Delete all". Delete all asks
  first.

While it records, a bar shows the time, when it stops by itself and "Stop", which saves the file; the file is then listed
on the screen. "Cancel" asks first, then ends the recording, which is kept for 7 days under Interrupted. So is one that
is ended by closing the app or losing the connection.

## Permission for the microphone

macOS gives the microphone to the app that started the helper, such as Terminal, and asks you the first time. When it says
no, a recording is silent, or does not start at all. `dock record` notices that within 5 seconds, says so and saves nothing. Then:

1. Allow that app in System Settings > Privacy & Security > Microphone.
2. Run `dock server stop dev.dock.record`: the helper gets the permission only when it starts again.

The helper keeps running after a command, with the permission of the app that started it, also when you run dock from
another app later.

## Interrupted recordings

After Ctrl-C, a crash, a Mac that slept or a failed save, the audio so far is kept in
`~/.dock/data/dev.dock.record/audio`, readable only by you. At most the last few seconds are missing. `dock record`
mentions what is kept, `recover` saves it and `discard` deletes it. Anything older than 7 days is deleted the next time you
run a `record` command, `recover` included.

Removing the plugin does not delete kept audio: run `dock record discard` first.

## Safety

- The microphone goes off when you stop, at the time limit, when the command has been gone for 10 seconds, and when the helper
  ends. The orange dot in the menu bar shows when it is on.
- The helper listens on `127.0.0.1` only and needs a token, which it makes anew at each start and writes to a file that
  only you can read. dock gives that folder to this plugin's container and to no other. The token does not keep out a
  program that already runs as you.
- The helper is never shared with other machines (`local_only`), and jobs from paired machines that use this plugin are
  refused.
- Its log, `~/.dock/logs/dev.dock.record-server.log`, names no file and no microphone.

## The `notes` flow

`dock flow run notes` records until you press Enter, transcribes the recording with the `transcribe` plugin and summarizes
the text with `summarize`. All three files stay in the current folder. When a later step fails, `dock flow resume <id>`
goes on without recording again. Ctrl-C while it records stops the flow: save the audio with `dock record recover`, then
run `transcribe` and `summarize` on it yourself.

## Tests

`make record-test`, or `cd plugins/record && uv run pytest tests`. No test uses a microphone: a stand-in helper, or the
real one with a fake ffmpeg. The helper has its own tests in `server/`.
