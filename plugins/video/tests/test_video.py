"""The video command against fake image and narrate servers and a fake encode: checks, order of requests, limits,
output, cleanup, cancel and the safety of what reaches ffmpeg."""

import json
import os
import threading
import time

import pytest
from conftest import ImageServer, NarrateServer, wait_until

from commands import run as video
from plugkit import cancel, ui
from plugkit.cancel import Cancelled, Failure
from plugkit.rpc import Context

SMALL = {"320x180": (320, 180), "180x320": (180, 320)}


class Env:
    def __init__(self, tmp_path, monkeypatch, servers):
        self.cwd = tmp_path / "out"
        self.inn = tmp_path / "in"
        self.cwd.mkdir()
        self.inn.mkdir()
        self.image = servers(ImageServer)
        self.narrate = servers(NarrateServer, seconds=[1.0, 2.0, 0.5])
        self.argv: list[list[str]] = []
        self.files: dict[str, str | bytes] = {}
        self.messages: list[dict] = []
        self.ctx = Context(cwd=str(self.cwd), in_dir=str(self.inn), work=None, call=cancel.Call())
        monkeypatch.setenv("DOCK_IMAGE_URL", self.image.url)
        monkeypatch.setenv("DOCK_NARRATE_URL", self.narrate.url)
        for var in ("DOCK_VIDEO_MAX_SECONDS", "DOCK_VIDEO_MAX_BYTES", "DOCK_IMAGE_MODEL", "DOCK_NARRATE_MODEL"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setattr(video, "SIZES", {**video.SIZES, **SMALL})
        monkeypatch.setattr(video, "encode", self.fake_encode)
        monkeypatch.setattr(ui, "send", self.messages.append)

    def fake_encode(self, argv, expected, dst, call, max_seconds):
        self.argv.append(argv)
        for path in argv:
            if path.startswith(("/", ".")) and os.path.isfile(path) and path != dst:
                with open(path, "rb") as fh:
                    data = fh.read()
                # the music is audio, kept as bytes; every other file is text and must decode
                self.files[os.path.basename(path)] = data if path.endswith("music.wav") else data.decode("utf-8")
        with open(dst, "wb") as fh:
            fh.write(b"mp4")

    def scene_file(self, narrations=("One.", "Two.", "Three."), name="f.scenes.json", **extra):
        doc = {"version": 1, "source": "f.md", **extra,
               "scenes": [{"narration": n, "image_prompt": f"picture {i}"} for i, n in enumerate(narrations, 1)]}
        (self.inn / name).write_text(json.dumps(doc), encoding="utf-8")
        return name

    def run(self, file=None, **inputs):
        file = file or self.scene_file()
        inputs.setdefault("size", "320x180")
        return video.run({"file": file, **inputs}, self.ctx)

    def leftovers(self):
        return sorted(os.listdir(self.cwd))

    def requests(self):
        return len(self.image.requests) + len(self.narrate.requests)


@pytest.fixture
def env(tmp_path, monkeypatch, servers):
    return Env(tmp_path, monkeypatch, servers)


def test_success_result_message_and_files(env):
    # catches: a wrong result shape, name (stem of fox.scenes.json must be fox), or leftovers (R11, R12, AC6)
    result = env.run(env.scene_file(name="fox.scenes.json"))
    assert result == {"file": str(env.cwd / "fox.mp4"), "scenes": 3, "seconds": 3.5}
    assert env.leftovers() == ["fox.mp4"]
    texts = [m["params"]["message"] for m in env.messages if m["method"] == "log"]
    assert "saved fox.mp4 (3 scenes, 0:03)" in texts


def test_clips_set_the_picture_times_and_the_cues(env):
    # catches: durations not coming from the audio, or cues not starting at 0, 1 and 3 s (R8, R9, AC1 timing)
    env.run()
    assert "duration 1.000000" in env.files["img.txt"] and "duration 2.000000" in env.files["img.txt"]
    assert "duration 0.500000" in env.files["img.txt"]
    assert "00:00:00,000 --> 00:00:01,000" in env.files["subs.srt"]
    assert "00:00:01,000 --> 00:00:03,000" in env.files["subs.srt"]
    assert "00:00:03,000 --> 00:00:03,500" in env.files["subs.srt"]


def test_short_clip_is_padded_to_half_a_second(env):
    # catches: a 0.1 s clip flashing by (edge case of the spec)
    env.narrate.seconds = [0.1]
    env.run(env.scene_file(narrations=("Hi.",)))
    assert "duration 0.500000" in env.files["img.txt"]


def test_every_image_request_has_the_size_and_the_first_seed(env):
    # catches: no seed reuse (R4/AC3), or the 1080 side sent as-is (the server wants multiples of 16)
    env.run(size="320x180", quality="full")
    bodies = [r["body"] for r in env.image.requests]
    assert [b["seed"] for b in bodies] == [None, 1234, 1234]
    assert {(b["width"], b["height"]) for b in bodies} == {(320, 256)}
    assert [b["prompt"] for b in bodies] == ["picture 1", "picture 2", "picture 3"]


def test_full_quality_default_size_is_asked_as_1920x1088(env):
    # catches: full not keeping today's sizes, or 1080 sent to a server that only takes multiples of 16
    env.run(env.scene_file(narrations=("A.",)), size=None, quality="full")
    assert [(r["body"]["width"], r["body"]["height"]) for r in env.image.requests] == [(1920, 1088)]
    assert "scale=1920:1080" in " ".join(env.argv[0])


def test_fast_is_the_default_and_asks_for_half_size(env):
    # catches: fast not the default, or the output video shrinking with the render size
    env.run(env.scene_file(narrations=("A.",)), size=None)
    assert [(r["body"]["width"], r["body"]["height"]) for r in env.image.requests] == [(960, 544)]
    assert "scale=1920:1080" in " ".join(env.argv[0])


def test_fast_portrait_asks_for_544x960(env):
    # catches: width and height swapped or rounded wrongly in portrait
    env.run(env.scene_file(narrations=("A.",)), size="1080x1920", quality="fast")
    assert [(r["body"]["width"], r["body"]["height"]) for r in env.image.requests] == [(544, 960)]


@pytest.mark.parametrize(
    ("size", "quality", "expected"),
    [
        ((1080, 1920), "fast", (544, 960)),
        ((1080, 1920), "full", (1088, 1920)),
        ((1920, 1080), "fast", (960, 544)),
        ((1920, 1080), "full", (1920, 1088)),
        ((320, 180), "fast", (256, 256)),
        ((100, 100), "full", (256, 256)),
        ((5000, 4000), "full", (2048, 2048)),
    ],
)
def test_render_size(size, quality, expected):
    # catches: wrong halving, rounding or clamping to the image server's 256..2048 range
    assert video.render_size(size, quality) == expected


def test_voice_reaches_the_narrate_server_and_progress_names_the_scenes(env):
    # catches: --voice ignored; the bar not moving a step per scene or lacking the scene count (R6)
    env.run(voice="am_fenrir")
    assert {r["body"]["voice"] for r in env.narrate.requests} == {"am_fenrir"}
    bars = [m["params"] for m in env.messages if m["method"] == "bar"]
    said = [b.get("message") for b in bars]
    assert "scene 3/3: picture" in said and "scene 1/3: voice" in said
    done = [b["percent"] for b in bars if b.get("message") == "scene 1/3: voice"]
    assert done and done[0] == 0
    percents = [b["percent"] for b in bars if b["percent"] is not None]
    assert percents == sorted(percents)
    assert {0, 31, 63, 95} <= {int(p) for p in percents}


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({"voice": "bob"}, "voice must be one of"),
        ({"size": "640x480"}, "size must be one of"),
        ({"quality": "ultra"}, "quality must be one of fast, full"),
        ({"file": "missing.json"}, "cannot read missing.json"),
        ({"file": ""}, "needs the input file"),
        ({"output": "a/b"}, "output must be a plain name"),
    ],
)
def test_bad_inputs_are_refused_before_any_server_call(env, inputs, message):
    # catches: a bad option reaching a server (R3, AC2)
    env.scene_file()
    inputs = {"file": "f.scenes.json", **inputs}
    with pytest.raises(Failure, match=message):
        video.run({"size": "320x180", **inputs}, env.ctx)
    assert env.requests() == 0
    assert env.leftovers() == []


