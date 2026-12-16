"""Tests for the number + counter readings and the machine-voice recipe (invented text only)."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True

import lo_readings as LR  # noqa: E402


class Numbers(unittest.TestCase):
    def test_kanji_value(self):
        self.assertEqual(LR.kanji_value("二"), 2)
        self.assertEqual(LR.kanji_value("十五"), 15)
        self.assertEqual(LR.kanji_value("三百"), 300)
        self.assertEqual(LR.kanji_value("一万"), 10000)
        self.assertEqual(LR.kanji_value("一九九五"), 1995)
        self.assertEqual(LR.kanji_value("あ"), -1)

    def test_counters(self):
        cases = {(2, "ヶ月"): "にかげつ", (1, "ヶ月"): "いっかげつ", (6, "ヶ月"): "ろっかげつ", (10, "ヶ月"): "じゅっかげつ",
                 (3, "日"): "みっか", (20, "歳"): "はたち", (1995, "年"): "せんきゅうひゃくきゅうじゅうごねん",
                 (4, "時"): "よじ", (12, "時"): "じゅうにじ", (2, "人"): "ふたり", (3, "人"): "さんにん",
                 (1, "階"): "いっかい", (3, "階"): "さんがい", (30, "分"): "さんじゅっぷん", (2, "分"): "にふん",
                 (6, "件"): "ろっけん", (2, "％"): "にぱーせんと", (5, "日間"): "いつかかん", (3, "年前"): "さんねんまえ"}
        for (n, c), want in cases.items():
            self.assertEqual(LR.counter_full(n, c), want, (n, c))

    def test_number_words(self):
        lines = [{"text": "あと３日で二ヶ月になる。", "voiced": False}, {"text": "雄二君と一人で行く。", "voiced": False},
                 {"text": "１日だけ待って。十分だ。", "voiced": True}]
        got = LR.number_words(lines)
        self.assertEqual(got["３日"]["reading"], "みっか")
        self.assertEqual(got["二ヶ月"]["reading"], "にかげつ")
        self.assertNotIn("二君", got)                 # a numeral inside a name is not a number
        self.assertEqual(got["一人"]["reading"], "ひとり")
        self.assertEqual(got["１日"]["confidence"], "低")   # いちにち / ついたち
        self.assertEqual(got["十分"]["confidence"], "低")   # じゅっぷん / じゅうぶん


class Fx(unittest.TestCase):
    def test_recipes_keep_length_and_level(self):
        try:
            import numpy as np  # noqa: F401
            import scipy  # noqa: F401
        except ImportError:
            self.skipTest("numpy/scipy not installed")
        import numpy as np
        import lo_snake_voice as SV
        sr = 24000
        t = np.arange(sr) / sr
        x = 0.3 * np.sin(2 * np.pi * 150 * t)
        for name in SV.FX:
            y = SV.apply_fx(x, sr, name)
            self.assertEqual(len(y), len(x))
            self.assertTrue(np.all(np.isfinite(y)))
            self.assertLess(float(np.max(np.abs(y))), 1.5)
            self.assertTrue(np.allclose(y, SV.apply_fx(x, sr, name)))   # deterministic


if __name__ == "__main__":
    unittest.main()
