"""The model's answer, cleaned, and the entry it becomes."""

import importlib.util
import json
import sys
import unicodedata
import unittest
from pathlib import Path

from text.entry import Entry, markdown, parse, plain

PASSAGES = Path(__file__).resolve().parents[2] / "find" / "src" / "text" / "passages.py"


def find_markdown():
    """`markdown` of the find plugin, loaded by path: both plugins have a `text` package."""
    spec = importlib.util.spec_from_file_location("find_passages", PASSAGES)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclass looks itself up there
    spec.loader.exec_module(module)
    return module.markdown


def answer(description="A red drum on a floor.", keywords=("drum", "red", "music"), text=""):
    return json.dumps({"description": description, "keywords": list(keywords) if isinstance(keywords, tuple) else keywords,
                       "text": text})


HOSTILE = ("A dog\n\n# Heading\n## Another\n```\ncode\n```\n~~~\n- item\n1. one\n> quote\n"
           "[link](http://x.example) ![image](y.png) <img src=z> **bold** <!-- c --> \r\u2028--- === ") * 40


class Plain(unittest.TestCase):
    def test_nothing_that_is_markup_comes_out(self):
        for value, clean in (("# A heading", "A heading"), ("- an item", "an item"), ("1. first 2) no", "first 2) no"),
                             ("```py\nx\n```", "'''py x '''"), ("[a](b) ![c](d)", "a)(b) !(c)(d)"),
                             ("see <b>this</b> **now**", "see bthis/b now"), ("> quoted", "quoted"), ("~~~", ""),
                             ("  two\t\n  words ", "two words"), ('"Open" sign', '"Open" sign'), ("12 cats", "12 cats")):
            with self.subTest(value):
                self.assertEqual(plain(value, 200), clean)

    def test_bidirectional_and_zero_width_characters_become_spaces(self):
        got = plain("a\u202eb\u200bc\u2066d\ufeffe\x00f\x1bg\u200fh\ud800i", 100)
        self.assertEqual(got, "a b c d e f g h i")

    def test_a_long_value_is_cut_at_the_last_word_that_fits(self):
        self.assertEqual(plain("aaa bbb ccc", 11), "aaa bbb ccc")
        self.assertEqual(plain("aaa bbb ccc", 10), "aaa bbb…")
        self.assertEqual(plain("aaa bbb ccc", 8), "aaa bbb…")
        self.assertEqual(plain("abcdefgh", 5), "abcd…")


class Parse(unittest.TestCase):
    def test_a_good_answer(self):
        got = parse(answer("A red drum on a floor.", ("drum", "red", "music"), "PEARL"))
        self.assertEqual(got, Entry("A red drum on a floor.", ("drum", "red", "music"), "PEARL"))

    def test_what_is_asked_again(self):
        for name, content in (
                ("not JSON", "a drum"), ("not an object", "[1, 2]"), ("null", "null"), ("empty", ""),
                ("no content", None), ("deep", "[" * 100_000), ("huge number", "9" * 10_000),
                ("missing text", '{"description": "A red drum here.", "keywords": ["a", "b", "c"]}'),
                ("description is a number", answer(description=5)), ("description is empty", answer("")),
                ("two words", answer("Red drum.")), ("two words are left", answer("A sign " + "x" * 300)), ("marks are no words", answer("Drum - * # ...")),
                ("keywords are a string", answer(keywords="drum, red, music")),
                ("a keyword is a number", answer(keywords=["drum", "red", 3])),
                ("text is null", answer(text=None)),
                ("two keywords after doubles", answer(keywords=("drum", "Drum", "red", "RED", "#"))),
                ("Chinese", answer("一只红色的鼓放在地板上。", ("鼓", "红色", "音乐"))),
                ("Chinese with spaces", answer("一只 红色的 鼓。", ("鼓", "红色", "音乐"))),
        ):
            with self.subTest(name):
                self.assertIsNone(parse(content))

    def test_english_with_a_little_of_another_script_is_kept(self):
        got = parse(answer("A café sign with the word 鼓 above a door.", text="鼓楼 东大街"))
        self.assertEqual(got.text, "鼓楼 东大街")

    def test_keywords_lose_doubles_and_stop_at_ten_and_at_150_characters(self):
        words = ("Drum", "drum", "DRUM", *[f"word{n}" for n in range(30)])
        self.assertEqual(parse(answer(keywords=words)).keywords, ("Drum", *[f"word{n}" for n in range(9)]))
        at = ("a" * 48, "b" * 49, "c" * 49)  # 48 + 2 + 49 + 2 + 49 = 150
        self.assertEqual(parse(answer(keywords=(*at, "dd"))).keywords, at)
        over = ("a" * 40, "b" * 40, "c" * 40, "d" * 22)  # 150 is 40 + 2 + 40 + 2 + 40 + 2 + 24
        self.assertEqual(parse(answer(keywords=over)).keywords, over)
        over = ("a" * 40, "b" * 40, "c" * 40, "d" * 25, "e")
        self.assertEqual(parse(answer(keywords=over)).keywords, over[:3])

    def test_description_and_text_at_and_over_their_limits(self):
        exact = "a b d " + "c" * 274
        got = parse(answer(exact, text="t" * 120))
        self.assertEqual((got.description, got.text), (exact, "t" * 120))
        got = parse(answer(exact + "c", text="t" * 121))
        self.assertEqual((got.description, got.text), ("a b d…", "t" * 119 + "…"))


    def test_the_text_and_the_keywords_keep_how_they_start(self):
        # Catches a price without its sign and a temperature that is no longer below zero.
        for value in ("-20 °C", "$4.99", "€5", "(555) 010", ".NET", "-5%", "1. Magic", "#1"):
            with self.subTest(value):
                got = parse(answer(text=value, keywords=(value, "red", "music")))
                self.assertEqual((got.text, got.keywords[0]), (value, value))
        self.assertEqual(parse(answer(keywords=("-", "a", "b", "c"))).keywords, ("a", "b", "c"))