def bad_music(env, kind, monkeypatch):
    from test_music import make_wav

    if kind == "text":
        (env.inn / "m.wav").write_text("nope")
    elif kind == "empty":
        make_wav(env.inn / "m.wav", frames=0)
    else:
        make_wav(env.inn / "m.wav", frames=5000)
        monkeypatch.setattr(video.music, "MUSIC_MAX_BYTES", 100)


@pytest.mark.parametrize("kind", ["text", "empty", "big"])
def test_bad_music_file_fails_with_its_name_before_any_server_call(env, monkeypatch, kind):
    # catches: music checked after the slow image/narrate work, or a bad file reaching ffmpeg
    bad_music(env, kind, monkeypatch)
    with pytest.raises(Failure, match=r"m\.wav"):
        env.run(music="m.wav")
    assert env.requests() == 0 and env.leftovers() == [] and env.argv == []


def test_music_must_be_a_non_empty_string(env):
    # catches: a number or empty value treated as a file
    with pytest.raises(Failure, match="music must be") as e:
        env.run(music=5)
    assert e.value.code == -32602
    with pytest.raises(Failure, match="music must be"):
        env.run(music="")


@pytest.mark.parametrize("how", ["outside", "dotdot", "symlink"])
def test_music_outside_the_folders_or_through_a_link_is_refused(env, tmp_path, how):
    # catches: music read from anywhere on disk, like the scene file must not be
    from test_music import make_wav

    secret = make_wav(tmp_path / "secret.wav")
    if how == "outside":
        name = str(secret)
    elif how == "dotdot":
        name = "../secret.wav"
    else:
        os.symlink(secret, env.inn / "m.wav")
        name = "m.wav"
    with pytest.raises(Failure, match=r"music (secret|m)\.wav: must be a regular file inside the in folder") as e:
        env.run(music=name)
    assert str(tmp_path) not in str(e.value)
    assert env.requests() == 0


