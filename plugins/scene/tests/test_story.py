"""text.story: Markdown to plain text, and the split into sentences (R4, R6, NFR1)."""

import time
import unittest

from text import story

MD = """---
title: Fox
---
# The Fox

> Fen **lived** at the *edge* of the [wood](http://x.test/a_b).

- Every `night` he hid.
1. <b>Then</b> it rained.
"""


class PlainTest(unittest.TestCase):
    def test_markup_is_reduced_to_text(self):  # bug: markers or urls leak into the narration
        out = story.plain(MD)
        self.assertEqual(
            " ".join(out.split()), "The Fox Fen lived at the edge of the wood. Every night he hid. Then it rained."
        )

    def test_empty_story_is_empty(self):  # bug: markup-only input counts as a story
        self.assertEqual(story.plain("---\na: b\n---\n\n# \n").strip(), "")


class SentencesTest(unittest.TestCase):
    def test_join_reproduces_the_text(self):  # bug: a split drops or alters whitespace (R6)
        for text in (
            "One. Two!  Three?\n\nFour… Five.",
            "No end punctuation",
            '"Hi." He left. (Really.) Done',
            "  leading and trailing  ",
            "A.B. is odd. Mr. Fox met Dr. Owl.\nThen e.g. this.",
            "",
        ):
            self.assertEqual("".join(story.sentences(text)), text)

    def test_abbreviations_do_not_split(self):  # bug: "Mr. Fox" becomes two sentences
        self.assertEqual(len(story.sentences("Mr. Fox met Dr. Owl at St. Paul. They sat.")), 2)

    def test_closing_quotes_stay_with_their_sentence(self):  # bug: a quote mark starts the next sentence
        parts = story.sentences('"Run!" he said. "Why?" she asked.')
        self.assertEqual(parts[0], '"Run!" ')
        self.assertEqual(len(parts), 4)

    def test_no_empty_sentences(self):
        self.assertEqual(story.sentences(""), [])


class SpeedAndShapeTest(unittest.TestCase):
    def fast(self, fn, arg):
        start = time.monotonic()
        fn(arg)
        self.assertLess(time.monotonic() - start, 1.0)

    def test_open_brackets_are_linear(self):  # bug: unbounded LINK scan is quadratic (NFR3)
        self.fast(story.plain, "[" * 30000)

    def test_open_angle_brackets_are_linear(self):  # bug: unbounded HTML_TAG scan is quadratic (NFR3)
        self.fast(story.plain, "<a" * 15000)

    def test_abbreviation_runs_are_linear(self):  # bug: re-splitting the growing segment is quadratic (NFR3)
        self.fast(story.sentences, "a. " * 10000)

    def test_a_rule_is_not_front_matter(self):  # bug: text between two --- rules is lost
        out = story.plain("---\nOnce upon a time.\n---\nThe end.\n")
        self.assertIn("Once upon a time.", out)

    def test_comparison_is_not_a_tag(self):  # bug: "x<y and y>z" loses text
        self.assertEqual(story.plain("if x < y and y > z then"), "if x < y and y > z then")

    def test_curly_closing_quote_ends_a_sentence(self):  # bug: “Hi.” She stays one sentence
        self.assertEqual(story.sentences("“Hi.” She left."), ["“Hi.” ", "She left."])
