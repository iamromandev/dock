# dock

A tiny CLI host where every feature is an out-of-process, any-language plugin that runs in a container.

## Repository structure

```
.
├─ .moon/            moon workspace: every apps/* and plugins/* folder with a moon.yml is a project
├─ .prototools       tool versions (moon, uv); `proto install` installs them
├─ makefile          delegates to moon (no logic of its own)
├─ apps/
│  ├─ cli/           the Python host (moon project `cli`)
│     ├─ src/        the host package (python -m src, or the `dock` command)
│     ├─ tests/      the host tests (pytest), plus the host-driven dm tests (they start containers)
│     └─ moon.yml    install, check, check-ci, test, run, clean
│  ├─ server/        a localhost WebSocket host for plugins (moon project `server`; see apps/server/docs/SERVER_PROTOCOL.md)
│  └─ cross/         a Kotlin Multiplatform desktop client for the server (moon project `cross`; see apps/cross/README.md)
├─ packages/
│  ├─ hostkit/       `hostkit`, the host core the CLI and the server share (import `hostkit.<module>`; moon project `hostkit`)
│  └─ plugkit/    `plugkit`, the stdlib-only kit plugins vendor: stdio loop, cancel, files, network (moon project `plugkit`; see [docs/PLUGINS.md](docs/PLUGINS.md))
├─ plugins/          container plugins, usable by any host
│  ├─ dm/            the downloader (moon project `dm`)
│  │  ├─ tests/      dm's in-process tests (pytest, no container runtime) and the torrent fixtures
│  │  └─ moon.yml    install, check, check-ci, test, clean
│  ├─ brain/       plans a flow from a request with a local model (moon project `brain`)
│  ├─ story/       writes a text story into a Markdown file with a local Ollama model (moon project `story`)
│  ├─ narrate/     reads a text or Markdown file aloud into a WAV with a local Kokoro server (moon project `narrate`)
│  │  └─ server/   the host-side Kokoro (mlx-audio) server the plugin calls; Apple Silicon only
│  ├─ music/       makes instrumental music from a text prompt into a WAV with a local MusicGen server (moon project `music`)
│  │  └─ server/   the host-side MusicGen-small (transformers, MPS) server the plugin calls; Apple Silicon only
│  ├─ ocr/         reads the text of an image or PDF into a Markdown or text file with a local Unlimited-OCR server (moon project `ocr`)
│  │  └─ server/   the host-side Unlimited-OCR server the plugin calls
│  ├─ radio/       searches internet radio stations and plays them on this Mac through a local player server (moon project `radio`)
│  │  └─ server/   the host-side ffplay player server the plugin calls
│  ├─ extract/     unpacks an archive safely into a new folder (moon project `extract`)
│  ├─ convert/     converts audio and video files with ffmpeg (moon project `convert`)
│  ├─ web/         fetches one web page and saves its main content as Markdown (moon project `web`)
│  ├─ pdf/         inspects, merges, splits, rotates, compresses, encrypts and decrypts PDF files, and makes PDFs from images (moon project `pdf`)
│  ├─ transcribe/  turns speech in an audio or video file into text and subtitles with a local Whisper server (moon project `transcribe`)
│  │  └─ server/   the host-side Whisper (mlx-whisper) server the plugin calls; Apple Silicon only
│  ├─ summarize/   summarizes a text, Markdown or subtitle file with a local Ollama model (moon project `summarize`)
│  ├─ find/        shows the passages of the documents in a folder that match a query, and where each one is; no model (moon project `find`)
│  ├─ picture/     converts, resizes, compresses, crops and rotates images, HEIC included, and leaves out their location and other hidden data (moon project `picture`)
│  ├─ describe/    describes images with a local vision model, into a Markdown file `find` can search (moon project `describe`)
│  ├─ similar/     groups photos that show nearly the same picture, on one HTML page with a suggested one to keep (moon project `similar`)
│  ├─ scene/       turns a story into a checked JSON scene file (style, characters, narrated scenes with image prompts) with a local Ollama model (moon project `scene`)
│  ├─ video/       turns a scene file into a narrated slideshow MP4 with the local image and narrate servers and ffmpeg (moon project `video`)
│  ├─ translate/   translates a text, Markdown or subtitle file into another language with a local Ollama model (moon project `translate`)
│  ├─ podcast/     turns a text, Markdown or subtitle file into a two-host spoken conversation with a local Ollama model and the local narrate server, optionally over background music (moon project `podcast`)
│  ├─ news/        searches recent news on its own local SearXNG server and has a local Ollama model write a Markdown digest; phase 1 holds the server and the option checks (moon project `news`)
│  ├─ subtitle/    adds an SRT or WebVTT file to a video with ffmpeg, as a soft track or burned into the picture (moon project `subtitle`)
│  ├─ dub/         re-voices a video in another language: Whisper transcript, local-model translation, narrate server voice mixed over the original audio (moon project `dub`)
│  ├─ thumbnail/   makes a YouTube, square or vertical thumbnail PNG: a picture from the local image server with a title drawn on it in the bundled DejaVu Sans Bold (moon project `thumbnail`)
│  ├─ clip/        cuts the best moments of a video into short vertical clips: Whisper transcript, moments picked by the local model, ffmpeg crop and captions, a notes file (moon project `clip`; phase 1 picks and writes the notes only)
│  ├─ record/      records this Mac's microphone to an .m4a file until you press Enter, through a helper on the host (moon project `record`)
│  ├─ mac/         finds developer caches, app caches, logs and large or old files on this Mac and moves the ones you choose to the Trash, through a helper on the host (moon project `mac`)
│  │  └─ server/   the host-side helper the plugin calls; macOS 15 or later
│  └─ llm/         the only plugin that talks to Ollama: one chat call that story, brain, summarize and translate reach through the host's `llm.chat` (moon project `llm`)
└─ protocol/         PROTOCOL.md, the plugin protocol every host and plugin follows
```

