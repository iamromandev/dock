"""Markdown to plain text."""

import time
import unittest

from text.plain import to_text


class PlainText(unittest.TestCase):
    def test_rules(self):
        for md, want in [
            ("# Title\n**bold** [x](u)", "Title\nbold x"),
            ("## A ##\n__b__ ~~c~~ *d* _e_", "A\nb c d e"),
            ("use `code` here", "use code here"),
            ("![alt text](http://x/y.png) after", "alt text after"),
            ("> quoted\n> > deeper", "quoted\ndeeper"),
            ("- one\n* two\n1. three\n  2) four", "one\ntwo\nthree\nfour"),
            ("snake_case_word and 2*3*4", "snake_case_word and 2*3*4"),
            ("| a | b |\n|---|:-:|\n| 1 | 2 |", "a  b\n1  2"),
            ("<table><tr><td>a</td><td>b</td></tr>\n<tr>\n<td>1</td>\n<td>2 &amp; 3</td>\n</tr></table>",
             "a  b\n1  2 & 3"),
            ("a<br>b <b>c</b>", "a\nb c"),
            ("a\n\n\n\n\nb", "a\n\nb"),
            ("a < b and c > d", "a < b and c > d"),
            ("x < 5 and y > 3", "x < 5 and y > 3"),
            ("<b>x</b> &lt;b&gt; <!-- note -->y", "x <b> y"),
            ("2019) results\n2024. Report", "2019) results\n2024. Report"),
            ("\\*not em\\* and \\# 1\\_2", "*not em* and # 1_2"),
        ]:
            with self.subTest(md):
                self.assertEqual(to_text(md), want)

    def test_hostile_input_is_linear(self):
        for bad in ("<table " * 40000, "*a " * 40000, "_a " * 40000, "[" * 40000, "`" * 40000, "#" + " " * 40000 + "x",
                    ("[" * 1999 + "\n") * 200):
            with self.subTest(bad[:12]):
                start = time.monotonic()
                to_text(bad)
                self.assertLess(time.monotonic() - start, 1)