def test_missing_music_names_the_music_file(env, tmp_path):
    # catches: a missing music file reported as the scene file or with a full path
    with pytest.raises(Failure, match=r"music nope\.wav: must be a regular file inside the in folder") as e:
        env.run(music="nope.wav")
    assert str(tmp_path) not in str(e.value)
    assert env.requests() == 0


def test_the_music_written_for_ffmpeg_is_the_bytes_that_were_checked(env, monkeypatch):
    # catches: a second read of the source, so a file swapped after the check reaches ffmpeg
    from test_music import make_wav

    make_wav(env.inn / "m.wav")
    good = (env.inn / "m.wav").read_bytes()
    real_load = video.music.load

    def load_then_swap(path, name, limit):
        raw = real_load(path, name, limit)
        (env.inn / "m.wav").write_bytes(b"swapped")
        return raw

    monkeypatch.setattr(video.music, "load", load_then_swap)
    env.run(music="m.wav")
    assert env.files["music.wav"] == good


def test_good_music_is_copied_into_the_work_folder_and_given_to_ffmpeg(env):
    # catches: music not passed on, or ffmpeg reading the user's file instead of our copy
    from test_music import make_wav

    make_wav(env.inn / "m.wav")
    env.run(music="m.wav")
    argv = env.argv[0]
    path = argv[argv.index("-stream_loop") + 3]
    assert os.path.basename(path) == "music.wav" and os.path.dirname(path).startswith(str(env.cwd))
    assert env.files["music.wav"].startswith(b"RIFF")
    assert "volume=0.15" in " ".join(argv)
    assert env.leftovers() == ["f.mp4"]


def test_bad_scene_file_is_refused_before_any_server_call(env):
    # catches: loading after the first request (R2, AC2)
    (env.inn / "bad.json").write_text(json.dumps({"version": 2, "scenes": []}))
    with pytest.raises(Failure, match="version 1"):
        env.run("bad.json")
    assert env.requests() == 0 and env.leftovers() == []