## Prerequisites

- [proto](https://moonrepo.dev/proto), then `proto install` in the repository: it installs moon and uv at the
  versions in `.prototools`. uv installs Python 3.15.2 for the CLI
- Docker or Podman, running (every plugin runs in a container; the tests need one too)

## Make targets

Run from the repository root. Each one runs a moon task (`moon run <project>:<task>` does the same).

| Target               | What it does                                                       |
|----------------------|--------------------------------------------------------------------|
| `make cli-sync`      | Install dependencies (`uv sync`)                                   |
| `make cli-install`   | Put `dock` on your PATH (editable uv tool install of this checkout; `git pull` upgrades it) |
| `make cli-uninstall` | Remove that `dock` command                                         |
| `make cli-check`     | Lint and typecheck the CLI (ruff with `--fix`, ty) |
| `make cli-check-ci`  | The same without fixing anything                                   |
| `make cli-test`      | Run the tests (needs Docker or podman)                             |
| `make cli-run`       | Run dock, e.g. `make cli-run ARGS="plugin list"`                   |
| `make cli-clean`     | Remove the CLI's Python caches                         |
| `make dm-install`    | Install dm's dev tools (`uv sync`)                                 |
| `make dm-check`      | Lint and typecheck dm (ruff with `--fix`, ty)                      |
| `make dm-check-ci`   | The same without fixing anything                                   |
| `make dm-test`       | Run dm's in-process tests (no Docker or podman needed)             |
| `make dm-clean`      | Remove dm's Python caches                                          |
| `make brain-install`, `brain-check`, `brain-check-ci`, `brain-test`, `brain-clean` | The same for the brain (its tests need no Docker or model) |
| `make story-install`, `story-check`, `story-check-ci`, `story-test`, `story-clean` | The same for the story plugin (its tests need no Docker or model) |
| `make music-install`, `music-check`, `music-check-ci`, `music-test`, `music-clean` | The same for the music plugin (its tests need no Docker, model or torch run) |
| `make narrate-install`, `narrate-check`, `narrate-check-ci`, `narrate-test`, `narrate-clean` | The same for the narrate plugin (its tests need no Docker or model) |
| `make ocr-install`, `ocr-check`, `ocr-check-ci`, `ocr-test`, `ocr-clean`, `ocr-server` | The same for the ocr plugin (its tests need no Docker or model; `ocr-server` starts the host OCR server) |
| `make radio-install`, `radio-check`, `radio-check-ci`, `radio-test`, `radio-clean`, `radio-server` | The same for the radio plugin (its tests need no ffplay, Docker or internet; `radio-server` starts the host player server) |
| `make extract-install`, `extract-check`, `extract-check-ci`, `extract-test`, `extract-clean` | The same for the extract plugin (its tests need no Docker) |
| `make convert-install`, `convert-check`, `convert-check-ci`, `convert-test`, `convert-clean` | The same for the convert plugin (its tests need ffmpeg on PATH, no Docker) |
| `make web-install`, `web-check`, `web-check-ci`, `web-test`, `web-clean` | The same for the web plugin (its tests use a local HTTP server, no Docker or internet) |
| `make pdf-install`, `pdf-check`, `pdf-check-ci`, `pdf-test`, `pdf-clean` | The same for the pdf plugin (its tests generate their PDFs with pikepdf, no Docker needed) |
| `make transcribe-install`, `transcribe-check`, `transcribe-check-ci`, `transcribe-test`, `transcribe-clean` | The same for the transcribe plugin (its tests need no Docker, model or ffmpeg) |
| `make summarize-install`, `summarize-check`, `summarize-check-ci`, `summarize-test`, `summarize-clean` | The same for the summarize plugin (its tests need no Docker or model) |
| `make find-install`, `find-check`, `find-check-ci`, `find-test`, `find-clean` | The same for the find plugin (its tests need no Docker or model) |
| `make picture-install`, `picture-check`, `picture-check-ci`, `picture-test`, `picture-clean` | The same for the picture plugin (its tests make their own images, no Docker needed) |
| `make describe-install`, `describe-check`, `describe-check-ci`, `describe-test`, `describe-clean` | The same for the describe plugin (its tests need no Docker or model) |
| `make similar-install`, `similar-check`, `similar-check-ci`, `similar-test`, `similar-clean` | The same for the similar plugin (its tests make their own images, no Docker needed) |
| `make scene-install`, `scene-check`, `scene-check-ci`, `scene-test`, `scene-clean` | The same for the scene plugin (its tests need no Docker or model) |
| `make video-install`, `video-check`, `video-check-ci`, `video-test`, `video-clean` | The same for the video plugin (its tests use fake servers; the real-ffmpeg test is skipped without ffmpeg) |
| `make translate-install`, `translate-check`, `translate-check-ci`, `translate-test`, `translate-clean` | The same for the translate plugin (its tests need no Docker or model) |
| `make podcast-install`, `podcast-check`, `podcast-check-ci`, `podcast-test`, `podcast-clean` | The same for the podcast plugin (its tests use fake servers and a fake ffmpeg; the real-ffmpeg test is skipped without ffmpeg) |
| `make news-install`, `news-check`, `news-check-ci`, `news-test`, `news-clean` | The same for the news plugin (its tests need no Docker, network or model; the SearXNG server has its own project in `plugins/news/server`) |
| `make subtitle-install`, `subtitle-check`, `subtitle-check-ci`, `subtitle-test`, `subtitle-clean` | The same for the subtitle plugin (its tests need ffmpeg on PATH, no Docker; the `--burn` tests are skipped without an ffmpeg built with libass) |
| `make dub-install`, `dub-check`, `dub-check-ci`, `dub-test`, `dub-clean` | The same for the dub plugin (its tests use fake Whisper and narrate servers) |
| `make thumbnail-install`, `thumbnail-check`, `thumbnail-check-ci`, `thumbnail-test`, `thumbnail-clean` | The same for the thumbnail plugin (its tests use a fake image server and need no Docker, GPU or model) |
| `make clip-install`, `clip-check`, `clip-check-ci`, `clip-test`, `clip-clean` | The same for the clip plugin (its tests use a fake Whisper server and a stand-in host, and need ffmpeg on PATH, no Docker); `make clip-test-docker` runs them in an image with libass, where the caption tests must run |
| `make llm-install`, `llm-check`, `llm-check-ci`, `llm-test`, `llm-clean` | The same for the llm plugin (its tests need no Docker or model) |
| `make mac-install`, `mac-check`, `mac-check-ci`, `mac-test`, `mac-clean`, `mac-server` | The same for the mac plugin (its tests use a temporary home folder and a fake Trash, no Docker; `mac-server` starts the host helper). `mac-clean` removes Python caches only: `dock mac clean` cleans the Mac |
| `make record-install`, `record-check`, `record-check-ci`, `record-test`, `record-clean`, `record-server` | The same for the record plugin (its tests use a stand-in recorder, no microphone or Docker; `record-server` starts the host helper) |
| `make plugkit-install`, `plugkit-check`, `plugkit-check-ci`, `plugkit-test`, `plugkit-clean` | The same for the plugin kit; how to build a plugin: [docs/PLUGINS.md](docs/PLUGINS.md) |
| `make transcribe-server` | Start the host-side Whisper server the transcribe plugin calls (Apple Silicon only) |
| `make install-hooks` | Install pre-commit and its git hook (runs `cli:check` on staged `apps/cli/**/*.py`, `dm:check` on staged `plugins/dm/**/*.py`); once per clone |
| `make install`, `check`, `check-ci`, `test`, `clean` | The same task in every project (`install` runs `cli:sync` for the CLI) |
| `make help`          | List the targets                                                   |

## Flows

A flow runs several plugins' commands in order. Write it as TOML:

```toml
[params.url]
type = "string"      # string, int or bool
required = true

[[steps]]
plugin = "dev.dock.dm"
command = "dm"
inputs = { url = "{params.url}", dir = "{work}" }
label = "download"

[[steps]]
plugin = "dev.dock.extract"
command = "extract"
inputs = { file = "{steps.1.files[0]}" }
```

- A step input may be a list of strings, for a command that declares a `list` input: `inputs = { files = ["a.pdf", "{params.x}"] }`. A flow parameter is still a `string`, `int` or `bool`.
- `dock flow check <file>` checks it and shows what it would do, starting nothing.
- `dock flow run [--yes] [--keep] <file> [name=value...]` shows the steps, asks `Run this flow? [y/N/s]` (`s` saves
  it as `<name>.flow.toml` in the current folder first), then runs them. `--yes` skips the question.
- References in input values: `{params.x}` a parameter, `{work}` the flow's private work folder (every step may write
  there), `{steps.N.field}` and `{steps.N.field[i]}` an output of an earlier step (1-based).
