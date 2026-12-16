"""Tests for tools/eve_lo/lo_prosody.py on synthetic signals (no game data).

Needs numpy, scipy, librosa (the Qwen3-TTS venv). Run:
    python -m unittest discover -s tools/eve_lo/tests -p "test_lo_prosody*.py"
"""
import math
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
os.environ["CUDA_VISIBLE_DEVICES"] = ""

import numpy as np  # noqa: E402

try:
    import librosa  # noqa: F401,E402
    HAVE = True
except ImportError:  # pragma: no cover
    HAVE = False
import lo_prosody as P  # noqa: E402

SR = P.SR


def tone(f0_of_t, seconds, amp=0.3, harmonics=6):
    """Harmonic tone with an instantaneous F0 given as a function of time (s)."""
    t = np.arange(int(SR * seconds)) / SR
    f = np.array([f0_of_t(x) for x in t])
    ph = 2 * np.pi * np.cumsum(f) / SR
    y = sum((0.6 ** k) * np.sin((k + 1) * ph) for k in range(harmonics))
    return amp * y / np.max(np.abs(y))


def silence(seconds):
    return np.zeros(int(SR * seconds))


@unittest.skipUnless(HAVE, "librosa missing")
class Features(unittest.TestCase):
    def test_steady_pitch(self):
        r = P.analyse(np.concatenate([silence(0.2), tone(lambda t: 220.0, 1.5), silence(0.2)]), 100, 650)
        self.assertAlmostEqual(r["f0_med_hz"], 220.0, delta=4)
        self.assertLess(r["range_st"], 0.5)
        self.assertEqual(r["final_dir"], "flat")
        self.assertGreater(r["voiced_ratio"], 0.9)
        self.assertAlmostEqual(r["lead_s"], 0.2, delta=0.06)
        self.assertEqual(r["pauses"], 0)

    def test_rising_and_falling_end(self):
        up = P.analyse(tone(lambda t: 200.0 if t < 1.0 else 200.0 * 2 ** ((t - 1.0) * 12 / 12), 1.4), 100, 650)
        self.assertEqual(up["final_dir"], "rise")
        self.assertGreater(up["final_delta_st"], P.DIR_ST)
        down = P.analyse(tone(lambda t: 250.0 if t < 1.0 else 250.0 * 2 ** (-(t - 1.0) * 12 / 12), 1.4), 100, 650)
        self.assertEqual(down["final_dir"], "fall")

    def test_range_in_semitones(self):
        # glide over one octave: p10..p90 covers 80 % of it
        r = P.analyse(tone(lambda t: 150.0 * 2 ** (t / 2.0), 2.0), 100, 650)
        self.assertAlmostEqual(r["range_st"], 12 * 0.8, delta=1.0)
        self.assertGreater(r["slope_st_s"], 4.0)

    def test_pause_and_rate(self):
        x = np.concatenate([tone(lambda t: 200.0, 0.8), silence(0.4), tone(lambda t: 200.0, 0.8)])
        r = P.analyse(x, 100, 650, morae=12)
        self.assertEqual(r["pauses"], 1)
        self.assertAlmostEqual(r["pause_s"], 0.4, delta=0.06)
        self.assertAlmostEqual(r["mora_rate"], 12 / r["speech_s"], places=6)
        self.assertGreater(r["artic_rate"], r["mora_rate"])

    def test_energy_dynamics(self):
        flat = P.analyse(tone(lambda t: 200.0, 1.5), 100, 650)
        x = tone(lambda t: 200.0, 1.5)
        x[: len(x) // 2] *= 0.1
        dyn = P.analyse(x, 100, 650)
        self.assertGreater(dyn["dyn_db"], flat["dyn_db"] + 10)

    def test_noise_is_unvoiced_and_flat_spectrum(self):
        rng = np.random.default_rng(0)
        r = P.analyse(0.1 * rng.standard_normal(SR), 100, 650)
        self.assertLess(r["voiced_ratio"], 0.3)
        self.assertGreater(r["flatness"], 0.3)

    def test_pyin_fallback_track(self):
        f0, prob = P.f0_track(tone(lambda t: 180.0, 1.0), 60, 400, method="pyin")
        self.assertEqual(len(f0), 1 + SR // P.HOP)
        self.assertAlmostEqual(float(np.nanmedian(f0)), 180.0, delta=4)

    def test_track_length_matches_frames(self):
        x = tone(lambda t: 300.0, 0.73)
        f0, prob = P.f0_track(x, 100, 650)
        self.assertEqual(len(f0), 1 + len(x) // P.HOP)
        self.assertEqual(len(prob), len(f0))

    def test_too_short_and_silent(self):
        self.assertEqual(P.analyse(np.zeros(100)), {})
        r = P.analyse(np.zeros(SR))
        self.assertNotIn("f0_med_hz", r)

    def test_nan_input_does_not_raise(self):
        x = tone(lambda t: 200.0, 1.0)
        x[100:200] = np.nan
        self.assertIn("f0_med_hz", P.analyse(x, 100, 650))


class Pure(unittest.TestCase):
    def test_octave_guard(self):
        st = np.full(60, 10.0)
        st[30] = 22.0           # octave jump up
        st[40] = -2.0           # octave jump down
        st[50] = 15.0           # 5 st away: kept
        st[5] = np.nan
        g = P.guard_octaves(st)
        self.assertAlmostEqual(g[30], 10.0)
        self.assertAlmostEqual(g[40], 10.0)
        self.assertAlmostEqual(g[50], 15.0)
        self.assertTrue(math.isnan(g[5]))

    def test_octave_guard_short(self):
        g = P.guard_octaves([np.nan, 3.0])
        self.assertEqual(len(g), 2)

    def test_text_type(self):
        self.assertEqual(P.text_type("怒ってます？"), "question")
        self.assertEqual(P.text_type("えっ！？"), "surprise")
        self.assertEqual(P.text_type("もう１２時！　昼じゃないの。"), "exclaim")
        self.assertEqual(P.text_type("すみません……"), "trailing")
        self.assertEqual(P.text_type("（聞き覚えのない声だわ）"), "statement")
        self.assertEqual(P.text_type(""), "other")

    def test_plain_ruby(self):
        self.assertEqual(P.plain("｜二ヶ月《にかげつ》も"), "にかげつも")

    def test_morae(self):
        n, how = P.count_morae("きゃっと")
        if how == "openjtalk":
            self.assertEqual(n, 3)      # キャ ッ ト
        else:
            self.assertEqual(n, 4)
        self.assertEqual(P.count_morae("……")[0], 0)

    def test_nucleus(self):
        self.assertEqual(P.detect_nucleus([5.0, 4.8, 1.0, 0.5])[0], 2)
        self.assertEqual(P.detect_nucleus([3.0, 3.2, 3.0])[0], 0)
        self.assertEqual(P.detect_nucleus([float("nan"), 3.0, 0.0])[0], 2)

    def test_accent_phrases_heiban_label(self):
        try:
            import pyopenjtalk  # noqa: F401
        except ImportError:
            self.skipTest("pyopenjtalk missing")
        aps = P.accent_phrases("ともだちがきた")
        self.assertEqual([(a["moras"], a["type"]) for a in aps][0], (5, 5))   # heiban is written as f2 == f1
        self.assertEqual(aps[1]["type"], 1)
        self.assertEqual(sum(len(a["phonemes"]) for a in aps), 14)

    def test_ctc_align_order(self):
        # 3 targets over 9 frames, each clearly dominant in its own block
        V = 5
        logp = np.full((9, V), -10.0)
        for t, k in enumerate([0, 1, 1, 0, 2, 2, 0, 3, 3]):
            logp[t, k] = 0.0
        spans = P.ctc_align(logp, [1, 2, 3], blank=0)
        self.assertEqual(spans, [(1, 3), (4, 6), (7, 9)])
        self.assertEqual(P.ctc_align(logp[:2], [1, 2, 3]), [])

    def test_describe(self):
        self.assertIn("高めの声", P.describe(np.array([1.2, 0, 0]), ["f0_med_st", "range_st", "mora_rate"]))
        self.assertIn("平均的", P.describe(np.zeros(3), ["f0_med_st", "range_st", "mora_rate"]))


if __name__ == "__main__":
    unittest.main()
