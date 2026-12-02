"""Tests of the synthesis-text rules with invented words (no text of the game)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import tfa_readings as TRD  # noqa: E402

W = TRD.Words({
    "山田": {"reading": "やまだ", "kind": "person"},
    "鈴木商事": {"reading": "すずきしょうじ", "kind": "org"},
    "ＸＹＺ": {"reading": "えっくすわいぜっと", "kind": "acronym"},
    "解る": {"reading": "わかる", "kind": "general"},
})


def synth(t):
    return TRD.prepare(t, W)["synth"]


class Rules(unittest.TestCase):
    def test_symbol_only_not_synthesized(self):
        for t in ("‥‥‥‥‥‥", "……", "！？", "──", ""):
            self.assertIsNone(synth(t), t)

    def test_leading_dash_and_dots_dropped(self):
        self.assertEqual(synth("――行くぞ。"), "行くぞ。")
        self.assertEqual(synth("‥‥‥そうか。"), "そうか。")
        self.assertEqual(synth("行くぞ――"), "行くぞ")

    def test_thought_brackets_dropped(self):
        self.assertEqual(synth("（行くか。）"), "行くか。")

    def test_tilde_and_dash(self):
        self.assertEqual(synth("う～ん"), "うーん")
        self.assertEqual(synth("ガク──────。"), "ガクーー。")
        self.assertTrue(synth("２００～３００万").startswith("200から"))

    def test_ellipsis_capped(self):
        self.assertEqual(synth("あ‥‥‥‥‥‥い"), "あ………い")

    def test_spaces(self):
        self.assertEqual(synth("行く 山田 ？ えっ"), "行く｜山田《ヤマダ》？えっ")

    def test_dictionary_word_whole_and_guard(self):
        self.assertEqual(synth("山田が来た"), "｜山田《ヤマダ》が来た")
        self.assertEqual(synth("大山田原"), "大山田原")                 # inside a kanji compound: left alone
        self.assertEqual(synth("鈴木商事へ"), "｜鈴木商事《スズキショウジ》へ")
        self.assertEqual(synth("解るか"), "｜解る《わかる》か")

    def test_letters(self):
        self.assertEqual(synth("ＸＹＺだ"), "｜ＸＹＺ《えっくすわいぜっと》だ")
        self.assertIn("えー", synth("ＡＢ"))

    def test_counters(self):
        self.assertEqual(synth("３階"), "｜３階《さんがい》")
        self.assertEqual(synth("２４時間"), "｜２４時間《にじゅうよじかん》")
        self.assertEqual(synth("１週間"), "｜１週間《いっしゅうかん》")
        self.assertEqual(synth("４、５台"), "｜４、５台《よんごだい》")
        self.assertEqual(synth("６０年代"), "｜６０年代《ろくじゅうねんだい》")
        self.assertEqual(synth("８㎝"), "8センチ")

    def test_english_left_alone(self):
        p = TRD.prepare("Good morning. How are you ?", W)
        self.assertEqual(p["kind"], "english")

    def test_hostile_input(self):
        self.assertIsNone(TRD.prepare(None, W)["synth"])
        self.assertIsNotNone(TRD.prepare("あ" * 100000, W)["synth"])


if __name__ == "__main__":
    unittest.main()