- At most 16 steps; the first failing step stops the flow. The work folder (under `$DOCK_HOME/flows`) is removed after
  a successful run unless you pass `--keep`; after a failure it is kept and its path is printed.
- A failed or interrupted `dock flow run` or `dock do` can be continued with `dock flow resume [--yes] [--keep]
  [--from N] [run]` (no name: the newest such run). Steps that finished are reused, not run again, when the output
  files they recorded are unchanged (same size and modified time); the first step with a missing or changed file, and
  every step after it, runs again, and dock says which file moved the starting point. `--from N` starts earlier than
  that. Resume shows each step as `reused` or `run`, the permissions, and asks before it goes on. It uses the run's
  own work, in and out folders (so `--in` and `--out` are refused), and the flow and params as they were.
  `<run>` is the full name shown by `dock flow runs`. Input files are not checked: after changing an input, resume
  with `--from 1`, or with `--from N` for the step that read it. Files a step writes but does not name in its outputs
  are not checked either. `--keep` on resume keeps the work folder after a successful resume; a run that was started
  with `--keep` stays kept. The failure message ends with `resume with: dock flow resume <run>`. Parameter values are
  kept in the run's private record (mode 0600, under the dock home) so resume can run them again; `dock flow runs`
  shows only `name=…` for each.
