"""Which photos are one group, on made-up measures, and how the images are looked at four at a time."""

import hashlib
import math
import random
import threading
import time
from dataclasses import replace

import pytest
from PIL import Image
from plugkit.cancel import Call, Cancelled

from files.sources import Source
from work import child, pool
from work.child import Look
from work.match import RULES, Photo, Rule, alike, groups

RNG = random.Random(7)
GRAY = bytes(RNG.randrange(256) for _ in range(256))


def bits(seed):
    return random.Random(seed).randbytes(64)


def flipped(data, start, count):
    """`data` with `count` bits turned over, from bit `start`."""
    return (int.from_bytes(data) ^ ((1 << count) - 1) << start).to_bytes(64)


def photo(name, *, size=1000, taken=None, digest=None, **measured):
    look = replace(Look(4000, 3000, taken, bits(1), GRAY, bytes([100]) * 48, flat=False, sharp=10, thumbnail=b""),
                   **measured)
    return Photo(f"/in/{name}", name, size, digest or name.encode(), look)


def names(found):
    return [[one.shown for one in group] for group in found]


def grouped(photos, rule="strict"):
    return names(groups(photos, RULES[rule], lambda: None))


def test_the_rules_are_the_plans():
    assert {"strict": Rule(102, 0.05, 3.5, 25), "normal": Rule(128, 0.10, 4.5, 30), "loose": Rule(163, 0.20, 8, 40)} == RULES


# Catches a limit that is off by one, and `<` for `<=`.
@pytest.mark.parametrize("name", RULES)
def test_each_measure_has_its_limit(name):
    rule, a = RULES[name], photo("a")

    def tone(channels, total):
        """A tone whose values in `channels` differ from a's by `total` in all."""
        values = bytearray(a.look.tone)
        places = [at for at in range(48) if at % 3 in channels]
        for i, at in enumerate(places):
            values[at] += total // len(places) + (i < total % len(places))
        return bytes(values)

    assert alike(a, photo("b", bits=flipped(a.look.bits, 0, rule.bits)), rule)
    assert not alike(a, photo("b", bits=flipped(a.look.bits, 0, rule.bits + 1)), rule)
    assert alike(a, photo("b", tone=tone((1, 2), int(rule.chroma * 32))), rule)
    assert not alike(a, photo("b", tone=tone((1, 2), int(rule.chroma * 32) + 1)), rule)
    assert alike(a, photo("b", tone=tone((0,), int(rule.luma * 16))), rule)
    assert not alike(a, photo("b", tone=tone((0,), int(rule.luma * 16) + 1)), rule)

    # two waves that have nothing in common: mixing them sets the correlation
    one, other = [1, -1] * 128, [1, 1, -1, -1] * 64

    def gray(distance):
        c = 1 - distance
        return bytes(128 + round(90 * (c * x + math.sqrt(1 - c * c) * y)) for x, y in zip(one, other))

    wave = photo("a", gray=gray(0))
    assert alike(wave, photo("b", gray=gray(rule.gray * 0.9)), rule)
    assert not alike(wave, photo("b", gray=gray(rule.gray * 1.1)), rule)


# Catches a crop or a turned copy taken for the same picture.
def test_sides_more_than_3_percent_apart_are_not_alike():
    a = photo("a", width=1000, height=1000)
    for width, height, same in ((1030, 1000, True), (1000, 1030, True), (1031, 1000, False), (1000, 1031, False),
                                (500, 500, True)):
        assert alike(a, photo("b", width=width, height=height), RULES["loose"]) is same, (width, height)


# Catches flat pictures grouped by their measures, and exact copies that are flat left apart (AC6).
def test_a_flat_picture_is_alike_only_its_exact_copy():
    white = bytes([250]) * 256
    a, other, copy = (photo(name, flat=True, gray=white, digest=digest)
                      for name, digest in (("a", b"1"), ("other", b"2"), ("copy", b"1")))
    assert grouped([a, other, copy], "loose") == [["a", "copy"]]
    assert not alike(a, photo("b"), RULES["loose"])


def test_each_looser_setting_finds_one_more_pair():  # AC20
    pairs = []
    for seed, apart in ((2, 50), (3, 120), (4, 150)):
        pairs += [photo(f"{seed}a", bits=bits(seed)), photo(f"{seed}b", bits=flipped(bits(seed), 0, apart))]
    assert [len(grouped(pairs, name)) for name in ("strict", "normal", "loose")] == [1, 2, 3]


# Catches linking pairs into a chain, and a photo used twice (AC5).
def test_everything_in_a_group_matches_the_suggested_photo():
    a, b, c = bits(1), flipped(bits(1), 0, 80), flipped(flipped(bits(1), 0, 80), 80, 80)

    def three(best):
        return [photo(name, bits=data, size=2000 if name == best else 1000) for name, data in (("a", a), ("b", b), ("c", c))]

    assert grouped(three("a")) == [["a", "b"]]
    assert grouped(three("b")) == [["b", "a", "c"]]


