"""audio.mix: the exact ffmpeg arguments that put the voices between an intro and an outro over a music bed."""

from audio import mix


def test_graph_delays_the_voices_and_fades_the_music_to_the_total_length():
    # catches: voices not delayed or padded, fade-out starting at the wrong time, music louder than the voices
    assert mix.graph(30.0) == (
        "[0:a]adelay=5000:all=1,apad=pad_dur=4[v];"
        "[1:a]volume=0.12,afade=t=in:d=1,afade=t=out:st=27:d=3[m];"
        "[v][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:level=0[a]")
    assert "afade=t=out:st=12.345:d=3" in mix.graph(15.345)


def test_every_input_is_whitelisted_and_the_music_is_looped():
    # catches: an input opened without the protocol whitelist, or music not looped
    argv = mix.ffmpeg_args("/w/voices.wav", "/w/music.wav", 30.0, "/w/out.wav")
    voices, music = [i for i, a in enumerate(argv) if a == "-i"]
    pair = ["-protocol_whitelist", mix.PROTOCOLS]
    assert any(argv[k:k + 2] == pair for k in range(voices))
    assert any(argv[k:k + 2] == pair for k in range(voices + 2, music))
    assert argv[voices + 1] == "/w/voices.wav" and argv[music + 1] == "/w/music.wav"
    assert "-stream_loop" not in argv[:voices] and argv[music - 2:music] == ["-stream_loop", "-1"]