def test_symlinked_scene_file_is_refused(env, tmp_path):
    # catches: following a link out of the in folder (R1)
    env.scene_file()
    os.symlink(env.inn / "f.scenes.json", env.inn / "link.json")
    with pytest.raises(Failure, match="symbolic link"):
        env.run("link.json")


def test_too_large_scene_file_is_refused(env, monkeypatch):
    # catches: ignoring DOCK_VIDEO_MAX_BYTES (R1)
    monkeypatch.setenv("DOCK_VIDEO_MAX_BYTES", "50")
    with pytest.raises(Failure, match=r"larger than 50 bytes"):
        env.run()


@pytest.mark.parametrize("down", ["image", "narrate"])
def test_server_down_fails_with_how_to_start_it_and_writes_nothing(env, monkeypatch, down):
    # catches: a raw connection error, or files left behind (R7, AC4)
    monkeypatch.setenv(f"DOCK_{down.upper()}_URL", "http://127.0.0.1:1")
    with pytest.raises(Failure, match=rf"{down} server not reachable at http://127\.0\.0\.1:1; start it with `dock {down}"):
        env.run()
    assert env.leftovers() == []


def test_total_length_limit_stops_before_the_next_picture(env, monkeypatch):
    # catches: checking the limit after all pictures are made, or requesting a picture before the check (R10, AC5)
    monkeypatch.setenv("DOCK_VIDEO_MAX_SECONDS", "2")
    env.narrate.seconds = [1.5]
    with pytest.raises(Failure, match=r"scene 2: .*over the limit of 2s"):
        env.run()
    assert [r["body"]["prompt"] for r in env.image.requests] == ["picture 1"]
    assert len(env.narrate.requests) == 2
    assert env.leftovers() == []


def test_existing_output_is_refused_and_left_unchanged(env):
    # catches: overwriting an existing file (R11, AC6)
    (env.cwd / "f.mp4").write_bytes(b"mine")
    with pytest.raises(Failure, match=r"f\.mp4 already exists"):
        env.run()
    assert (env.cwd / "f.mp4").read_bytes() == b"mine"
    assert env.requests() == 0


@pytest.mark.parametrize(("name", "expected"), [("movie", "movie.mp4"), ("movie.mp4", "movie.mp4")])
def test_output_option_adds_mp4(env, name, expected):
    # catches: -o ignored or the extension doubled (R11, AC6)
    env.run(output=name)
    assert env.leftovers() == [expected]


def test_ffmpeg_failure_leaves_no_temporary_files(env, monkeypatch):
    # catches: the temp folder or .part file surviving a failed run (R11, AC6)
    def boom(argv, expected, dst, call, max_seconds):
        with open(dst, "wb") as fh:
            fh.write(b"half")
        raise Failure("video: ffmpeg failed: boom")

    monkeypatch.setattr(video, "encode", boom)
    with pytest.raises(Failure, match="boom"):
        env.run()
    assert env.leftovers() == []


def test_scene_text_goes_to_the_subtitle_file_and_never_to_ffmpeg_arguments(env):
    # catches: input text on ffmpeg's command line or in the lists, or altered in the subtitles (NFR2, AC8)
    text = "It's 5: 100% sure\nnext line"
    env.run(env.scene_file(narrations=(text,)))
    assert text + "\n" in env.files["subs.srt"]
    assert "It" not in " ".join(env.argv[0]) and "sure" not in " ".join(env.argv[0])
    assert "sure" not in env.files["img.txt"] + env.files["aud.txt"]


def test_bad_picture_or_clip_is_refused_with_the_scene_number(env, servers, monkeypatch):
    # catches: a wrong-size picture or empty clip passing (NFR3, AC8)
    env.image.force_size = (10, 10)
    with pytest.raises(Failure, match="scene 1: the image server sent a picture of 10x10, not 320x256"):
        env.run(quality="full")
    env.image.force_size = None
    env.narrate.raw_pcm = b""
    with pytest.raises(Failure, match=r"scene 1: the narrate server at .* not 16-bit PCM"):
        env.run()
    assert env.leftovers() == []


