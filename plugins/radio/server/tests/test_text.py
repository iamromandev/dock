from text import clean

CASES = [
    ("Radio \x1b[31mParadise\x1b[0m", "Radio Paradise"),  # ANSI escape sequence
    ("a\x1b]0;evil title\x07b", "ab"),  # OSC sequence
    ("a\x00b\x07c\x7fd\x85e", "abcde"),  # C0, DEL and C1 controls dropped
    ("a\u202eb\u200bc\ufeffd", "abcd"),  # bidi override, zero-width space and BOM (category Cf) dropped
    ("  Jazz \t\n  FM  ", "Jazz FM"),  # whitespace collapsed
    ("Ünï côdé ♪", "Ünï côdé ♪"),  # normal text untouched
]


def test_clean_removes_controls_and_collapses_whitespace():
    for raw, want in CASES:
        assert clean(raw) == want, raw


def test_clean_cuts_to_the_limit():
    assert clean("x" * 500) == "x" * 200
    assert clean("abcdef", limit=3) == "abc"
    assert clean("ab  cd", limit=3) == "ab"  # trailing space stripped after the cut
