"""The screen text and the saved Markdown: the passage as in the file, and nothing in it that acts."""

import re
import unittest

from text import show
from text.passages import Passage

HOSTILE = "![x](http://example.com/p) <img src=y> www.example.com \\[a] &lt; a@b.example MailTo:c"


def outside_fences(document):
    """The lines of `document` that Markdown reads as Markdown."""
    kept, fence = [], ""
    for line in document.split("\n"):
        if fence:
            fence = "" if line.startswith(fence) and not line.strip("`") else fence
        elif line.startswith("```"):
            fence = line[:len(line) - len(line.lstrip("`"))]
        else:
            kept.append(line)
    assert not fence, "a fence is left open"
    return "\n".join(kept)


class ShowTest(unittest.TestCase):
    def test_each_result_has_its_number_file_place_and_indented_text(self):  # AC11
        found = [Passage("m/a.md", '"Decisions"', "Beta ships\n\ton 14 March."), Passage("c.srt", "00:12:41", "audit")]
        self.assertEqual(show.screen(found),
                         '1. m/a.md, "Decisions"\n   Beta ships\n   \ton 14 March.\n\n2. c.srt, 00:12:41\n   audit\n')

    def test_no_control_or_direction_character_reaches_the_screen_or_the_file(self):  # AC18
        bad = "\x1b[31m\x07\x9b\u202e\u2066\u200f\u061c"
        found = [Passage(f"a{bad}\nb.md", f'"h{bad}"', f"red{bad} text")]
        for name, shown in (("screen", show.screen(found)), ("file", show.document(f"q{bad}", found))):
            with self.subTest(name):
                self.assertIn("red[31m text", shown)
                self.assertEqual([c for c in shown if c in bad.replace("[31m", "")], [])
        self.assertTrue(show.screen(found).startswith('1. a[31m b.md, "h[31m"\n'))

    def test_the_saved_file_has_the_marker_the_query_and_the_results(self):  # AC14
        document = show.document("when beta", [Passage("a.md", "line 3", "Beta ships.")])
        self.assertEqual(document.split("\n")[0], show.MARKER)
        for part in ("Query: when beta", "1. a.md, line 3", "```\nBeta ships.\n```"):
            self.assertIn(part, document)
        self.assertIn("No passages match", show.document("q", []))

    def test_links_images_and_html_in_the_saved_file_are_plain_text(self):  # AC18
        document = show.document(f"q\n\n{HOSTILE}", [Passage(f"{HOSTILE}.md", f'"{HOSTILE}"', HOSTILE)])
        self.assertIn(f"```\n{HOSTILE}\n```", document)  # in the fence the passage is as in the file
        live = outside_fences(document.split("\n", 1)[1])  # without the marker, which is a comment
        self.assertEqual(re.findall(r"(?<!\\)(?:\\\\)*([\[\]<&@]|://|www\.|(?i:mailto):)", live), [])
        self.assertIn(r"!\[x\](http\://example.com/p) \<img src=y> www\.example.com \\\[a\] \&lt; a\@b.example MailTo\:c", live)

    def test_the_fence_is_longer_than_any_backticks_in_the_passage(self):  # AC18
        text = "```\n![x](http://e.com)\n````` end"
        document = show.document("q", [Passage("a.md", "line 1", text)])
        self.assertIn(f"``````\n{text}\n``````", document)


if __name__ == "__main__":
    unittest.main()
