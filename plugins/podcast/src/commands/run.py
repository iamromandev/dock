"""The podcast command: checks the inputs, reads the source, has the model write a two-host script, saves it and
has the narrate server speak it into one WAV."""

import os
import shutil
import stat
import tempfile

from audio import mix, music, narrate
from audio.encode import MIX_FROM, encode
from plugkit import cancel, env, files, llm, net, ui
from plugkit.cancel import Cancelled, Failure
from script import check
from script.write import write_script
from text.source import clean, decode

NUM_CTX = 8192  # the model's context for one call (source.BUDGET is sized to fit it)
DEFAULT_MAX_BYTES = 1_048_576
MAX_VAR = "DOCK_PODCAST_MAX_BYTES"
MODEL_VAR = "DOCK_NARRATE_MODEL"
DEFAULT_NARRATE_URL = "http://host.docker.internal:7861"
SUFFIXES = (".txt", ".md", ".srt", ".vtt")
VOICES = ("af_heart", "af_bella", "am_michael", "am_fenrir")
DEFAULT_VOICES = ("af_heart", "am_michael")  # host A, host B
PAUSE = 0.4  # seconds of silence between turns
ENCODE_MAX_SECONDS = 3600  # one mix is far faster; this only stops a hung ffmpeg
SCRIPT_SHARE = 30  # percent of the progress bar for the model's stages; the turns share the rest


def resolve_source(name, in_dir, work):
    """The absolute path of the file: inside the in folder (or the flow's work folder). read_file checks it is a
    regular file, never through a final symlink that leaves them or a FIFO. Raises Failure."""
    base = in_dir or work
    if not base:
        raise Failure("podcast needs the in folder (the host sent no in_dir)")
    if "\0" in name or "\0" in base or (work and "\0" in work):
        raise Failure("file must be a file name without NUL characters")
    real = os.path.realpath(os.path.join(base, name))
    roots = [os.path.realpath(r) for r in (in_dir, work) if r]
    if not any(files.inside(real, r) for r in roots):
        raise Failure("file must be inside the in folder")
    return real


def read_file(path, name, limit):
    """The bytes of a regular file of at most `limit` bytes. Raises Failure."""
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer; O_NOFOLLOW: no symlink swapped in after the check
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as e:
        raise Failure(f"cannot read {name}: {e.strerror or e}") from None
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise Failure(f"{name} is not a file in the in folder")
        raw = fh.read(limit + 1)
    if len(raw) > limit:
        raise Failure(f"file is larger than {limit} bytes")
    return raw


def targets(output, source_name, cwd, from_script=False):
    """(wav path, script path), neither of which may exist yet; with `from_script` no script is written, so the
    script path is None and the stem loses a trailing .podcast. Raises Failure."""
    stem = os.path.splitext(source_name)[0]
    if from_script:
        stem = stem.removesuffix(".podcast")
    if not stem or stem in (".", "..") or len(stem.encode()) > 200:
        stem = "podcast"
    script = None if from_script else os.path.join(cwd, f"{stem}.podcast.md")
    if output is None or output == "":
        wav = os.path.join(cwd, f"{stem}.podcast.wav")
    else:
        output = files.plain_name(output, "output")
        wav = os.path.join(cwd, output if output.lower().endswith(".wav") else f"{output}.wav")
    files.Outputs.check([wav] if script is None else [wav, script])
    return wav, script


def parse_voices(value):
    """(voice of A, voice of B). Raises Failure."""
    if value is None or value == "":
        return DEFAULT_VOICES
    parts = [x.strip() for x in value.split(",")]
    if len(parts) != 2 or any(x not in VOICES for x in parts):
        raise Failure(f"voices must be two of {', '.join(VOICES)} separated by a comma, such as af_heart,am_michael")
    if parts[0] == parts[1]:
        raise Failure("voices must be two different voices")
    return parts[0], parts[1]


def turn_failure(number, e):
    """A server's bad answer told with the turn number; 'not reachable' already names the server."""
    return e if "not reachable" in str(e) else Failure(f"turn {number}: {e}")


