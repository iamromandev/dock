"""script.check: parsing the model's dialogue, every rule, rendering and reading the script file."""

import pytest

from script import check


def lines(n, words=20):
    """n turns alternating A and B of `words` words each."""
    return "\n".join(f"{'AB'[i % 2]}: " + " ".join(f"w{i}x{j}" for j in range(words)) for i in range(n))


GOOD = lines(24, 25)  # 600 words, within short


def rule(text, length="short"):
    with pytest.raises(check.Invalid) as e:
        check.parse(text, length)
    return e.value.rule


def test_good_dialogue_parses_into_host_text_pairs():
    # catches: wrong host/text split or a wrong number of turns
    turns = check.parse(GOOD)
    assert len(turns) == 24 and turns[0][0] == "A" and turns[1][0] == "B"
    assert turns[0][1].startswith("w0x0 w0x1")


@pytest.mark.parametrize(("bad", "name"), [
    (GOOD + "\nNarrator: and then", "format"),
    (GOOD + "\n(laughs)", "format"),
    ("B: hi there friend\n" + GOOD, "format"),  # does not start with A
    ("\n".join("A: " + "word " * 25 for _ in range(24)), "one host"),
    (GOOD + "\nA: " + "x" * 401, "turn too long"),
    (lines(10, 20), "too short"),
    (lines(24, 40), "too long"),
    ("", "format"),
])
def test_each_rule_names_itself(bad, name):
    # catches: a rule that is not enforced or is reported under another name
    assert rule(bad) == name


def test_medium_has_its_own_bounds():
    # catches: the length option ignored by the word bounds
    assert rule(GOOD, "medium") == "too short"
    assert len(check.parse(lines(60, 25), "medium")) == 60


def test_lead_in_and_code_fence_are_stripped_and_blank_lines_dropped():
    # catches: a polite lead-in or a fence failing the format rule, or blank lines counted as bad lines
    text = "Sure! Here is the script:\n\n```text\n" + GOOD.replace("\n", "\n\n") + "\n```\n"
    assert check.parse(text) == check.parse(GOOD)


def test_a_lead_in_in_the_middle_is_not_stripped():
    # catches: stripping any line that looks like a lead-in
    mid = GOOD.split("\n")
    mid.insert(5, "Here is a thought")
    assert rule("\n".join(mid)) == "format"


def test_whitespace_in_a_turn_is_collapsed():
    # catches: tabs and runs of spaces kept in the text sent to the voice
    text = GOOD.replace("w0x0 w0x1", "w0x0 \t  w0x1", 1)
    assert check.parse(text)[0][1].startswith("w0x0 w0x1 ")


def test_render_and_read_file_round_trip():
    # catches: render and read_file disagreeing (phase 2 reads what phase 1 writes)
    turns = check.parse(GOOD)
    text = check.render("talk.txt", turns)
    assert text.startswith("# Podcast: talk.txt\n\nA: ")
    assert check.read_file(text) == ("talk.txt", turns)


def spread(total, n):
    """n alternating turns of `total` one-letter words in all."""
    return "\n".join(f"{'AB'[i % 2]}: " + " ".join("w" * (total // n + (i < total % n))) for i in range(n))


@pytest.mark.parametrize(("length", "total", "n", "outcome"), [
    ("short", 450, 20, None), ("short", 449, 20, "too short"),
    ("short", 800, 20, None), ("short", 801, 20, "too long"),
    ("medium", 1200, 60, None), ("medium", 1199, 60, "too short"),
    ("medium", 1900, 60, None), ("medium", 1901, 60, "too long"),
])
def test_word_bounds_are_inclusive(length, total, n, outcome):
    # catches: an off-by-one at the low or high word bound of a length
    text = spread(total, n)
    if outcome is None:
        assert check.words(check.parse(text, length)) == total
    else:
        assert rule(text, length) == outcome


def test_a_turn_of_400_characters_is_accepted_and_401_refused():
    # catches: MAX_TURN compared with >= instead of >
    assert check.parse(GOOD + "\nA: " + "x" * 400)[-1][1] == "x" * 400
    assert rule(GOOD + "\nA: " + "x" * 401) == "turn too long"


@pytest.mark.parametrize("bad", ["x\x1b[31mred", "a\x00b", "ring\x07bell", "\u200b\u200b", "...", "- ! ?"])
def test_a_turn_with_a_control_character_or_no_letter_or_digit_is_a_format_error(bad):
    # catches: ESC, NUL, BEL or an unspeakable turn reaching the narrate server
    assert rule(GOOD + "\nB: " + bad) == "format"


def test_a_host_with_under_a_third_of_the_turns_is_unbalanced():
    # catches: a monologue with one interjection passing; also a natural 1-in-3 conversation failing
    def mix(a, b):
        return "\n".join(["A: " + " ".join(["w"] * 25)] * a + ["B: " + " ".join(["w"] * 25)] * b)

    assert check.parse(mix(16, 8))[0][0] == "A"
    assert rule(mix(17, 7)) == "balance"


def script(body, head="# Podcast: t\n\n"):
    return head + body


def test_a_script_file_is_strict_about_title_and_stray_lines():
    # catches: lead-in or fence stripping, or a late title, accepted in a hand-edited script
    good = "A: hello there\nB: hi back\n"
    assert check.read_file(script("\n\n\n" + good))[1] == [("A", "hello there"), ("B", "hi back")]
    for bad in (script(good, "Sure, here:\n# Podcast: t\n\n"), script(good, "\n# Podcast: t\n\n"),
                script(good, "# Podcast:t\n\n"), script("```\n" + good), script(good + "```\n"),
                script("Here is more\n" + good)):
        with pytest.raises(check.Invalid) as e:
            check.read_file(bad)
        assert e.value.rule == "format"


def test_a_stray_line_in_a_script_reports_its_line_number():
    # catches: a format error without the line, or with the wrong number
    with pytest.raises(check.Invalid) as e:
        check.read_file("# Podcast: t\n\nA: hi\nB: yo\nstray\nA: x\n")
    assert (e.value.rule, e.value.line) == ("format", 5)


@pytest.mark.parametrize(("n", "total", "outcome"), [
    (200, 400, None), (201, 402, "too many turns"), (20, 2500, None), (20, 2501, "too many words"),
])
def test_script_file_caps_turns_and_words(n, total, outcome):
    # catches: a script of any size reaching the narrate server
    text = script(spread(total, n) + "\n")
    if outcome is None:
        assert len(check.read_file(text)[1]) == n
    else:
        with pytest.raises(check.Invalid) as e:
            check.read_file(text)
        assert e.value.rule == outcome
