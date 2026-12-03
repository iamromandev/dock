"""scenes.build: the coverage and schema rules (R5-R8, NFR1, NFR2), the document and the prompts (AC3, AC4)."""

import unittest

from scenes import build

SENTENCES = ["Fen hid. ", "It was dark. ", "Owl came. ", "They talked. ", "Dawn broke.\n"]


def answer(ranges=((1, 2), (3, 4), (5, 5)), chars=("Fen",), style="watercolor"):
    return {
        "style": style,
        "characters": [{"name": "Fen", "description": "red fox"}, {"name": "Owl", "description": "grey owl"}],
        "scenes": [
            {"first": a, "last": b, "characters": list(chars), "description": f"scene {i}"}
            for i, (a, b) in enumerate(ranges)
        ],
    }


class ValidateTest(unittest.TestCase):
    def bad(self, a, n=5, count=None):
        with self.assertRaises(build.Invalid):
            build.validate(a, n, count)

    def test_good_answer_passes(self):
        build.validate(answer(), 5, None)

    def test_scene_ends_out_of_order_are_refused(self):  # bug: text skipped or repeated in the narration
        for ranges in (
            [(3, 4), (1, 2), (5, 5)],  # out of order
            [(1, 2), (3, 3), (4, 3), (4, 5)],  # an end that does not move on
            [(1, 5), (5, 5), (5, 5)],  # an early scene runs to the end
            [(1, 0), (1, 3), (4, 5)],  # an end before sentence 1
        ):
            self.bad(answer(ranges))

    def test_small_range_slips_are_repaired_from_the_scene_ends(self):  # bug: a 7b model's off-by-one fails the run
        for ranges in (
            [(1, 2), (4, 4), (5, 5)],  # gap: sentence 3 joins scene 2
            [(1, 3), (3, 4), (5, 5)],  # overlap: scene 2 starts after scene 1
            [(2, 3), (4, 4), (5, 5)],  # does not start at 1
            [(1, 2), (3, 4), (5, 6)],  # runs past the end
            [(1, 2), (3, 3), (5, 4)],  # stops before the end
        ):
            with self.subTest(ranges=ranges):
                a = answer(ranges)
                build.validate(a, 5, None)
                got = [(s["first"], s["last"]) for s in a["scenes"]]
                ends = [b for _, b in ranges[:-1]] + [5]
                self.assertEqual(got, list(zip([1] + [e + 1 for e in ends[:-1]], ends)))
                doc = build.build(a, SENTENCES, "s.md")
                self.assertEqual("".join(s["narration"] + " " for s in doc["scenes"]).split(), "".join(SENTENCES).split())

    def test_scene_count_rules(self):  # bug: --scenes ignored, or the automatic count outside 3-20
        self.bad(answer(), count=2)
        build.validate(answer(), 5, 3)
        self.bad(answer([(1, 5)]))  # 1 scene without --scenes
        build.validate(answer([(1, 1), (2, 2)]), 2, None)  # fewer than 3 sentences
        self.bad(answer([(i, i) for i in range(1, 22)]), n=21)

    def test_unknown_or_duplicate_characters_are_refused(self):  # bug: prompt misses a character description
        self.bad(answer(chars=("Ghost",)))
        a = answer()
        a["characters"].append({"name": "Fen", "description": "again"})
        self.bad(a)

    def test_wrong_shapes_and_empty_or_long_strings_are_refused(self):  # bug: a TypeError instead of a retry
        for a in (None, [], {"style": 1}, answer(style="\x00​ "), answer(style="x" * 301)):
            self.bad(a)
        a = answer()
        a["scenes"][0]["first"] = "1"
        self.bad(a)
        a = answer()
        a["scenes"][0]["first"] = True
        self.bad(a)


class BuildTest(unittest.TestCase):
    def test_narration_is_the_original_sentences(self):  # bug: narration reworded or whitespace lost (R6)
        doc = build.build(answer(), SENTENCES, "fox.md")
        narration = [s["narration"] for s in doc["scenes"]]
        self.assertEqual(narration[0], "Fen hid. It was dark.")
        self.assertEqual(" ".join(narration).split(), "".join(SENTENCES).split())
        self.assertEqual((doc["version"], doc["source"], [s["number"] for s in doc["scenes"]]), (1, "fox.md", [1, 2, 3]))

    def test_image_prompt_has_style_character_descriptions_and_scene(self):  # bug: prompt drops a character
        a = answer(chars=("Owl", "Fen"))
        scene = build.build(a, SENTENCES, "f.md")["scenes"][0]
        self.assertEqual(scene["image_prompt"], "watercolor; Owl: grey owl; Fen: red fox; scene 0")

    def test_story_without_characters_has_only_style_and_description(self):
        a = answer(chars=())
        a["characters"] = []
        scene = build.build(a, SENTENCES, "f.md")["scenes"][0]
        self.assertEqual(scene["image_prompt"], "watercolor; scene 0")

    def test_control_characters_are_removed_from_model_text(self):  # bug: terminal escape from model text
        a = answer(style="wa\x1b[31mter‮color")
        self.assertNotIn("\x1b", build.build(a, SENTENCES, "f.md")["style"])
        self.assertNotIn("‮", build.build(a, SENTENCES, "f.md")["style"])


class SecondsTest(unittest.TestCase):
    def test_seconds_is_words_over_2_5_rounded_up_with_a_floor_of_2(self):  # bug: floor or rounding off
        for text, want in (("one", 2), ("a b c d e", 2), ("a b c d e f", 3), (" ".join(["w"] * 26), 11), ("", 2)):
            self.assertEqual(build.seconds(text), want)


class CleanCategoriesTest(unittest.TestCase):
    def test_line_separators_surrogates_and_private_use_are_dropped(self):  # bug: U+2028 etc. reach the file
        self.assertEqual(build.clean("a b c\ud800de"), "abcde")