def joined(pieces):
    """The PCM of the pieces with PAUSE seconds of silence between them."""
    silence = b"\0\0" * round(PAUSE * narrate.SAMPLE_RATE)
    return silence.join(pieces)


def clock(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def voice(turns, ctx, voices, narrate_url, wav, wav_out, mixing, start):
    """Speaks every turn, joins them and publishes the WAV (mixed with the music when `mixing` is
    (music bytes, work dir)). Returns the seconds of the WAV. Raises Failure or Cancelled."""
    pieces = []
    for number, (host, line) in enumerate(turns, 1):
        if ctx.call.cancelled():
            raise Cancelled()
        ui.bar(start + (number - 1) * (MIX_FROM - start) // len(turns), message=f"turn {number}/{len(turns)}")
        try:
            pieces.append(narrate.speak(narrate_url, line, voices[check.HOSTS.index(host)], ctx.call))
        except Failure as e:
            raise turn_failure(number, e) from None
    pcm = joined(pieces)
    if mixing is None:
        wav_out.publish([(wav, narrate.wav([pcm]))], ctx.call)
        return narrate.seconds(pcm)
    raw, work_dir = mixing
    seconds = mix.total(narrate.seconds(pcm))
    ui.bar(MIX_FROM, message="mixing the music")
    voices_path, music_path, mixed = (os.path.join(work_dir, n) for n in ("voices.wav", "music.wav", "mixed.wav"))
    narrate.write_wav(voices_path, pcm)
    with open(music_path, "wb") as fh:
        fh.write(raw)
    encode(mix.ffmpeg_args(voices_path, music_path, seconds, mixed), seconds, mixed, ctx.call, ENCODE_MAX_SECONDS)
    with open(mixed, "rb") as fh:
        wav_out.publish([(wav, fh.read())], ctx.call)
    return seconds


def finish(turns, seconds, wav, script):
    ui.bar(100, done=True)
    saved = os.path.basename(wav) if script is None else f"{os.path.basename(wav)} and {os.path.basename(script)}"
    ui.say("info", f"saved {saved} ({len(turns)} turns, {clock(seconds)})")
    return {"files": [wav] if script is None else [wav, script], "seconds": round(seconds, 1)}


def produce(text, name, ctx, length, voices, narrate_url, wav, script, script_out, wav_out, mixing=None):
    """Runs in a thread: the model writes the script, it is saved, then every turn is spoken. Returns the outputs
    dict. Raises Failure (told to the user) or Cancelled."""

    def ask(system, part):
        return llm.chat(ctx, system, part, num_ctx=NUM_CTX)["content"]  # llm fails a cut-off

    def tick(done, total):
        ui.bar(done * SCRIPT_SHARE // total, message=f"script: step {done}/{total}")

    ui.bar(0, message="writing the script")
    turns = write_script(text, length, ask, tick)
    title = "".join(c if c.isprintable() else " " for c in name)
    body = check.render(title, turns).encode("utf-8", "replace").decode()  # a lone surrogate becomes ?
    script_out.publish([(script, body)], ctx.call)  # kept even when the voicing fails or is cancelled
    seconds = voice(turns, ctx, voices, narrate_url, wav, wav_out, mixing, SCRIPT_SHARE)
    return finish(turns, seconds, wav, script)


def produce_from_script(turns, ctx, voices, narrate_url, wav, wav_out, mixing=None):
    """Runs in a thread: speaks the turns of a given script. Returns the outputs dict."""
    ui.bar(0, message="voicing the script")
    return finish(turns, voice(turns, ctx, voices, narrate_url, wav, wav_out, mixing, 0), wav, None)


def run(inputs, ctx):
    """The podcast command. An unexpected error is told by its type only (it might quote the source)."""
    try:
        return checked_run(inputs, ctx)
    except (Cancelled, Failure):
        raise
    except Exception as e:
        ui.say("error", f"podcast failed: {type(e).__name__}")
        raise Failure(f"internal error: {type(e).__name__}", -32603) from None


def music_input(inputs, ctx):
    """The music file's bytes, or None without --music. Raises Failure naming the music file."""
    name = inputs.get("music")
    if name is None:
        return None
    if not isinstance(name, str) or not name:
        raise Failure("music must be a non-empty file name", -32602)
    label = f"music {os.path.basename(name.rstrip('/')) or 'file'}"
    try:
        src = resolve_source(name, ctx.in_dir, ctx.work)
    except Failure:
        raise Failure(f"{label}: must be a regular file inside the in folder") from None
    return music.load(src, label, music.MUSIC_MAX_BYTES)


def script_turns(raw, base):
    """The turns of a script file's bytes. Raises Failure naming the broken rule, never quoting the script."""
    try:
        text = decode(raw)
    except Failure:
        raise Failure(f"script {base} is not UTF-8 text") from None
    try:
        return check.read_file(text)[1]
    except check.Invalid as e:
        where = f" (line {e.line})" if e.line else ""
        raise Failure(f"script {base} breaks the rule: {e.rule}{where}") from None


def checked_run(inputs, ctx):
    name, given = inputs.get("file"), inputs.get("from_script")
    if (name in (None, "")) == (given in (None, "")):
        raise Failure("podcast needs exactly one of file and from_script (--from-script)", -32602)
    from_script = name in (None, "")
    name = given if from_script else name
    if not isinstance(name, str):
        raise Failure("podcast needs the input file", -32602)
    if any(not isinstance(inputs.get(k), str | None) for k in ("length", "voices", "output")):
        raise Failure("length, voices and output must be strings", -32602)
    base = os.path.basename(name.rstrip("/")) or "document"
    if from_script and inputs.get("length"):
        raise Failure("length cannot be used with --from-script: the script is voiced as it is")
    length = inputs.get("length") or "short"
    if length not in check.LENGTHS:
        raise Failure(f"length must be one of {', '.join(check.LENGTHS)}")
    voices = parse_voices(inputs.get("voices"))
    narrate_url = (os.environ.get(narrate.URL_VAR) or DEFAULT_NARRATE_URL).rstrip("/")
    net.check_url(narrate_url, narrate.URL_VAR)
    model = os.environ.get(MODEL_VAR) or narrate.MODEL
    if model != narrate.MODEL:
        raise Failure(f"{MODEL_VAR} must be {narrate.MODEL}, not {model[:30]}")
    wav, script = targets(inputs.get("output"), base, ctx.cwd, from_script)
    limit = env.positive_int(MAX_VAR, DEFAULT_MAX_BYTES)
    suffix = os.path.splitext(base)[1]
    if from_script and suffix.lower() != ".md":
        raise Failure("--from-script needs a .md script file")
    if not from_script and suffix.lower() not in SUFFIXES:
        raise Failure(f"unsupported file type: use one of {', '.join(SUFFIXES)}")
    path = resolve_source(name, ctx.in_dir, ctx.work)
    raw = read_file(path, base, limit)
    if from_script:
        turns, text = script_turns(raw, base), ""
    else:
        turns, text = None, clean(decode(raw), suffix)
    music_raw = music_input(inputs, ctx)
    script_out = files.Outputs()  # not discarded on a failure: the script is the part worth keeping
    work_dir = tempfile.mkdtemp(dir=ctx.cwd, prefix=".podcast-") if music_raw is not None else None
    try:
        with files.Outputs() as wav_out:  # a failure or a cancel leaves no WAV (or part file) behind
            mixing = None if music_raw is None else (music_raw, work_dir)
            if turns is not None:
                return cancel.run_worker(produce_from_script, (turns, ctx, voices, narrate_url, wav, wav_out, mixing),
                                         ctx.call, "podcast")
            args = (text, base, ctx, length, voices, narrate_url, wav, script, script_out, wav_out, mixing)
            return cancel.run_worker(produce, args, ctx.call, "podcast")
    except (Cancelled, Failure):
        if script_out.published:
            ui.say("info", f"kept the script {os.path.basename(script)}")
        raise
    finally:
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)
