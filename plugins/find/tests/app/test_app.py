"""The rows for the list screen of the cross app, beside what the find command prints."""

import re
import tomllib
from pathlib import Path

from test_find import Base

PLUGIN = Path(__file__).resolve().parents[2]


class Rows(Base):
    def rows(self, result):
        """The rows of the one `rows` message, whose columns must be those that [app] declares."""
        app = tomllib.loads((PLUGIN / "plugin.toml").read_text(encoding="utf-8"))["app"]
        (sent,) = result.rows
        self.assertEqual((sent["id"], sent["columns"]), ("passages", app["tables"]["passages"]))
        return sent["rows"]

    def test_the_rows_are_the_printed_passages_in_their_order(self):  # R30, AC14
        # Bug caught: another order than the printed one, a path the server cannot find, or text that is not one line.
        self.put("a.md", "# Plan\nbeta ships in May\n")
        self.put("sub/b.txt", "a\tbeta\nand " + "x" * 400)
        result = self.find("beta ships")
        rows = self.rows(result)
        printed = [line.split(". ", 1)[1] for line in result.stdout.splitlines() if line[:1].isdigit()]
        self.assertEqual([f"{path}, {place}" for path, place, _ in rows], printed)
        self.assertEqual([path for path, _, _ in rows], ["a.md", "sub/b.txt"])
        self.assertEqual(rows[1][2], ("a beta and " + "x" * 400)[:300])

    def test_a_name_with_a_newline_is_sent_as_it_is(self):
        # Bug caught: the name is flattened to "a b.md", and a click opens the other file of that name.
        self.put("a\nb.md", "beta")
        self.assertEqual([row[0] for row in self.rows(self.find("beta"))], ["a\nb.md"])

    def test_no_passages_give_empty_rows(self):  # AC12
        # Bug caught: nothing is sent, so the screen keeps the passages of the query before.
        self.put("a.md", "beta")
        self.assertEqual(self.rows(self.find("zzz")), [])

    def test_the_search_of_the_screen_runs_and_a_click_opens_the_file_of_the_row(self):  # R30
        # Bug caught: the query goes to another input, or the click opens no column or one that holds no path.
        app = tomllib.loads((PLUGIN / "plugin.toml").read_text(encoding="utf-8"))["app"]
        self.put("sub/a.md", "# Plan\nbeta ships in May\n")
        run = {k: re.sub(r"\{text\}", "beta", v) if isinstance(v, str) else v for k, v in app["search"]["run"].items()}
        (row,) = self.rows(self.find(**run))
        (tab,) = app["tabs"]
        opened = row[app["tables"][tab["table"]].index(tab["click"]["open"])]
        self.assertEqual((self.inn / opened).read_text(), "# Plan\nbeta ships in May\n")