- `dock flow runs` lists the kept runs, newest first: name, status (`failed`, `interrupted`, `running`, `done`,
  `no record`, `unreadable`; `(no folder)` is added when the record is left but its work folder is gone), steps done,
  age and label. Flow runs started by `dock queue` or by a mesh job are recorded too and show up here.
  `dock flow rm <run>` deletes one run's folder and record; `dock flow rm --all` deletes every run that is not
  running, after asking (`--yes` skips the question). A run started by an older dock has no lock file, so dock cannot
  tell it is running: finish or stop it before `dock flow rm --all`. Nothing is deleted automatically.
- `dock queue retry` and `dock jobs retry` resume a failed or cancelled flow job from the step that broke (see Queue
  and Jobs below).

## Flow templates

A template is a normal flow file with a `[template]` table (`description`, optional `keywords`). dock ships built-ins
in `templates/`; add your own as `*.toml` in `~/.dock/templates` (yours wins on the same name). The reel template
makes a short portrait video from a topic:

```
dock flow run reel topic="baby story"
dock do "create a reel about baby story"
```

The notes template records your microphone until you press Enter, then leaves the recording, its transcript and a summary
in the current folder. It needs someone at the keyboard, so it can't be queued or scheduled:

```
dock flow run notes
```

`dock flow list` shows the templates and whether their plugins are installed. A template still goes through the same
check, steps display and approval as any flow.

## dock do

`dock do "<request>"` asks a local model to plan a flow from your request, shows it, and runs it after you approve
(`y`, `N`, or `s` to save it as `plan.flow.toml`), the same way as `dock flow run`. Flags: `--yes`, `--keep`. A request that starts with `-` goes after `--`: `dock do -- "-5 degrees"`. `dock do` uses only installed plugins and never installs one: run `dock plugin install` first.

