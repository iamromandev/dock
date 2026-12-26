"""The HTML page: what it says, and that nothing from outside can become a part of it."""

import base64
import re
from html.parser import HTMLParser

from text import page
from work.child import Look
from work.match import Photo

ELEMENTS = {"html", "head", "meta", "title", "style", "body", "h1", "p", "h2", "div", "figure", "img", "figcaption",
            "span", "strong", "ul", "li"}
JPEG = b"\xff\xd8\xff"


def photo(shown, *, size=2_100_000, taken=None, digest=None, thumbnail=JPEG, width=4032, height=3024):
    look = Look(width, height, taken, bytes(64), bytes(256), bytes(48), False, 10, thumbnail)
    return Photo(f"/in/{shown}", shown, size, digest or shown.encode(), look)


class Parsed(HTMLParser):
    def __init__(self, data):
        super().__init__()
        self.tags, self.texts, self.style = [], [], ""
        self.inside = []
        self.feed(data.decode())
        self.close()
        self.text = " ".join(" ".join(self.texts).split())

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag not in ("meta", "img"):
            self.inside.append(tag)

    def handle_endtag(self, tag):
        assert self.inside.pop() == tag

    def handle_data(self, data):
        if self.inside[-1:] == ["style"]:
            self.style += data
        elif data.strip():
            self.texts.append(data.strip())

    def handle_comment(self, data):
        raise AssertionError("a comment")

    def all(self, name):
        return [attrs for tag, attrs in self.tags if tag == name]


def contrast(a, b):
    def light(colour):
        parts = [int(colour[at:at + 2], 16) / 255 for at in (1, 3, 5)]
        linear = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    low, high = sorted((light(a), light(b)))
    return (high + 0.05) / (low + 0.05)


# Catches a script, a link or a remote font on the page, a picture without a text, and grey text that can't be read.
def test_the_page_works_offline_and_can_be_read():  # AC9
    made = page.page("Holiday", 3, [[photo("a.jpg"), photo("b.jpg")], [photo("c.jpg"), photo("d.jpg")]], [])
    got = Parsed(made)
    assert {tag for tag, _ in got.tags} <= ELEMENTS
    for tag, attrs in got.tags:
        assert not [name for name in attrs if name.startswith("on") or name in ("href", "srcset", "style")], tag
        if "src" in attrs:
            assert tag == "img" and attrs["src"] == "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
    assert [img["alt"] for img in got.all("img")] == ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
    assert len(got.all("h2")) == 2
    assert not re.search(r"url\(|@import|https?:|//", got.style)
    [policy] = [meta["content"] for meta in got.all("meta") if meta.get("http-equiv") == "Content-Security-Policy"]
    assert policy == "default-src 'none'; img-src data:; style-src 'unsafe-inline'"
    assert "prefers-color-scheme: dark" in got.style and "flex-wrap: wrap" in got.style
    for look in (page.LIGHT, page.DARK):
        for text in ("text", "muted", "mark"):
            for behind in ("page", "card"):
                assert contrast(look[text], look[behind]) >= 4.5, (text, behind)
    # every text takes its colour from the tables, which are the only colours in the style
    assert set(re.findall(r"(?<![-\w])color:\s*([^;}]+)", got.style)) <= {"var(--text)", "var(--muted)", "var(--mark)"}
    assert sorted(re.findall(r"#[0-9a-f]{6}", got.style)) == sorted([*page.LIGHT.values(), *page.DARK.values()])


# Catches wrong totals (the suggested one counted), a missing detail or reason, and a copy that isn't marked.
def test_the_page_shows_each_photo_with_its_details_and_the_totals():  # AC10
    best = photo("IMG_0123.HEIC", taken="2026:05:12 14:03:11", digest=b"same")
    second = photo("sub/IMG_0124.HEIC", size=2_000_000)
    copy = photo("IMG_0123 copy.jpg", size=40_000, digest=b"same", width=1600, height=1200)
    got = Parsed(page.page("Holiday", 188, [[best, second, copy]], [("broken.jpg", "damaged")]))
    for words in ("188 images compared", "1 group", "2 photos besides the suggested ones, which use 2.0 MB",
                  "only a hint", "Group 1: 3 photos, 2.0 MB besides the suggested one",
                  "IMG_0123.HEIC Suggested to keep 4032 x 3024, 2.1 MB 12 May 2026, 14:03:11",
                  "sub/IMG_0124.HEIC 4032 x 3024, 2.0 MB no date",
                  "IMG_0123 copy.jpg Exact copy of IMG_0123.HEIC 1600 x 1200, 40 KB no date",
                  "broken.jpg: damaged"):
        assert words in got.text, words
    assert got.text.count("Suggested to keep") == 1
    assert len(got.all("img")) == 3


# Catches a name that is put into the page as it is, in text or in an attribute.
def test_a_file_name_is_only_ever_text():  # AC11
    names = ["<img src=x onerror=alert(1)>.jpg", 'a"b&c.jpg', "two\nlines\u202egpj.jpg", "x' onload='alert(1).jpg"]
    shown = ["<img src=x onerror=alert(1)>.jpg", 'a"b&c.jpg', "two linesgpj.jpg", "x' onload='alert(1).jpg"]
    made = page.page("</title><script>", 4, [[photo(name, digest=b"same") for name in names]],
                     [(name, "damaged") for name in names])
    got = Parsed(made)
    assert {tag for tag, _ in got.tags} <= ELEMENTS
    assert len(got.all("img")) == 4 and all(set(img) == {"src", "alt"} for img in got.all("img"))
    assert [img["alt"] for img in got.all("img")] == shown
    for name in shown:
        assert f"{name}: damaged" in got.text, name
    assert "</title><script>" in got.text
    assert "\u202e" not in made.decode()


def test_a_page_of_50_photos_is_at_most_2_mb():  # AC24
    photos = [photo(f"IMG_{i:04}.HEIC", thumbnail=JPEG + bytes(27_997)) for i in range(50)]
    made = page.page("Holiday", 50, [photos], [])
    assert len(Parsed(made).all("img")) == 50 and len(made) <= 2_000_000
