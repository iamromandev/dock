"""media.build: the concat lists, the SRT text and ffmpeg's arguments (pure functions)."""

from media import build


def test_concat_images_gives_each_picture_its_duration_and_repeats_the_last():
    # catches: the demuxer dropping the last picture's duration (it ignores it unless the file is listed again)
    text = build.concat_images(["01.png", "02.png"], [1.0, 2.5])
    assert text == ("ffconcat version 1.0\nfile '01.png'\nduration 1.000000\n"
                    "file '02.png'\nduration 2.500000\nfile '02.png'\n")


def test_concat_audio_lists_the_files_in_order():
    # catches: clips joined out of scene order
    assert build.concat_audio(["01.wav", "02.wav"]) == "ffconcat version 1.0\nfile '01.wav'\nfile '02.wav'\n"


def test_srt_times_and_numbering():
    # catches: wrong time format, or cues not numbered from 1
    text = build.srt([(0.0, 1.0, "One."), (1.0, 3661.2345, "Two.")])
    assert text == "1\n00:00:00,000 --> 00:00:01,000\nOne.\n\n2\n00:00:01,000 --> 01:01:01,234\nTwo.\n"


def test_srt_keeps_quotes_colons_percent_and_newlines_as_they_are():
    # catches: escaping that would change what the viewer reads (AC8)
    text = build.srt([(0.0, 1.0, "It's 5: 100% sure\nnext line")])
    assert "It's 5: 100% sure\nnext line\n" in text


def test_srt_turns_a_blank_line_inside_a_cue_into_one_newline():
    # catches: a blank line ending the cue early, which breaks every cue after it
    text = build.srt([(0.0, 1.0, "a\n\n\nb"), (1.0, 2.0, "c")])
    assert text == "1\n00:00:00,000 --> 00:00:01,000\na\nb\n\n2\n00:00:01,000 --> 00:00:02,000\nc\n"


def test_ffmpeg_args_use_our_files_only_and_the_planned_encoding():
    # catches: scene text reaching the command line, or a missing stream map / encoder setting
    args = build.ffmpeg_args("/w/img.txt", "/w/aud.txt", "/w/s.srt", (1920, 1080), "/o/.x.mp4.part")
    assert args[0] == "ffmpeg"
    assert args[-1] == "/o/.x.mp4.part"
    joined = " ".join(args)
    for part in ("-map 0:v", "-map 1:a", "-map 2:s", "-c:v libx264", "-c:a aac", "-c:s mov_text",
                 "-movflags +faststart", "-shortest", "-f mp4", "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos", "crop=1920:1080", "fps=30",
                 "format=yuv420p", "-progress pipe:1"):
        assert part in joined, part
    assert args.count("-i") == 3
    assert [a for a in args if a.startswith("/")] == ["/w/img.txt", "/w/aud.txt", "/w/s.srt", "/o/.x.mp4.part"]


NO_MUSIC = [
    "ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
    "-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "1", "-i", "/w/img.txt",
    "-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "1", "-i", "/w/aud.txt",
    "-protocol_whitelist", "file,pipe", "-i", "/w/s.srt",
    "-map", "0:v", "-map", "1:a", "-map", "2:s", "-vf",
    "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080,fps=30,format=yuv420p",
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-c:s", "mov_text",
    "-shortest", "-movflags", "+faststart", "-f", "mp4", "-progress", "pipe:1", "-nostats", "-y", "/o/x",
]


def test_ffmpeg_args_without_music_are_exactly_the_old_list():
    # catches: any change to the no-music command line
    assert build.ffmpeg_args("/w/img.txt", "/w/aud.txt", "/w/s.srt", (1920, 1080), "/o/x") == NO_MUSIC


def music_args(seconds):
    return build.ffmpeg_args("/w/img.txt", "/w/aud.txt", "/w/s.srt", (1920, 1080), "/o/x", "/w/music.wav", seconds)


def test_music_is_a_looped_fourth_input_mixed_quietly_and_mapped():
    # catches: no loop, no whitelist before the input, wrong gain/mix, or the raw narration still mapped
    args = music_args(60.0)
    i = args.index("/w/music.wav")
    assert args[i - 5:i + 1] == ["-protocol_whitelist", "file,pipe", "-stream_loop", "-1", "-i", "/w/music.wav"]
    assert args.count("-i") == 4
    graph = args[args.index("-filter_complex") + 1]
    assert graph == ("[3:a]volume=0.15,afade=t=in:d=1.0,afade=t=out:st=58.0:d=2.0[m];"
                     "[1:a][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]")
    maps = [args[k + 1] for k, a in enumerate(args) if a == "-map"]
    assert maps == ["0:v", "[a]", "2:s"]
    assert "-shortest" in args


def test_short_video_gets_fades_of_a_third_of_its_length():
    # catches: fades longer than the video (T=2 -> 2/3 s each, fade out starting at 4/3)
    graph = music_args(2.0)[music_args(2.0).index("-filter_complex") + 1]
    assert "afade=t=in:d=0.666667" in graph
    assert "afade=t=out:st=1.333333:d=0.666667" in graph


def test_srt_replaces_markup_characters_with_lookalikes():
    # catches: <b>, {\\an8} or backslash codes reaching ffmpeg's subtitle parser unescaped
    out = build.srt([(0, 1, "<b>x</b> {\\an8} a\\Nb")])
    assert "<" not in out and "{" not in out and "\\" not in out
