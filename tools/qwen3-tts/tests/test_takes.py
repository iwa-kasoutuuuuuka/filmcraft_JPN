"""Seeds and best-of-N in filmcraft_tts.py, without a model (run: python -m unittest discover -s tests)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import filmcraft_tts as T  # noqa: E402


class Fake:
    """A model whose takes come from a list: (seconds of tone, seconds of silence in the middle)."""

    def __init__(self, shapes, sr=1000):
        self.shapes, self.sr, self.calls = list(shapes), sr, 0

    def generate_custom_voice(self, **_):
        tone, gap = self.shapes[self.calls % len(self.shapes)]
        self.calls += 1
        half = [0.5] * int(tone * self.sr / 2)
        return [half + [0.0] * int(gap * self.sr) + half], self.sr


class Models:
    def __init__(self, m):
        self.m = m

    def get(self, _kind):
        return self.m


class Takes(unittest.TestCase):
    def test_a_runaway_or_a_long_gap_loses(self):
        takes = [{"seconds": 2.0, "silence": 0.1}, {"seconds": 6.0, "silence": 0.1}, {"seconds": 2.1, "silence": 2.0}, {"seconds": 1.9, "silence": 0.2}]
        best = T.score_takes(takes)
        self.assertIn(best, (0, 3))
        self.assertGreater(takes[1]["score"], takes[best]["score"])
        self.assertGreater(takes[2]["score"], takes[best]["score"])

    def test_longest_silence_ignores_the_ends(self):
        sr = 1000
        wav = [0.0] * 500 + [0.5] * 200 + [0.0] * 800 + [0.5] * 200 + [0.0] * 500
        self.assertAlmostEqual(T.longest_silence(wav, sr), 0.8, delta=0.05)
        self.assertEqual(T.longest_silence([0.0] * 100, sr), 0.1)
        self.assertEqual(T.longest_silence([], sr), 0.0)

    def test_bad_seed_and_takes_are_refused(self):
        for bad in ({"seed": -1}, {"seed": "1"}, {"seed": True}, {"takes": 0}, {"takes": T.MAX_TAKES + 1}, {"takes": 2.5}):
            j = {"id": "x", "text": "あ", "out": "x.wav", **bad}
            self.assertIsNotNone(T.check_job(j, 0, "Japanese"), bad)
        j = {"id": "x", "text": "あ", "out": "x.wav", "seed": 7, "takes": 3}
        self.assertIsNone(T.check_job(j, 0, "Japanese"))
        self.assertEqual((j["seed"], j["takes"]), (7, 3))

    def test_one_job_keeps_the_best_take_and_reports_all(self):
        fake = Fake([(2.0, 0.0), (2.0, 1.5), (8.0, 0.0)])
        j = {"id": "l1", "text": "こんにちは", "out": "unused.wav", "seed": 10, "takes": 3}
        self.assertIsNone(T.check_job(j, 0, "Japanese"))
        made = []
        for k in range(j["takes"]):
            T.set_seed(j["seed"] + k)
            wavs, sr = T.synth_once(Models(fake), {}, j, (None, None))
            made.append({"seconds": len(wavs[0]) / sr, "silence": T.longest_silence(wavs[0], sr), "seed": j["seed"] + k})
        best = T.score_takes(made)
        self.assertEqual(made[best]["seed"], 10)
        self.assertEqual(fake.calls, 3)


if __name__ == "__main__":
    unittest.main()
