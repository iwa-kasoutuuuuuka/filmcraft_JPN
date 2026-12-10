import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import apply_readings as ar  # noqa: E402


def E(s, r, c=""):
    return {"surface": s, "reading": r, "context": c}


class T(unittest.TestCase):
    def test_plain_and_longest_first(self):
        t, n = ar.wrap("今日中に行く", [E("今日", "きょう"), E("今日中", "きょうじゅう")])
        self.assertEqual((t, n), ("｜今日中《きょうじゅう》に行く", 1))

    def test_no_match_inside_compound(self):
        t, n = ar.wrap("他国の人", [E("他", "ほか")])
        self.assertEqual(n, 0)
        t, n = ar.wrap("他の人", [E("他", "ほか")])
        self.assertEqual(n, 1)

    def test_context(self):
        e = [E("上手", "かみて", "前:舞台"), E("上手", "うわて", "前:一枚")]
        t, n = ar.wrap("舞台上手から、一枚上手だ", e)
        self.assertEqual(t, "舞台｜上手《かみて》から、一枚｜上手《うわて》だ")
        self.assertEqual(ar.wrap("上手に", e)[1], 0)

    def test_fullwidth_matches_ascii(self):
        t, n = ar.wrap("ＶＩＰが来た", [E("VIP", "ブイアイピー")])
        self.assertEqual(t, "｜ＶＩＰ《ブイアイピー》が来た")
        self.assertEqual(ar.wrap("ＶＩＰＡＢ", [E("VIP", "ブイアイピー")])[1], 0)

    def test_existing_ruby_untouched_and_recorded_skipped(self):
        t, n = ar.wrap("｜孔《こう》と孔", [E("孔", "こう")])
        self.assertEqual((t, n), ("｜孔《こう》と｜孔《こう》", 1))
        sc = {"scenes": [{"lines": [{"text": "孔だ", "voiceFile": "a.wav"}, {"text": "孔だ"}]}]}
        self.assertEqual(ar.process(sc, [E("孔", "こう")]), 1)
        self.assertNotIn("reading", sc["scenes"][0]["lines"][0])

    def test_skips_kana_and_same(self):
        self.assertEqual(ar.entries_from(None, "", {"グレン": "グレン", "孔": "こう", "あかね": "アカネ"}).__len__(), 1)


if __name__ == "__main__":
    unittest.main()