# Catches the keys of the order swapped or turned round (AC7). Each row beats all the keys after it.
@pytest.mark.parametrize(("best", "rest"), [
    ({"width": 4001, "sharp": 1}, {"sharp": 9, "taken": "2031:01:01 00:00:00", "size": 9}),
    ({"sharp": 11}, {"taken": "2031:01:01 00:00:00", "size": 9999}),
    ({"taken": "2031:01:01 00:00:00", "size": 1}, {"size": 9999}),
    ({"size": 1001}, {}),
    ({}, {}),  # by path
])
def test_the_best_photo_leads(best, rest):
    assert grouped([photo("b", **rest), photo("a" if not best else "z", **best)]) == [
        ["a", "b"] if not best else ["z", "b"]]


# Catches an order that follows the order given (AC8).
def test_the_order_given_changes_nothing():
    photos = [photo(f"{seed}{letter}", bits=bits(seed), size=size)
              for seed in (5, 6, 7) for letter, size in (("x", 100), ("y", 300), ("z", 200))]
    expected = [["5y", "5z", "5x"], ["6y", "6z", "6x"], ["7y", "7z", "7x"]]
    for seed in range(5):
        random.Random(seed).shuffle(photos)
        assert grouped(photos) == expected


def test_a_cancel_stops_the_matching():
    def check():
        raise Cancelled()

    with pytest.raises(Cancelled):
        groups([photo("a"), photo("b")], RULES["strict"], check)


def test_2000_fingerprints_are_grouped_in_time():  # AC24
    rng = random.Random(1)
    photos = [photo(f"{i:04}", bits=rng.randbytes(64), gray=rng.randbytes(256), tone=rng.randbytes(48)) for i in range(2000)]
    started = time.monotonic()
    assert grouped(photos, "loose") == []
    assert time.monotonic() - started < 10


def source(path):
    return Source(str(path), path.name, path.stem, "", path.stat().st_size)


@pytest.fixture
def files(tmp_path):
    def make(count):
        made = []
        for i in range(count):
            path = tmp_path / f"{i:02}.png"
            Image.new("RGB", (40 + i, 30), (i * 20, 90, 90)).save(path)
            made.append(source(path))
        return made

    return make


# Catches a lost or reordered photo, a digest of the wrong bytes, a bad image that ends the run, and progress that
# comes from a worker thread or stops short.
def test_every_image_is_looked_at_or_listed_with_its_reason(files, tmp_path):
    sources = files(6)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"no picture")
    sources.insert(2, source(bad))
    sources.append(Source(str(tmp_path / "gone.png"), "gone.png", "gone", "", 1))
    told, here = [], threading.current_thread()

    def tell(done):
        assert threading.current_thread() is here
        told.append(done)

    photos, skipped = pool.look_at(sources, Call(), tell)
    good = [one for one in sources if one.shown[0].isdigit()]
    assert [(p.path, p.shown, p.size, p.look.width) for p in photos] == [
        (s.path, s.shown, s.size, 40 + i) for i, s in enumerate(good)]
    assert [p.digest for p in photos] == [hashlib.sha256((tmp_path / s.shown).read_bytes()).digest() for s in good]
    assert skipped == [("bad.png", "not a supported image"), ("gone.png", "cannot be read")]
    assert told == sorted(set(told)) and told[-1] == 8


# Catches more or fewer than four children, and children or waiting images left over after a cancel or an error.
@pytest.mark.parametrize("how", ["cancel", "error"])
def test_a_cancel_or_an_error_kills_the_children_and_drops_the_rest(how, files, tmp_path, monkeypatch):
    script = tmp_path / "stand_in.py"
    # the first image is answered with an error, so that `tell` is called; the others never end
    script.write_text("import os, sys\nif os.fstat(0).st_size == 1:\n    sys.exit(1)\n"
                      "r, w = os.pipe()\nos.read(r, 1)\n")
    monkeypatch.setattr(child, "LOOK", str(script))
    short = tmp_path / "short.png"
    short.write_bytes(b"x")
    sources = [source(short), *files(9)]
    four_wait = threading.Event()

    class Watched(Call):
        def track(self, proc):
            super().track(proc)
            if len(self.procs) == 5:  # the short one, and one child in each of the four workers
                four_wait.set()

    call = Watched()

    def tell(done):
        assert four_wait.wait(10)
        if how == "error":
            raise OSError("broken pipe")
        call.stop()

    started = time.monotonic()
    with pytest.raises(OSError if how == "error" else Cancelled):
        pool.look_at(sources, call, tell)
    assert time.monotonic() - started < 10
    assert len(call.procs) == 5
    assert all(proc.wait(timeout=5) is not None for proc in call.procs)
    assert not [t for t in threading.enumerate() if t.name.startswith("look") and t.is_alive()]


# Catches a suggestion that goes by the folder's name.
def test_the_first_by_name_is_suggested_whatever_its_folder():  # R8
    assert grouped([photo("a/z.jpg"), photo("b/a.jpg"), photo("c/a.jpg")]) == [["b/a.jpg", "c/a.jpg", "a/z.jpg"]]
