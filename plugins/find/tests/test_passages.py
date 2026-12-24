"""Cutting files into passages: the text is the file's own, and each passage says where it is."""

import time
import tracemalloc
import unittest

from text import passages
from text.passages import LIMIT, Passage

SRT = """1
00:00:01,000 --> 00:00:02,500
Hello there.

2
00:00:02,500 --> 00:00:04,000
Hello there.

3
00:12:41,500 --> 00:12:44,000
the audit is signed off
"""

VTT = """WEBVTT

NOTE not spoken

01:05.000 --> 01:07.000 align:start
<v Anna>we agreed to <c.loud>ship</c>

01:07.000 --> 01:09.000
we agreed to ship in March
"""


class MarkdownTest(unittest.TestCase):
    def test_the_nearest_heading_is_the_place_and_the_text_is_as_in_the_file(self):
        text = "Intro line.\n\n# Plan\n\n## Decisions ##\n\nBeta  goes out\non 14 March.\n\nNot 1 March.\n"
        self.assertEqual(list(passages.markdown("a.md", text)), [
            Passage("a.md", "no heading", "Intro line."),
            Passage("a.md", '"Plan"', "Plan"),  # nothing under it: its own words are the passage
            Passage("a.md", '"Decisions"', "Beta  goes out\non 14 March.\n\nNot 1 March."),
        ])

    def test_a_hash_line_inside_a_code_fence_is_not_a_heading(self):
        text = "# Setup\n\n````sh\n```\n# install it\n\nmake\n````\n\nDone.\n"
        found = list(passages.markdown("a.md", text))
        self.assertEqual([p.place for p in found], ['"Setup"'])
        self.assertIn("# install it", found[0].text)
        self.assertIn("Done.", found[0].text)


    def test_a_heading_with_nothing_under_it_is_a_passage_of_its_own(self):
        self.assertEqual(list(passages.markdown("a.md", "# Plan\n\n## Costs\nrent\n\n# Open points\n---\n")), [
            Passage("a.md", '"Plan"', "Plan"),
            Passage("a.md", '"Costs"', "rent"),
            Passage("a.md", '"Open points"', "Open points"),
        ])
        self.assertEqual(list(passages.sections("w.docx", [("Plan", ""), ("Costs", "rent")])),
                         [Passage("w.docx", '"Plan"', "Plan"), Passage("w.docx", '"Costs"', "rent")])


    def test_closing_hashes_are_dropped_only_after_a_space(self):
        for line, title in (("# a ##", "a"), ("# a#", "a#"), ("## C# tips", "C# tips"), ("# ##", "no heading"),
                            ("#  a  # #", "a  #")):
            with self.subTest(line):
                place = next(passages.markdown("a.md", f"{line}\ntext")).place
                self.assertEqual(place.strip('"'), title)

    def test_a_long_heading_is_cut_as_a_place_and_whole_as_its_own_passage(self):
        long = "word " * 400 + "end"
        under = list(passages.sections("w.docx", [(long, "rent")]))
        self.assertEqual((len(under[0].place), under[0].place[-2:]), (202, '…"'))
        self.assertEqual(under[0].text, "rent")
        self.assertEqual(" ".join(p.text for p in under[1:]), long)  # else the words past the cut are lost
        alone = list(passages.markdown("a.md", f"# {long}\n"))
        self.assertEqual(" ".join(p.text for p in alone), long)
        self.assertTrue(all(len(p.text) <= LIMIT and len(p.place) <= 202 for p in alone))