- Install the brain once: `dock plugin install plugins/brain`.
- Install the llm plugin too, which does the model calls: `dock plugin install plugins/llm`. The brain itself has no network.
- It needs a local [Ollama](https://ollama.com) with a model pulled (default `qwen2.5:7b`).
- `DOCK_LLM_URL` sets the endpoint (default `http://host.docker.internal:11434`) and `DOCK_LLM_MODEL` the
  model. Both are read from your environment. `DOCK_BRAIN_URL` and `DOCK_BRAIN_MODEL` no longer exist.
- On Linux, or with podman, `host.docker.internal` may not resolve inside the container: set `DOCK_LLM_URL` to an
  address that does (for example the host's LAN address).
- The brain may answer with an installed-and-available template (such as `reel`) and its params instead of planning steps.
- The brain sees only the catalog of your installed plugins (ids, descriptions, commands, inputs), never your files.

## Queue

`dock queue` saves commands to run later, one after the other:

```
dock queue add dm url=https://example.com/a.zip
dock queue add --yes flow run reel topic="baby story"
dock queue run
```

- What can be queued: any installed plugin command, and `flow run [--keep] <file|template> [name=value...]`. Other
  built-ins (`flow check`, `flow list`, `do`, `queue`, `plugin`, ...) are refused. A command is checked when you add
  it, like a direct run; the folder you are in and `--in` / `--out` are saved with it.
- A flow is loaded, checked and shown when you add it and asks `Queue this flow? [y/N]` (`--yes` right after `add`
  skips it, and is refused for anything but a flow; without a terminal it needs `--yes`). The approved flow, with
  its params filled in, is saved at that moment as `$DOCK_HOME/queue/<id>.flow.toml`, and that copy is what runs:
  later edits to the file or the template (or a file of the same name next to it) do not affect a queued job. So
  are the `--in` / `--out` folders the approval showed, also when they come from `[paths]`. Just before it runs the
  copy is checked again: if it no longer loads or its plugins, versions or permissions changed, the job fails
  (`add it again`) and is not started.
- `dock queue run` runs in the foreground, in this terminal, one job at a time in id order. A failed job does not
  stop it; it exits 0 when the queue is empty (see `dock queue list` for each job's status and exit code).
  `--watch` waits for new jobs instead of exiting. Only one runner works a queue at a time.
- Ctrl-C (or SIGTERM / SIGHUP) stops the running job, marks it `cancelled`, leaves the rest queued and exits 130.
- Each job's output is shown and also written to `$DOCK_HOME/queue/<id>.log` (default `~/.dock/queue`). A job ends
  with a line, on the terminal and in its log: `== job 3 done in 12s`, or `== job 3 failed (exit 3): <last line>`.
- Each finished job also posts a desktop notification (`dock queue: job 3 done|failed`, its label as the body), and
  when the queue runs out one summary (`dock queue: 2 done, 1 failed`; under `--watch` after each busy period).
  `dock queue run --quiet` turns the notifications off; the end lines stay. Jobs that finished before a Ctrl-C keep their notifications; a Ctrl-C or a closed stdout skips the summary and the stopped job's notification.
- `dock queue add --retries N …` (N from 0 to 5, before the command; with a flow, `--yes` and `--retries` go in
  either order) retries the job automatically when it ran and exited non-zero: a new job (shown as
  `(retry 1 of N of job 7)`, the setting as `(retries N)`) is queued, runs next, and starts after a 30 s wait; a
  flow resumes from the step that broke, as `queue retry` does. Ctrl-C, a refused flow, a missing folder or the last
  retry used up do not retry. Only the chain's final outcome is notified and counted in the summary; the failed
  attempts end with `== job 7 failed (exit 1): <why>; retrying as job 8 (1 of 2) in 30s`. A manual `queue retry` of
  the final failed job starts a fresh chain with the original N.
- `dock queue cancel <id>` cancels a queued job; `dock queue retry [--fresh] <id>` queues a failed or cancelled one
  again as a new job (a flow with its own copy of the approved flow). A flow job's run is named before it starts and
  kept with the job, so a retry runs `dock flow resume` on it: finished steps are reused and `dock queue list` and the
  `== job` line the runner prints show `(resume from step N)`. The run is checked again when the job starts. If it
  was deleted, is running, or was for a different flow, params or folders, the job starts over and says why
  (`starting over: ...`) and the run it gave up is deleted; a job a dead runner left running resumes its run the same
  way;
  `--fresh` always starts over. A command job just runs again.
- `dock queue clear` deletes done, failed and cancelled jobs, their logs, their saved flows and the flow runs they
  kept (a run a remaining job still refers to stays).
- In `dock shell`, `/queue ...` does the same.

## Schedule

`dock schedule` runs a command or flow at a set time or on a repeat, with no terminal open. It works on macOS only.

```
dock schedule add --daily 07:30 dm url=https://example.com/a.zip
dock schedule add --weekly mon,fri 18:00 --retries 2 dm url=https://example.com/a.zip
dock schedule add --every 6h --yes flow run backup.flow.toml
dock schedule add --at 02:00 --yes flow run reel topic="baby story"
dock schedule on
dock schedule list
dock schedule rm 2
dock schedule off
```

- `add` takes one time, before the command: `--at HH:MM` (once), `--daily HH:MM`, `--weekly DAYS HH:MM` (`mon` to
  `sun`, comma-separated) or `--every N{m,h,d}` (5 minutes to 30 days, counted from when you add it). It checks the
  command as `dock queue add` does, and saves the folder you are in, `--in` / `--out` and `--retries`.
- A flow is shown and asks `Schedule this flow? [y/N]` when you add it (`--yes` skips it; without a terminal it needs
  `--yes`). Its own copy is kept, so later edits to the file do not change what runs.
- `on` starts an agent that checks every minute, also after you log in again. A due schedule becomes a queue job,
  marked `(schedule N)` in `dock queue list`. The agent runs only those jobs: jobs you queued by hand wait for
  `dock queue run`. If a `dock queue run` is already open, it runs the scheduled job.
- The Mac must be awake and you must be logged in. If times were missed while the Mac slept or was shut down, each
  schedule runs once, late. If the last job of a schedule is still queued or running, the next turn is skipped.
- A scheduled run never waits for an answer: anything that would ask fails the job. Notifications are the same as for
  `dock queue run`. Docker (or Podman) must be running.
- `list` shows whether the agent is on and, for each schedule, its next run and last result. `rm` deletes a schedule; a
  job already queued or running stays.
- `off` stops the agent and keeps the schedules. Times that pass while it is off do not run later (an `--at` one shows
  `missed`). A job the agent is running is cancelled. Queued jobs stay, and run at the next `dock schedule on` or
  `dock queue run`.
- `on` saves `PATH`, `LANG`, `LC_*`, `TZ` and your `DOCK_*` settings for scheduled runs. It leaves out anything that may
  hold a secret: a name with `TOKEN`, `KEY`, `SECRET` or `PASSWORD`, or a URL with a user name or password. `add`
  refuses a command whose plugin uses a variable that is set but would not be saved. Run `dock schedule on` again after
  you change a setting, or move or reinstall dock.
- macOS may ask to let Python use a folder such as Desktop, Documents or Downloads. The agent opens the folders of a new
  schedule at its next check (about a minute after `add` when it is on), so answer the prompt then. macOS may ask again
  after a Python upgrade.
- After `dock plugin update`, scheduled flows that use the updated plugin fail until you remove and add them again.
- The agent's own messages are in `$DOCK_HOME/schedule/agent.log`. `dock status` shows the next runs and `dock doctor`
  checks the agent.
- In `dock shell`, `/schedule ...` does the same.

## Status

`dock status` prints one read-only screen of what dock is doing, in eight sections: this machine (free and total
memory, GPU), servers dock started, hosted apps, the queue, the schedule (agent on or off and the next runs), flow
runs you can resume, paired machines and the jobs you sent to them. A section lists at most five rows and ends with
`… N more: <command>` for the rest; a section that cannot be read shows an error line and the others still print.

- `--local` skips the network: paired machines show `not checked` and sent jobs show their last known state.
  Without it the peers are asked at once and the answer is ready within about 2 s, however many are down; a job whose
  machine did not answer is marked `(last known)`.
- `--watch` redraws every 5 seconds on a terminal (Ctrl-C exits).
- `--local` changes nothing in `$DOCK_HOME`, not even a file mode. Without it, asking peers about sent jobs saves
  their last known state in `mesh/sent.json`, and may also tidy permissions and lock files under `mesh/`, the way
  `dock jobs list` and `dock mesh peers` do.
- In `dock shell`, `status` and `/status` print the running plugins, then the same sections.

## Doctor

`dock doctor [plugin-id...]` checks the setup read-only (doctor itself builds, downloads, starts, writes and changes nothing; like every
dock command, opening the dock home makes its `plugin/`, `logs/` and `data/` folders on first use) and prints
`ok`, `warn` or `fail` per check, with a `fix:` line under each problem and a summary. It checks the container
runtime and its daemon (5 s), config.toml and the folders in `[paths]`, free disk space (warns under 10 GB, fails
under 2 GB), each plugin's image, model weights and server port, and the planner (the brain and llm plugins, and the
Ollama endpoint: `DOCK_LLM_URL`, else `http://127.0.0.1:11434`). A plugin id may be its last dotted part
(`transcribe`). A Ollama endpoint that does not answer in time is a `fail` (a direct check with a clear
answer), while an image or port check that did not finish in time is only a `warn` (`not checked in time`). The
endpoint is shown as `scheme://host:port` only, never with a password, path or query. The mesh checks read
`<home>/mesh` as it is and change nothing: no folder yet prints `mesh: not set up`; otherwise the key and certificate
(`fail` when damaged, mismatched or expired, `warn` under 30 days left), the gateway (a `warn` with
`dock mesh serve`, or `--background`, when jobs or model weights are shared and none runs), and each paired machine
(`warn` when it does not answer within 2 s). With a schedule or an agent there is also a `schedule` group: it warns
when the agent is off or not loaded, and fails when its dock path is gone or it has not checked for 5 minutes while no
scheduled job runs. It exits 1 when a check failed,
2 on a usage error. In `dock shell`, use `/doctor`; it cannot be
queued.

## Cleaning up

`dock clean [weights|runs|logs|leftovers ...] [--dry-run] [--yes|-y] [--older-than N{m,h,d}]` lists what dock keeps
on disk, by kind and size (decimal units), asks `Delete these (…)? [y/N]`, and then deletes item by item with what was
freed per kind and in total. Without a kind it covers every kind.

- `weights`: revisions in the Hugging Face cache (`~/.cache/huggingface/hub`) that a dock home once pinned and no
  dock home pins now, and the blobs only those revisions link to. The cache is shared by every dock home on the
  machine (and by other tools), so each dock home keeps a record of what its plugins pin now and have ever pinned in
  `~/.cache/huggingface/dock-pins/` (outside the hub, so Hugging Face's own tools ignore it). Dock writes it whenever
  it runs a plugin, when it fetches weights for one, after a plugin is installed, updated or removed, and when
  `dock clean` starts. A dock home with no record yet (plugins installed before records existed and not run since)
  is not protected until it runs a plugin.
  Revisions no record names, such as downloads from before dock kept records or by other tools, are kept and counted
  in one line; they become cleanable once dock fetches them again. Repos no record names are never touched (listed
  as kept, with their size), nor are blobs no snapshot links to, `.no_exist/`, `.locks/`, or a repo whose folder,
  `snapshots/`, `blobs/` or `refs/` (or a kept revision's snapshot) is a link. A record of a dock home whose folder
  is missing still protects its pins (the line names the record file to delete if that home is really gone); a
  damaged record, or a home whose folder cannot be looked at, skips weights. Links are removed as links and never
  followed. Weights are skipped while a plugin server of any recorded dock home runs, while a mesh gateway of one
  runs with weights shared, when a `servers.json`, `mesh/serve.json` or `mesh/share.json` cannot be read, or when a
  plugin's weights lock cannot be read; this is checked again after you
  answer, and a change then only ever removes items. Deleted files also leave `mesh/weights-verified.json`.
- `leftovers`: container images this dock home built (`dock/<id>:<version>`, `localhost/dock/…` with podman,
  labelled `dev.dock.home=<home>`) for
  plugins that are no longer installed or for versions no longer installed, removed with `image rm` (never `-f`: an
  image a container uses stays and is reported as failed), and folders under `<home>/data/` of plugins that are no
  longer installed. Images are shared by every dock home on the machine, so images another dock home built, or that
  another recorded dock home has installed, are kept and only counted (an unreadable index of one skips images); so are images built before dock labelled them: rebuild one with `dock plugin build <id>`, or
  remove old ones yourself with docker. When the container runtime is missing or does not answer, images are skipped
  and the data folders are still cleaned.

- `runs`: finished queue jobs (done, failed or cancelled, with their log and flow snapshot, as `dock queue clear`
  removes them) and kept flow runs (as `dock flow rm` removes them). Never a running flow run, a queued or running
  job, a failed job whose automatic retry is still to come, or a run a remaining job refers to. Your in/out folders
  and fetched job outputs are never touched.
- `logs`: files in `<home>/logs/`, except `mesh-gateway.log*` and the logs of plugin servers that are running (a
  `servers.json` that cannot be read skips logs). Links are removed as links.

`--older-than N{m,h,d}` (1 to 4 digits; minutes, hours or days) keeps runs, jobs and logs that ended or changed more
recently; it does not apply to weights or leftovers, and naming only those with it is a usage error.

`--dry-run` only lists. Answering anything but `y` deletes nothing and exits 0. With no terminal to ask on, it lists
and exits 1 unless `--yes` is given. It exits 1 when anything failed or a kind was skipped, 2 on a usage error. In
`dock shell`, `clean` and `/clean` never ask: they list, and delete only with `--yes`. It cannot be queued.

## Running jobs on another machine

If you have paired another machine (`dock mesh pair` / `dock mesh join`), you can send it a long command and carry on:

```
dock jobs send dub talk.mp4 --lang de          # picks the best idle machine that has the plugin
dock jobs send --on studio --in ./frames render scene.json
dock jobs send flow run reel topic="baby story"
dock jobs                                       # id, machine, status, age, time, exit code
dock jobs log studio-3 --follow
dock jobs get studio-3                          # the output files, into the folder you sent from (or --to DIR)
dock jobs watch                                 # wait for every unfinished job; fetch and announce each end
dock jobs send --wait dub talk.mp4 --lang de   # send, wait, fetch
dock jobs cancel studio-3
dock jobs retry studio-3                        # run a failed or cancelled job again (--fresh: a flow starts over)
dock jobs rm studio-3
```

- The other machine has to opt in: `dock mesh share jobs on` there, with `dock mesh serve` running (default off).
  Without `--on` dock asks every paired machine at once and takes one that accepts jobs, has the plugin installed at
  the same version and is the least busy (then the best GPU and the most free memory). With `--on <peer>` only that
  one is tried, and it fails with the reason (`studio doesn't accept jobs`, `missing plugin dub`). If no machine can
  take it the job is **not** run here.
- Only the files named in the command are sent (`talk.mp4`, not the rest of the folder), plus everything in `--in DIR`
  (or a global `dock --in DIR jobs send …`) when you give that flag. A file is sent only when it resolves inside the
  `--in` or `--out` folder: the folder you are in is just the base for a relative name, so a file elsewhere is not
  sent. Only whole words are matched: `--input=talk.mp4` is not uploaded, `talk.mp4` is, and a bare word that equals a file name counts as that file. The job gets the whole upload
  checked by hash; Ctrl-C during the upload leaves nothing queued there.
- A flow is shown and approved here, as with `dock queue add` (`--yes` after `flow run`, or a terminal to answer); the
  approved copy with its params filled in is what runs, and the other machine runs it only if its plugins ask for the
  same permissions. A param value (`name=value`) that names a file inside the `--in` or `--out` folder is uploaded
  like a command's file words and the flow refers to it by its place on the other machine; one that names a file
  elsewhere is not sent (dock says so). A value with `{`/`}` text (`{work}`, `{steps...}`) is refused, and `--keep` is
  refused: the other machine keeps no work folder, so files a flow writes to its work folder do not come back.
- `jobs get` fetches only the files the job created or changed in its output folder (not those the flow wrote in its
  work folder), checks each hash, writes them into the `--out` folder the job was sent from (a file that exists gets
  `-1` added to its name), and reports them. `log` shows the output so far, `--follow` waits for the end (before or
  after the id). The output of a peer is cleaned of terminal control codes.
- `jobs watch [--no-get] [--quiet] [id...]` asks each peer every 10 seconds about the jobs you named (all unfinished
  ones without ids; an unknown id is an error). Each end prints a line (`studio-3 done in 4m: dub talk.mp4`,
  `failed (exit 3)`, `cancelled`, or `is gone` when the peer deleted the job or was unpaired) and posts a desktop
  notification (macOS `osascript`, Linux `notify-send`; nothing happens when neither exists, and `--quiet` turns it
  off). A done job's files are fetched like `jobs get`, unless `--no-get` or they were fetched before (`jobs list`
  shows `done, fetched`; `jobs get` always fetches and says so). A machine that can't be reached is reported once
  and waited for (its last known state is not trusted, so watch keeps waiting while it is away). The exit code is 0 when every job is done and every fetch worked, 1 otherwise, 130 on Ctrl-C
  (which only stops the watch: the jobs keep running and nothing is cancelled). `jobs send --wait` does the same for the job it just sent; `--no-get` and `--quiet`
  need `--wait`.
- The other machine keeps your job's files in `~/.dock-jobs/<number>/` (next to its dock home, not in it, because dock
  refuses to mount folders inside the dock home); `[mesh] jobs_dir` in its `config.toml` moves that.
- Limits: 2 GB and 1000 files of input per job, 20 queued jobs per sender on one machine, 10 GiB of your finished jobs
  kept there (the oldest go first), finished jobs deleted after 7 days (get the files before), a log of at most
  64 MiB.
- Security: only machines you paired can send or see jobs, identified by the pinned certificate (not the name), and
  each sender only sees its own jobs. A job runs unattended on the other machine in the usual plugin sandbox with
  that machine's own permissions; it has no terminal, so a plugin that needs a question answered or a consent
  fails with that reason. Both machines need the same plugin versions. Turn `share jobs on` only for machines you trust.
- `dock jobs retry [--fresh] <id>` queues a failed or cancelled job again on the same machine, as the same job
  (same id; its log gets a `== retry` line). A flow resumes the run it kept there, reusing the steps that finished,
  when that run is still the one this job started (same flow, params and folders, not running); this is decided
  again when the job starts, so a run deleted meanwhile makes it start over, and the log says why. `--fresh` always
  starts over. A command job runs again. Files the earlier attempt wrote stay in
  the job's outputs. The retry counts against the same queue limits as a new job, and only the sender of a job can
  retry it. A machine on an older dock answers `doesn't support retrying jobs; update dock there`. The flow run is
  deleted with the job (`dock jobs rm`, or the 7 day cleanup), or when the job starts over.
- `dock jobs` asks every machine for 4 seconds at most and marks an unreachable one with the last state it knew.
  `dock jobs rm <id> --force` forgets a job whose machine is gone.

See `apps/cli/README.md` for `dock mesh share jobs` on the receiving side.

## Docs

- [apps/cli/README.md](apps/cli/README.md): usage, shell, plugins, configuration, `dm`
- [protocol/PROTOCOL.md](protocol/PROTOCOL.md): the plugin protocol
