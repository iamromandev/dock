"""Ranking passages by the query's words."""

import unicodedata
import unittest

from text.passages import Passage
from text.search import Index


def best(passages, query, count=8, **cap):
    index = Index()
    index.add(passages)
    return index.best(query, count, **cap)


def one(text, file="a.md", place="no heading"):
    return Passage(file, place, text)


class SearchTest(unittest.TestCase):
    def test_case_and_accents_are_ignored_and_the_passage_is_unchanged(self):  # AC2
        found = one(unicodedata.normalize("NFD", "The café opens."))
        self.assertEqual(best([one("Nothing here."), found], "CAFE"), [found])

    def test_words_match_their_stems(self):  # AC2
        self.assertEqual(len(best([one("We are shipping it.")], "ship")), 1)

    def test_words_with_vowel_marks_match_whole(self):
        word = "বাংলা"  # Bengali: letters and combining marks
        self.assertEqual(best([one("ব ল"), one(f"{word} ভাষা")], word), [one(f"{word} ভাষা")])

    def test_a_query_word_is_folded_as_the_index_folds_it(self):
        passage = one("Die Straße ist zu.")  # the index keeps ß, which str.casefold would turn into ss
        self.assertEqual(best([passage], "Straße"), [passage])

    def test_a_word_in_the_heading_weighs_more_than_one_in_the_text(self):
        body = one("budget and other words here", "a.md", '"Misc"')
        head = one("some other words here now", "b.md", '"Budget"')
        self.assertEqual(best([body, head], "budget"), [head, body])

    def test_a_word_of_the_files_path_ranks_its_passages_first(self):  # AC2
        other = one("the launch moved to May", "a.md")
        named = one("the launch moved to May", "plans/q3_beta-notes.md")
        # the same text is shown once, from the better of the two
        self.assertEqual(best([other, named], "launch beta"), [named])

    def test_the_file_extension_is_not_searched(self):
        self.assertEqual(best([one("Nothing about it.", "notes/a.md")], "md"), [])

    def test_the_fragments_of_contractions_are_not_searched(self):  # AC3
        fragments = one("It's what we'll say: don't, can't, won't, isn't, they've, you're, I'd, I'm.")
        audit = one("The audit is signed.")
        self.assertEqual(best([fragments, audit], "what's the audit we'll don't isn't can't"), [audit])

    def test_common_words_do_not_rank_passages(self):  # AC3
        filler = one("How does the thing do how it does, and how the rest does the same.")
        audit = one("The audit is checked by two people before the release goes out to anyone at all.")
        self.assertEqual(best([filler, audit], "How does the audit work?"), [audit])

    def test_a_query_of_common_words_only_still_matches_them(self):  # AC3
        passage = one("This is how the thing is done.")
        self.assertEqual(best([passage], "how does the"), [passage])

    def test_one_long_file_does_not_crowd_out_another(self):  # AC4
        many = [one(f"beta ships {i}", "long.md") for i in range(20)]
        other = one("beta is mentioned here among a lot of other words", "short.md")
        # the other file ranks below all of them: it gets its place, and the rest is filled back up, in rank order
        self.assertEqual(best([*many, other], "beta ships"), [*many[:7], other])

    def test_the_cap_holds_five_of_one_file_when_others_can_fill_the_list(self):  # AC4
        many = [one(f"beta ships {i}", "long.md") for i in range(20)]
        others = [one(f"beta is mentioned in file number {i} among other words", f"{i}.md") for i in range(3)]
        self.assertEqual(best([*many, *others], "beta ships"), [*many[:5], *others])

    def test_the_cap_stays_five_when_more_than_eight_are_asked_for(self):
        many = [one(f"beta ships {i}", "long.md") for i in range(20)]
        others = [one(f"beta is mentioned in file number {i} among other words", f"{i}.md") for i in range(15)]
        self.assertEqual(best([*many, *others], "beta ships", 20), [*many[:5], *others])

    def test_without_a_per_file_cap_the_count_is_taken_from_one_file(self):
        many = [one(f"beta ships {i}", "long.md") for i in range(20)]
        other = one("beta is mentioned here among a lot of other words", "short.md")
        self.assertEqual(best([*many, other], "beta ships", 3, per_file=None), many[:3])

    def test_a_repeated_passage_is_taken_once_from_the_first_file(self):  # AC4
        copies = [one("Beta  ships\nsoon.", "a.md"), one("beta ships soon.", "b.md")]
        self.assertEqual(best(copies, "beta"), [copies[0]])

    def test_quotes_and_query_operators_are_plain_words(self):
        passage = one("Terms and conditions.")
        self.assertEqual(best([passage], 'terms AND * " NEAR( - ^'), [passage])
        self.assertEqual(best([passage], '"*" ( )'), [])
        self.assertEqual(best([passage], 'NOT "AND" OR'), [passage])
        selector = one("A sign \u2764\ufe0f here.")  # U+FE0F is a mark, not a word
        self.assertEqual(best([selector], "gamma \u2764\ufe0f"), [])


if __name__ == "__main__":
    unittest.main()
