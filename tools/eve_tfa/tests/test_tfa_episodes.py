"""Tests for tfa_episodes.py (invented units; no game data)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import tfa_episodes as E  # noqa: E402


def unit(i, sec, side="k", day=1, run=None, scene="k_01a", interlude=None):
    return {"id": f"s{i}", "sec": sec, "side": side, "day": day, "run": run if run is not None else i,
            "scene": scene, "interlude": interlude}


class Tests(unittest.TestCase):
    def test_line_seconds(self):
        w, m = {}, []
        self.assertAlmostEqual(E.line_seconds({"text": "あいうえお", "id": "a"}, {}, w, m), 1.35)
        self.assertAlmostEqual(E.line_seconds({"text": "x", "spoken": False}, {}, w, m), 1.15)
        self.assertAlmostEqual(E.line_seconds({"video": "a/b.mp4"}, {"b.mp4": 42.0}, w, m), 42.0)
        self.assertAlmostEqual(E.line_seconds({"text": "a", "voiceFile": "nope.wav"}, {}, w, m), 3.2)
        self.assertEqual(m, ["nope.wav"])

    def test_side_change_is_a_cut_and_days_preferred(self):
        units = [unit(i, 300, day=1 + i // 6) for i in range(12)]          # 5 min scenes, 30 min days
        units += [unit(100 + i, 300, side="m", day=1, scene="m_01a", run=100 + i) for i in range(6)]
        cuts = E.partition(units, 27, 24, 30)
        self.assertTrue(any(j == 12 for _, j in cuts))                       # side cut at 12
        self.assertEqual(cuts[0], (0, 6))                                    # day boundary
        self.assertEqual(sum(j - i for i, j in cuts), len(units))

    def test_never_split_inside_interlude_run(self):
        units = [unit(i, 300, run=1) for i in range(5)]
        units += [unit(10 + i, 300, run=2, scene="c_01", interlude=1) for i in range(5)]
        units += [unit(30 + i, 300, run=3, day=2) for i in range(5)]
        cuts = E.partition(units, 27, 24, 30)
        for i, j in cuts:
            self.assertNotIn(i, range(6, 10))


if __name__ == "__main__":
    unittest.main()