def cancel_soon(ready, delay=0.2):
    def fire():
        wait_until(ready)
        time.sleep(delay)
        cancel.cancelled.set()

    threading.Thread(target=fire, daemon=True).start()


@pytest.mark.parametrize("which", ["image", "narrate"])
def test_cancel_during_a_server_request_ends_within_two_seconds(env, which):
    # catches: a cancel waiting for a blocked server (NFR1, AC7)
    server = getattr(env, which)
    server.block = True
    cancel_soon(server.blocked.is_set)
    started = time.monotonic()
    with pytest.raises(Cancelled):
        env.run()
    assert time.monotonic() - started < 2
    assert wait_until(lambda: env.leftovers() == [])


def test_cancel_during_ffmpeg_stops_it_and_leaves_no_file(env, monkeypatch):
    # catches: ffmpeg left running or its output left behind after a cancel (NFR1, AC7)
    from media import encode as real

    monkeypatch.setattr(video, "encode", real.encode)
    monkeypatch.setattr(video.build, "ffmpeg_args", lambda img, aud, srt, size, dst: ["sh", "-c", f"echo x > {dst}; sleep 30"])
    cancel_soon(lambda: bool(env.ctx.call.procs))
    started = time.monotonic()
    with pytest.raises(Cancelled):
        env.run()
    assert time.monotonic() - started < 3
    assert env.leftovers() == []
    assert env.ctx.call.procs[0].poll() is not None


@pytest.mark.parametrize("env_value, flag", [(None, 2), ("2", 500)])
def test_max_seconds_flag_lowers_the_limit_but_never_raises_it(env, monkeypatch, env_value, flag):
    # catches: the flag ignored, or a flag above DOCK_VIDEO_MAX_SECONDS raising the cap
    if env_value:
        monkeypatch.setenv("DOCK_VIDEO_MAX_SECONDS", env_value)
    env.narrate.seconds = [1.5]
    with pytest.raises(Failure, match=r"scene 2: .*over the limit of 2s"):
        env.run(max_seconds=flag)


@pytest.mark.parametrize("bad", [0, -1, "x", True])
def test_max_seconds_flag_must_be_a_positive_integer(env, bad):
    # catches: zero, negative, text or a bool accepted as a limit
    with pytest.raises(Failure, match="--max-seconds must be a positive integer") as e:
        env.run(max_seconds=bad)
    assert e.value.code == -32602
    assert env.requests() == 0


def test_one_long_scene_stops_fetching_pieces_once_over_the_limit(env, monkeypatch):
    # catches: the limit checked only after all ~50 pieces of a scene were fetched and held
    monkeypatch.setenv("DOCK_VIDEO_MAX_SECONDS", "2")
    env.narrate.seconds = [1.5]
    sentence = "word " * 70 + "end."
    with pytest.raises(Failure, match=r"scene 1: .*over the limit of 2s"):
        env.run(env.scene_file(narrations=(" ".join([sentence] * 6),)))
    assert len(env.narrate.requests) == 2
    assert env.image.requests == []


def test_truncated_png_is_refused_with_the_scene_number(env):
    # catches: a PNG with a good header but a cut body failing generically inside ffmpeg
    import base64
    from conftest import png

    line = json.dumps({"png": base64.b64encode(png(320, 256)[:-20]).decode(), "seed": 1}).encode() + b"\n"
    env.image.raw = line
    with pytest.raises(Failure, match=r"scene 1: .*broken PNG"):
        env.run(quality="full")
    assert env.leftovers() == []


def test_output_taken_while_the_video_was_made_is_refused_before_ffmpeg(env, monkeypatch):
    # catches: ffmpeg and publish running when the name appeared during the media phase
    real = video.make_media

    def taken(*args):
        out = real(*args)
        (env.cwd / "f.mp4").write_bytes(b"mine")
        return out

    monkeypatch.setattr(video, "make_media", taken)
    with pytest.raises(Failure, match=r"f\.mp4 was taken while the video was being made"):
        env.run()
    assert env.argv == []
    assert (env.cwd / "f.mp4").read_bytes() == b"mine"
    assert env.leftovers() == ["f.mp4"]
