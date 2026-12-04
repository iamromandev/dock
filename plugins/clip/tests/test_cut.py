"""The ffmpeg argv of a clip cut and the SRT written for it: pure, no ffmpeg."""

from media.cut import argv
from media.probe import display_size
from subs.srt import clean, for_moment, stamp, write
from text.segments import Seg

STYLE = ("FontName=DejaVu Sans,FontSize=14,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
         "BorderStyle=1,Outline=2,Alignment=2,MarginV=60")
HEAD = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", "file,pipe", "-ss", "10.000", "-t",
        "30.000", "-i", "/in/my talk;{x}.mp4", "-map", "0:v:0", "-map", "0:a:0", "-vf"]
TAIL = ["-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", "-y", "-f", "mp4", "/out/.p.part"]
CROP = "crop=min(iw\\,trunc(ih*9/16/2)*2):ih,scale=1080:1920,setsar=1"


def build(w, h, srt):
    return argv("/in/my talk;{x}.mp4", 10.0, 30.0, srt, w, h, "/out/.p.part")


def test_a_wide_source_is_cropped_with_and_without_captions():
    # Bug caught: a 16:9 source padded instead of cropped, an odd crop width, or captions missing/always on.
    assert build(1920, 1080, None) == [*HEAD, CROP, *TAIL]
    assert build(1920, 1080, "clip.srt") == [*HEAD, f"{CROP},subtitles=clip.srt:force_style='{STYLE}'", *TAIL]


def test_no_user_text_is_in_the_filter():
    # Bug caught: the video name reaching the -vf value, where a quote or colon would break the filter.
    assert "talk" not in build(1920, 1080, "clip.srt")[len(HEAD)]


SEGS = [Seg(1, 10.0, 20.0, "hello"), Seg(2, 20.0, 30.0, "{\\fs200}<b>big</b> {x"), Seg(3, 30.0, 40.0, "{\\pos(1,1)}")]


def test_srt_cues_are_shifted_so_the_clip_start_is_zero_and_cleaned():
    # Bug caught: cue times left in source time, or override tags and braces kept.
    cues = for_moment(SEGS, 0, 2, 9.8)
    assert [(c.start_ms, c.end_ms) for c in cues] == [(200, 10200), (10200, 20200)]
    assert [c.text for c in cues] == ["hello", "big (x"]


def test_srt_cues_are_clamped_to_the_clip():
    # Bug caught: a negative start or a cue running past the clip end.
    cues = for_moment(SEGS, 0, 1, 15.0, length=10.0)
    assert [(c.start_ms, c.end_ms) for c in cues] == [(0, 5000), (5000, 10000)]


def test_written_srt_starts_at_zero_and_has_a_clean_text(tmp_path):
    # Bug caught: a wrong SRT time format or the first cue not starting at 00:00:00.
    path = write(for_moment(SEGS, 0, 0, 10.0), tmp_path)
    assert path.name == "clip.srt"
    assert path.read_text() == "1\n00:00:00,000 --> 00:00:10,000\nhello\n"
    assert stamp(3723004, ",") == "01:02:03,004" and clean("<i>a</i>{b}") == "a"


def test_display_size_swaps_for_a_90_or_270_rotation_and_widens_by_the_pixel_aspect_ratio():
    # Bug caught: a phone video stored 1920x1080 with rotation 90 treated as wide, or an anamorphic 1:1 assumption.
    stored = {"width": 1920, "height": 1080}
    assert display_size(stored) == (1920, 1080)
    for rot in (90, -90, 270):
        assert display_size({**stored, "side_data_list": [{"rotation": rot}]}) == (1080, 1920)
    assert display_size({**stored, "tags": {"rotate": "90"}}) == (1080, 1920)
    assert display_size({**stored, "side_data_list": [{"rotation": 180}]}) == (1920, 1080)
    assert display_size({"width": 720, "height": 576, "sample_aspect_ratio": "16:11"}) == (1047, 576)
    assert display_size({"width": 720, "height": 576, "sample_aspect_ratio": "0:1"}) == (720, 576)


def test_bracketed_non_speech_markers_are_stripped_from_cues_and_empty_cues_dropped():
    # Bug caught: "[Music]" or "(applause)" burned into a caption, or an empty cue left in the SRT.
    segs = [Seg(1, 0.0, 10.0, "[Music] hello (applause) there"), Seg(2, 10.0, 20.0, "(laughs)"), Seg(3, 20.0, 30.0, "bye")]
    assert [(c.start_ms, c.text) for c in for_moment(segs, 0, 2, 0.0)] == [(0, "hello there"), (20000, "bye")]