class Markdown(unittest.TestCase):
    def test_an_entry_as_the_spec_shows_it(self):
        entry = Entry("A red drum.", ("drum", "red"), "PEARL EXPORT")
        self.assertEqual(markdown("IMG_0123.HEIC", entry),
                         "## IMG_0123.HEIC\n\nA red drum.\n\nKeywords: drum, red\n\nText: PEARL EXPORT\n")
        self.assertNotIn("Text:", markdown("a.png", Entry("A red drum.", ("drum",), "")))

    def test_hostile_answers_and_names_stay_one_passage_each_under_their_own_heading(self):
        entry = parse(answer(HOSTILE, tuple(HOSTILE[n:n + 40] for n in range(30)), HOSTILE))
        names = ["a.png", "#b.png", "c\n## d\r\u2028e.png", "```f.png", "h #.png"]
        shown = ["a.png", "#b.png", "c ## d e.png", "```f.png", "h #.png"]
        document = "# Pictures in x\n\n" + "\n".join(markdown(name, entry) for name in names)
        passages = list(find_markdown()("out.md", document))
        self.assertEqual(passages.pop(0).place, '"Pictures in x"')  # find's passage for a heading with no text
        self.assertEqual([p.place for p in passages], [f'"{name}"' for name in shown])
        headings = [line for line in document.splitlines() if line.startswith("## ")]
        self.assertEqual(len(headings), len(names))
        for passage in passages:
            self.assertLessEqual(len(passage.text), 600)
            self.assertEqual([line[:6] for line in passage.text.split("\n")[2::2]], ["Keywor", "Text: "])
            self.assertFalse(set("[]<>`*") & set(passage.text))
            self.assertFalse([c for c in passage.text if c != "\n" and unicodedata.category(c)[0] == "C"])

    def test_a_file_name_brings_no_link_or_html(self):
        for name, heading in (("<img src=x>.png", "\\<img src=x>.png"), ("![x](y).png", "![x]\\(y).png"),
                              ("\\<b>.png", "\\\\\\<b>.png"), ("IMG [1] (2).png", "IMG [1] (2).png")):
            self.assertEqual(markdown(name, Entry("A red drum.", ("drum",), "")).splitlines()[0], f"## {heading}")

    def test_the_longest_entry_is_at_most_600_characters(self):
        entry = parse(answer("a b " + "c" * 276, ("d" * 48, "e" * 49, "f" * 49), "t" * 120))
        body = markdown("a.png", entry).split("\n\n", 1)[1]
        self.assertEqual(len(entry.description) + len(", ".join(entry.keywords)) + len(entry.text), 550)
        self.assertLessEqual(len(body), 600)


if __name__ == "__main__":
    unittest.main()