class HostileTest(unittest.TestCase):
    """Text made to be slow or large to cut. The time bounds are many times what a linear reader needs."""

    def test_lines_that_backtrack_are_read_in_linear_time(self):
        rolling = " ".join(["a"] * 80_000)
        for name, read, text in (
                ("heading", passages.markdown, "# a" + " " * 40_000 + "b\n"),
                ("start time", lambda s, t: list(passages.subtitles(s, t, False)), "1" * 40_000 + " --> x\nbeta\n"),
                ("vtt tag", lambda s, t: list(passages.subtitles(s, t, True)), "00:01.000 --> 00:02.000\n" + "<c " * 20_000),
                ("overlap", lambda s, t: list(passages.subtitles(s, t, False)),
                 f"00:00:01,000 --> x\n{rolling} x\n\n00:00:03,000 --> x\n{rolling} y\n")):
            with self.subTest(name):
                started = time.monotonic()
                list(read("a", text))
                self.assertLess(time.monotonic() - started, 3)

    def test_an_hour_of_thousands_of_digits_is_no_error(self):
        found = list(passages.subtitles("c.srt", "1" * 5000 + ":00:00,000 --> 00:00:01,000\nbeta\n", False))
        self.assertEqual([p.text for p in found], ["beta"])

    def test_a_long_paragraph_of_short_lines_needs_little_memory_beside_its_passages(self):
        text = "ab\n" * 300_000
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        list(passages.plain("n.txt", text))
        self.assertLess(tracemalloc.get_traced_memory()[1], 8_000_000)


class PlainTest(unittest.TestCase):
    def test_paragraphs_are_joined_up_to_the_limit_and_give_their_first_line(self):
        a, b, c = "a" * 250, "b" * 250, "c" * 250
        self.assertEqual(list(passages.plain("n.txt", f"\n{a}\n\n{b}\n\n\n{c}\n")), [
            Passage("n.txt", "line 2", f"{a}\n\n{b}"),
            Passage("n.txt", "line 7", c),
        ])

    def test_a_long_paragraph_is_cut_at_a_line_or_sentence_end(self):
        for end in ("\n", ". "):
            with self.subTest(end=end):
                sentence = "word " * 30 + "end"
                text = end.join([sentence] * 20)
                found = list(passages.plain("n.txt", text))
                self.assertGreater(len(found), 1)
                for p in found:
                    self.assertLessEqual(len(p.text), LIMIT)
                    self.assertIn(p.text, text)
                    self.assertTrue(p.text.startswith("word"), p.text[:20])
                    self.assertTrue(p.text.rstrip(".").endswith("end"), p.text[-20:])

    def test_text_without_a_letter_or_digit_is_dropped(self):
        self.assertEqual(list(passages.plain("n.txt", "--- ***\n\n...\n")), [])

    def test_decode_drops_the_bom_and_normalises_newlines(self):
        self.assertEqual(passages.decode(b"\xef\xbb\xbfa\r\nb\rc"), "a\nb\nc")


class SubtitlesTest(unittest.TestCase):
    def test_srt_cues_are_joined_once_and_give_the_first_start_time(self):
        self.assertEqual(list(passages.subtitles("c.srt", SRT, False)),
                         [Passage("c.srt", "00:00:01", "Hello there. the audit is signed off")])

    def test_vtt_drops_tags_and_rolling_repeats(self):
        self.assertEqual(list(passages.subtitles("d.vtt", VTT, True)),
                         [Passage("d.vtt", "00:01:05", "we agreed to ship in March")])

    def test_a_new_passage_starts_at_its_own_cue_time(self):
        cues = "".join(f"00:{i:02}:00,000 --> 00:{i:02}:05,000\n{chr(97 + i) * 400}\n\n" for i in range(3))
        self.assertEqual([p.place for p in list(passages.subtitles("c.srt", cues, False))],
                         ["00:00:00", "00:01:00", "00:02:00"])


class PagesAndSectionsTest(unittest.TestCase):
    def test_pages_are_counted_from_one_and_kept_apart(self):
        self.assertEqual(list(passages.pages("r.pdf", ["first", "", "third"])),
                         [Passage("r.pdf", "page 1", "first"), Passage("r.pdf", "page 3", "third")])

    def test_sections_join_under_one_heading(self):
        sections = [("", "before"), ("Costs", "rent"), ("Costs", "power")]
        self.assertEqual(list(passages.sections("w.docx", sections)),
                         [Passage("w.docx", "no heading", "before"), Passage("w.docx", '"Costs"', "rent\n\npower")])


if __name__ == "__main__":
    unittest.main()
