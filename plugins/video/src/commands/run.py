"""The video command: checks the inputs, reads the scene file, gets a narration and a picture for each scene from
the local servers, joins them with one ffmpeg run into a .part file and publishes the MP4."""

import os
import secrets
import shutil
import stat
import tempfile

from clients import image, narrate
from media import build, music
from media.encode import encode, remove
from plugkit import cancel, env, files, net, ui
from plugkit.cancel import Cancelled, Failure
from scenes.load import Story, load

DEFAULT_MAX_BYTES = 1_048_576
DEFAULT_MAX_SECONDS = 1800
ENCODE_MAX_SECONDS = 3600  # one ffmpeg run of a slideshow is far faster; this only stops a hung process
DEFAULT_IMAGE_URL = "http://host.docker.internal:7860"
DEFAULT_NARRATE_URL = "http://host.docker.internal:7861"
SIZES = {"1920x1080": (1920, 1080), "1080x1920": (1080, 1920)}
DEFAULT_SIZE = "1920x1080"
QUALITIES = ("fast", "full")
DEFAULT_QUALITY = "fast"
MIN_SIDE, MAX_SIDE = 256, 2048  # the image server's range
VOICES = ("af_heart", "af_bella", "am_michael", "am_fenrir")
DEFAULT_VOICE = "af_heart"
MIN_CLIP = 0.5  # seconds: a shorter clip is padded with silence
SIDE_MULTIPLE = 16  # the image server takes sides that are multiples of 16
SCENES_SHARE = 95  # the scenes take the bar up to this percent, ffmpeg the rest
MAX_NAME_TRIES = 10


def resolve_source(name, in_dir, work):
    """The absolute path of the file: inside the in folder (or the flow's work folder), and not a symlink.
    Raises Failure."""
    base = in_dir or work
    if not base:
        raise Failure("video needs the in folder (the host sent no in_dir)")
    if "\0" in name or "\0" in base or (work and "\0" in work):
        raise Failure("file must be a file name without NUL characters")
    joined = os.path.join(base, name)
    if os.path.islink(joined):
        raise Failure("file must not be a symbolic link")
    real = os.path.realpath(joined)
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


def target_path(output, source_name, cwd):
    """The path of the MP4, which must not exist yet. Raises Failure."""
    if output is None or output == "":
        stem = os.path.splitext(source_name)[0].removesuffix(".scenes")
        try:
            stem = files.plain_name(stem, "name", 150)
        except Failure:
            stem = ""
        filename = f"{stem or 'video'}.mp4"
    else:
        output = files.plain_name(output, "output", 240)
        filename = output if output.endswith(".mp4") else f"{output}.mp4"
    path = os.path.join(cwd, filename)
    files.Outputs.check([path])
    return path


