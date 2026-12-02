"""End to end: main.py over stdio against a local server."""

import re
import time
from pathlib import Path

from conftest import reply

FIXTURES = Path(__file__).parent / "fixtures"


def page(name):
    return lambda h: reply(h, body=(FIXTURES / f"{name}.html").read_bytes())


def files(out):
    return sorted(p.name for p in out.iterdir())


# bug caught: wrong progress lines, output name, outputs or file content
def test_a_page_is_saved_with_progress_and_outputs(serve, web):
    site = serve({"/blog": page("blog")})
    r = web({"url": site.url("/blog")})
    assert r.code == 0 and r.outputs == {"file": "growing-tomatoes-on-a-balcony.md"}
    said = r.said("info")
    assert said[0] == "fetching 127.0.0.1…" and said[1] == "extracting…"
    assert re.fullmatch(r"wrote growing-tomatoes-on-a-balcony\.md \(\d+ words\)", said[2]), said
    text = (web.out / "growing-tomatoes-on-a-balcony.md").read_text()
    assert text.startswith(f"# Growing Tomatoes on a Balcony\n\nSource: {site.url('/blog')} · Author: Mara Lindqvist · Date: 2025-05-14\n\n")
    assert "A pot of at least twelve litres" in text and "We use cookies" not in text
    assert files(web.out) == ["growing-tomatoes-on-a-balcony.md"]  # no .part left behind


def test_a_second_run_never_overwrites_and_dash_o_and_flags_apply(serve, web):
    site = serve({"/blog": page("blog")})
    assert web({"url": site.url("/blog"), "out": "tomatoes"}).outputs == {"file": "tomatoes.md"}
    assert web({"url": site.url("/blog"), "out": "tomatoes.md", "no_links": True, "no_images": True}).outputs == {"file": "tomatoes-1.md"}
    text = (web.out / "tomatoes-1.md").read_text()
    assert "potting soil" in text and "](" not in text and "![" not in text
    assert "](https://example.com" not in (web.out / "tomatoes.md").read_text() and "![" in (web.out / "tomatoes.md").read_text()


# bug caught: a page without readable content leaves a file behind, or the failure is silent
def test_no_readable_content_writes_no_file(serve, web):
    noscript = ("<html><body><noscript>We're sorry but this app doesn't work properly without JavaScript enabled. "
                "Please enable it to continue.</noscript><div id=root></div></body></html>")
    site = serve({"/app": page("shell"), "/ns": lambda h: reply(h, body=noscript.encode())})
    for path in ("/app", "/ns"):
        r = web({"url": site.url(path)})
        assert r.code == 1
        assert r.said("error") == [f"web: no readable content found at {site.url(path)}; the page may need JavaScript"]
        assert files(web.out) == []


def test_a_failure_is_reported_with_exit_code_1(web):
    r = web({"url": "ftp://example.com/x"})
    assert (r.code, r.said("error")) == (1, ["web: only http(s) URLs are supported"])
    r = web({"url": "http://127.0.0.1:1/"}, env={"DOCK_WEB_ALLOW_PRIVATE": "0"})
    assert r.said("error") == ["web: 127.0.0.1 is a private address"]
    r = web({"url": "http://127.0.0.1:1/"}, env={"DOCK_WEB_TIMEOUT": "soon"})
    assert "DOCK_WEB_TIMEOUT" in r.said("error")[0]
    assert files(web.out) == []


# bug caught: a cancel waits for the stalled server (or its timeout) instead of returning at once
def test_a_cancel_during_a_stalled_server_ends_quickly_with_no_file(serve, web):
    site = serve({})
    site.routes["/stall"] = lambda h: site.release.wait(30)
    s = web.start({"url": site.url("/stall")}, env={"DOCK_WEB_TIMEOUT": "60"})
    s.wait_for_log("fetching")
    time.sleep(0.3)  # let the request reach the server; the stall has no event to wait on
    started = time.monotonic()
    s.cancel()
    r = s.finish()
    assert r.answer["error"]["code"] == -32800
    assert time.monotonic() - started < 2
    assert files(web.out) == []
