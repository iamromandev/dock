"""The image and narrate clients against the fake servers: requests, checks of the answers, unreachable servers."""

import socket

import pytest
from conftest import RATE, ImageServer, NarrateServer, pcm, png

from clients import image, narrate
from plugkit import cancel
from plugkit.cancel import Failure


def dead_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def test_image_request_carries_size_and_seed_and_returns_the_server_seed(servers):
    # catches: dropping the seed or size from the request, or not returning the server's seed
    server = servers(ImageServer, seed=777)
    first = image.generate(server.url, "a fox", 320, 192, None, cancel.Call())
    second = image.generate(server.url, "a hen", 320, 192, first[1], cancel.Call())
    assert first[1] == second[1] == 777
    bodies = [r["body"] for r in server.requests]
    assert [(b["prompt"], b["width"], b["height"], b["seed"]) for b in bodies] == [
        ("a fox", 320, 192, None), ("a hen", 320, 192, 777)]
    assert bodies[0]["model"] == "z-image-turbo"


def test_image_with_wrong_size_is_refused(servers):
    # catches: accepting a PNG that is not the requested size
    server = servers(ImageServer, force_size=(100, 100))
    with pytest.raises(Failure, match="picture of 100x100, not 320x192"):
        image.generate(server.url, "a fox", 320, 192, None, cancel.Call())


def test_image_that_is_not_a_png_is_refused(servers):
    # catches: trusting the server's bytes without the PNG header check
    line = b'{"png": "aGVsbG8=", "seed": 1}\n'
    server = servers(ImageServer, raw=line)
    with pytest.raises(Failure, match="not a PNG"):
        image.generate(server.url, "a fox", 320, 192, None, cancel.Call())


def test_png_size_reads_the_header():
    # catches: width and height swapped in the header parse
    assert image.png_size(png(30, 20)) == (30, 20)


def test_image_server_down_names_the_server_and_how_to_start_it():
    # catches: the generic connection error reaching the user
    with pytest.raises(Failure, match=r"image server not reachable at http://127\.0\.0\.1:\d+; start it with `dock image"):
        image.generate(dead_url(), "a fox", 320, 192, None, cancel.Call())


def test_narrate_joins_the_pieces_of_a_long_text(servers):
    # catches: a long narration sent in one request, or pieces dropped or reordered
    server = servers(NarrateServer, seconds=[0.5, 0.25])
    sentence = "word " * 70 + "end."  # 354 characters
    audio = narrate.speak(server.url, f"{sentence} {sentence}", "am_michael", cancel.Call())
    assert len(server.requests) == 2
    assert server.requests[0]["body"]["voice"] == "am_michael"
    assert server.requests[0]["body"]["model"] == "kokoro"
    assert audio == pcm(0.5) + pcm(0.25)
    assert narrate.seconds(audio) == 0.75


@pytest.mark.parametrize("bad", [b"", b"\x01\x02\x03"])
def test_narrate_empty_or_odd_audio_is_refused(servers, bad):
    # catches: a zero-length or half-sample clip passing as audio
    server = servers(NarrateServer, raw_pcm=bad)
    with pytest.raises(Failure, match="not 16-bit PCM"):
        narrate.speak(server.url, "Hello there.", "af_heart", cancel.Call())


def test_narrate_server_down_names_the_server_and_how_to_start_it():
    # catches: the generic connection error reaching the user
    with pytest.raises(Failure, match=r"narrate server not reachable at http://127\.0\.0\.1:\d+; start it with `dock narrate"):
        narrate.speak(dead_url(), "Hello there.", "af_heart", cancel.Call())


def test_wav_wraps_pcm_with_the_narrate_rate():
    # catches: a WAV header with the wrong rate, which would play at the wrong speed
    import io
    import wave

    with wave.open(io.BytesIO(narrate.wav([pcm(0.5)]))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (RATE, 1, 2, RATE // 2)


def test_png_with_a_valid_header_but_a_broken_body_is_refused(servers):
    # catches: only the IHDR being checked, so a truncated or garbage body fails later inside ffmpeg
    import base64
    import json

    good = png(320, 192)
    for bad in (good[:-20], good[:33] + b"garbage" * 5):
        line = json.dumps({"png": base64.b64encode(bad).decode(), "seed": 1}).encode() + b"\n"
        server = servers(ImageServer, raw=line)
        with pytest.raises(Failure, match="broken PNG"):
            image.generate(server.url, "a fox", 320, 192, None, cancel.Call())


def test_plugkit_unreachable_wording_is_what_narrate_looks_for():
    # catches: a plugkit rewording that silently turns our friendly message into the generic one
    from plugkit import net

    with pytest.raises(Failure) as got:
        net.request(dead_url(), "/speak", b"{}", cancel.Call(), service="narrate", var="X", start="s",
                    read_timeout=1, max_reply=10)
    assert str(got.value).startswith(narrate.UNREACHABLE)


def test_speak_stops_fetching_once_the_remaining_seconds_are_used(servers):
    # catches: fetching every piece of a long scene before the limit is checked
    server = servers(NarrateServer, seconds=[1.5])
    sentence = "word " * 70 + "end."
    with pytest.raises(narrate.TooLong):
        narrate.speak(server.url, " ".join([sentence] * 5), "af_heart", cancel.Call(), remaining=2)
    assert len(server.requests) == 2