def make_part(out_dir, final):
    """A new, empty .part file only this run owns: its name is random and it is created exclusively, never through a
    link."""
    for _ in range(MAX_NAME_TRIES):
        part = os.path.join(out_dir, f".{os.path.basename(final)}.{secrets.token_hex(4)}.part")
        try:
            os.close(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644))
        except FileExistsError:
            continue
        except OSError as e:
            raise Failure(f"cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        return part
    raise Failure(f"cannot create a temporary file for {os.path.basename(final)}")


def publish(part, final, call):
    """Links `part` to `final` (never replacing a file) and removes the part. Held under the call lock, after the
    cancel check, so a cancel never lands halfway."""
    with call.lock:
        if call.cancelled():
            raise Cancelled()
        try:
            os.link(part, final)
        except FileExistsError:
            raise Failure(f"{os.path.basename(final)} already exists") from None
        except OSError as e:
            raise Failure(f"cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        remove(part)


def rounded_up(side):
    return -(-side // SIDE_MULTIPLE) * SIDE_MULTIPLE


def render_size(size: tuple[int, int], quality: str) -> tuple[int, int]:
    """The size the pictures are requested at: half of `size` for fast (ffmpeg scales them up), `size` for full,
    each side rounded up for the image server and kept within its range."""
    def side(value):
        if quality == "fast":
            value = -(-value // 2)
        return min(MAX_SIDE, max(MIN_SIDE, rounded_up(value)))
    return side(size[0]), side(size[1])


def padded(pcm):
    """The PCM, with silence added when it is shorter than MIN_CLIP."""
    missing = round(MIN_CLIP * narrate.SAMPLE_RATE) - len(pcm) // 2
    return pcm + b"\0\0" * missing if missing > 0 else pcm


def scene_failure(number, e):
    """A server's bad answer told with the scene number; 'not reachable' already names the server."""
    return e if "not reachable" in str(e) else Failure(f"scene {number}: {e}")


def step(done, total, message):
    ui.bar(done * SCENES_SHARE / total, message=message)


def make_media(story: Story, work_dir, render, voice, max_seconds, call, image_url, narrate_url) -> list[float]:
    """Runs in a thread: for each scene the narration first, then (when the total is still within the limit) the
    picture. Writes NN.wav and NN.png in `work_dir` and returns each clip's length in seconds."""
    total = len(story.scenes)
    width, height = render
    durations: list[float] = []
    seed = None
    for number, scene in enumerate(story.scenes, 1):
        label = f"scene {number}/{total}"
        name = os.path.join(work_dir, f"{number:02d}")
        step(number - 1, total, f"{label}: voice")
        try:
            pcm = padded(narrate.speak(narrate_url, scene.narration, voice, call,
                                       remaining=max_seconds - sum(durations)))
        except narrate.TooLong:
            raise Failure(f"scene {number}: the narration so far is over the limit of {max_seconds}s") from None
        except Failure as e:
            raise scene_failure(number, e) from None
        durations.append(narrate.seconds(pcm))
        step(number - 1, total, f"{label}: picture")
        try:
            data, seed = image.generate(image_url, scene.image_prompt, width, height, seed, call)
        except Failure as e:
            raise scene_failure(number, e) from None
        if call.cancelled():
            raise Cancelled()
        narrate.write_wav(f"{name}.wav", pcm)
        with open(f"{name}.png", "wb") as fh:
            fh.write(data)
        step(number, total, f"{label}: done")
    return durations


def write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def assemble(story, durations, work_dir, size, part, call, music_path=None):
    """Writes the lists and the subtitle file and runs ffmpeg into `part`."""
    names = [f"{n:02d}" for n in range(1, len(durations) + 1)]
    starts = [sum(durations[:i]) for i in range(len(durations))]
    cues = [(start, start + length, scene.narration) for start, length, scene in zip(starts, durations, story.scenes, strict=True)]
    img_list, aud_list, srt_path = (os.path.join(work_dir, n) for n in ("img.txt", "aud.txt", "subs.srt"))
    write(img_list, build.concat_images([f"{n}.png" for n in names], durations))
    write(aud_list, build.concat_audio([f"{n}.wav" for n in names]))
    write(srt_path, build.srt(cues))
    step(len(durations), len(durations), "joining the scenes")
    extra = {"music": music_path, "seconds": sum(durations)} if music_path else {}
    encode(build.ffmpeg_args(img_list, aud_list, srt_path, size, part, **extra), sum(durations), part, call, ENCODE_MAX_SECONDS)


def clock(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def run(inputs, ctx):
    """The video command. An unexpected error is told by its type only (it might quote the scene text)."""
    try:
        return checked_run(inputs, ctx)
    except (Cancelled, Failure):
        raise
    except Exception as e:
        ui.say("error", f"video failed: {type(e).__name__}")
        raise Failure(f"internal error: {type(e).__name__}", -32603) from None


def option(inputs, key, allowed, default):
    value = inputs.get(key)
    if value is None or value == "":
        return default
    if not isinstance(value, str) or value not in allowed:
        raise Failure(f"{key} must be one of {', '.join(allowed)}", -32602)
    return value


def checked_run(inputs, ctx):
    name = inputs.get("file")
    if not isinstance(name, str) or not name:
        raise Failure("video needs the input file", -32602)
    if not isinstance(inputs.get("output"), str | None):
        raise Failure("output must be a string", -32602)
    voice = option(inputs, "voice", VOICES, DEFAULT_VOICE)
    size_name = option(inputs, "size", SIZES, DEFAULT_SIZE)
    quality = option(inputs, "quality", QUALITIES, DEFAULT_QUALITY)
    image_url = (os.environ.get("DOCK_IMAGE_URL") or DEFAULT_IMAGE_URL).rstrip("/")
    narrate_url = (os.environ.get("DOCK_NARRATE_URL") or DEFAULT_NARRATE_URL).rstrip("/")
    net.check_url(image_url, "DOCK_IMAGE_URL")
    net.check_url(narrate_url, narrate.URL_VAR)
    for var, wanted in (("DOCK_IMAGE_MODEL", image.MODEL), ("DOCK_NARRATE_MODEL", narrate.MODEL)):
        model = os.environ.get(var) or wanted
        if model != wanted:
            raise Failure(f"{var} must be {wanted}, not {model[:30]}")
    limit = env.positive_int("DOCK_VIDEO_MAX_BYTES", DEFAULT_MAX_BYTES)
    max_seconds = env.positive_int("DOCK_VIDEO_MAX_SECONDS", DEFAULT_MAX_SECONDS)
    cap = inputs.get("max_seconds")
    if cap is not None:
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise Failure("--max-seconds must be a positive integer", -32602)
        max_seconds = min(max_seconds, cap)
    base = os.path.basename(name.rstrip("/")) or "scenes"
    story = load(read_file(resolve_source(name, ctx.in_dir, ctx.work), base, limit))
    music_name = inputs.get("music")
    music_raw = None
    if music_name is not None:
        if not isinstance(music_name, str) or not music_name:
            raise Failure("music must be a non-empty file name", -32602)
        label = f"music {os.path.basename(music_name.rstrip('/')) or 'file'}"
        try:
            music_src = resolve_source(music_name, ctx.in_dir, ctx.work)
        except Failure:
            raise Failure(f"{label}: must be a regular file inside the in folder") from None
        music_raw = music.load(music_src, label, music.MUSIC_MAX_BYTES)
    target = target_path(inputs.get("output"), base, ctx.cwd)
    size = SIZES[size_name]
    ui.bar(0, message="starting")
    work_dir = tempfile.mkdtemp(dir=ctx.cwd, prefix=".video-")
    part = None
    try:
        durations = cancel.run_worker(
            make_media, (story, work_dir, render_size(size, quality), voice, max_seconds, ctx.call, image_url, narrate_url), ctx.call, "video")
        try:
            files.Outputs.check([target])
        except Failure:
            raise Failure(f"{os.path.basename(target)} was taken while the video was being made") from None
        part = make_part(ctx.cwd, target)
        music_path = None
        if music_raw is not None:
            music_path = os.path.join(work_dir, "music.wav")
            with open(music_path, "wb") as fh:
                fh.write(music_raw)
        assemble(story, durations, work_dir, size, part, ctx.call, music_path)
        publish(part, target, ctx.call)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        if part is not None:
            remove(part)
    seconds = sum(durations)
    ui.bar(100, done=True)
    count = len(durations)
    ui.say("info", f"saved {os.path.basename(target)} ({count} scene{'' if count == 1 else 's'}, {clock(seconds)})")
    return {"file": target, "scenes": count, "seconds": round(seconds, 1)}
