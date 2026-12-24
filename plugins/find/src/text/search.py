"""The keyword search: an in-memory FTS5 index of the passages and the choice of those shown."""

import os
import re
import sqlite3
import unicodedata

COUNT = 8  # passages shown
PER_FILE = 5  # of one file, while other files can fill the list
MAX_WORDS = 32  # distinct words of one query
TOKENIZER = "porter unicode61 remove_diacritics 2 categories 'L* N* Co M*'"
PATH_SEPARATORS = re.compile(r"[/_.-]")
COMMON = frozenset("""
    a about also am an and any are as at be been being but by can could did do does for from had has have he her
    him his how i if in is it its long many me my no not of on one or our she should so some that the their them
    then there these they this to us use used was we were what when where which who whose why will with would
    you your
    s t ll re ve d m don doesn didn isn aren wasn can won couldn shouldn wouldn hasn haven
""".split())  # noqa: SIM905  (English words that say nothing about what a query is after)


def words(texts):
    """The distinct words of `texts`, split where the tokenizer splits (`\\w` would break words at vowel marks).
    Their case is kept: the tokenizer folds them as it folds the passages, which str.casefold does not."""
    spaced = "".join(c if unicodedata.category(c)[0] in "LNM" or unicodedata.category(c) == "Co" else " "
                     for c in unicodedata.normalize("NFC", " ".join(texts)))
    found = [word for word in spaced.split()  # a mark alone (an emoji's variation selector) is no word
             if any(c.isalnum() or unicodedata.category(c) == "Co" for c in word)]
    return list({word.lower(): word for word in found}.values())


class Index:
    def __init__(self):
        self.passages = []
        self.db = sqlite3.connect(":memory:")
        self.db.execute(f'CREATE VIRTUAL TABLE p USING fts5(place, body, tokenize="{TOKENIZER}")')

    def add(self, passages):
        for passage in passages:
            self.passages.append(passage)
            # of the place only a heading is worth searching: the words of "line 12" or a start time would match
            # by accident
            heading = passage.place if passage.place.startswith('"') else ""
            place = f"{heading} {PATH_SEPARATORS.sub(' ', os.path.splitext(passage.file)[0])}"
            self.db.execute("INSERT INTO p(rowid, place, body) VALUES (?, ?, ?)",
                            (len(self.passages), unicodedata.normalize("NFC", place),
                             unicodedata.normalize("NFC", passage.text)))

    def _scores(self, query):
        asked = words([query])
        wanted = ([word for word in asked if word.lower() not in COMMON] or asked)[:MAX_WORDS]
        if not wanted:
            return {}
        match = " OR ".join(f'"{word}"' for word in wanted)  # quoted: never read as an operator
        rows = self.db.execute("SELECT rowid, bm25(p, 2.0, 1.0) FROM p WHERE p MATCH ?", (match,))
        return {rowid: -score for rowid, score in rows}  # bm25 is smaller for a better match

    def best(self, query, count, per_file=PER_FILE):
        """The best passages for the query, in rank order: at most `count`, the same text only once. One file
        gives at most `per_file` (None: no cap), unless places are left after that: they go to the best of those
        the cap held back."""
        scores = self._scores(query)
        ranked = [self.passages[r - 1] for r in sorted(scores, key=lambda r: (-scores[r], r))]
        chosen, taken, per = [], set(), {}  # chosen: places in `ranked`
        for cap in (per_file, None):
            for rank, passage in enumerate(ranked):
                if len(chosen) == count:
                    break
                key = "".join(passage.text.split()).casefold()
                if key in taken:
                    continue
                if cap is not None and per.get(passage.file, 0) >= cap:
                    continue
                chosen.append(rank)
                taken.add(key)
                per[passage.file] = per.get(passage.file, 0) + 1
        return [ranked[rank] for rank in sorted(chosen)]
