"""Tests for tools/eve_tfa/tfa_vc_batch.py, tfa_vc_qa.py, tfa_vc_series.py and the VOICEVOX wrapper's queryParams
(invented data; no game data, no GPU, no engines).

Run:  python -m unittest discover -s tools/eve_tfa/tests -p "test_tfa_vc*.py"
"""
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import tfa_vc_batch as B  # noqa: E402
import tfa_vc_qa as Q  # noqa: E402
import tfa_vc_series as S  # noqa: E402


def load_voicevox_wrapper():
    p = os.path.join(HERE, "..", "..", "tts_bench", "wrappers", "voicevox_tts.py")
    spec = importlib.util.spec_from_file_location("voicevox_tts_under_test", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Profile(unittest.TestCase):
    def test_merge_is_one_level_deep_and_does_not_change_the_default(self):
        before = repr(B.DEFAULT_PROFILE)
        p = B.merge_profile(B.DEFAULT_PROFILE, {"seedvc": {"steps": 50}, "retry": []})
        self.assertEqual(p["seedvc"]["steps"], 50)
        self.assertEqual(p["seedvc"]["cfg"], B.DEFAULT_PROFILE["seedvc"]["cfg"])
        self.assertEqual(p["retry"], [])
        self.assertEqual(repr(B.DEFAULT_PROFILE), before)

    def test_emotion_style_only_for_listed_voices_and_labels(self):
        prof = B.merge_profile(B.DEFAULT_PROFILE, {})
        angry = {"id": "a", "text": "ふざけるな！！"}
        calm = {"id": "b", "text": "そうか。"}
        self.assertEqual(B.emotion_style(angry, "玄野武宏/ノーマル", prof), "玄野武宏/ツンギレ")
        self.assertEqual(B.emotion_style(calm, "玄野武宏/ノーマル", prof), "玄野武宏/ノーマル")
        self.assertEqual(B.emotion_style(angry, "青山龍星/ノーマル", prof), "青山龍星/ノーマル")  # not in styleVoices
        off = B.merge_profile(prof, {"voicevox": {"emotion": False}})
        self.assertEqual(B.emotion_style(angry, "玄野武宏/ノーマル", off), "玄野武宏/ノーマル")


class Gate(unittest.TestCase):
    QA = {"minSpk": 0.56, "minCorr": 0.2}

    def test_flags(self):
        self.assertEqual(B.qa_flags({"spk": 0.8, "corrSrc": 0.7}, self.QA), [])
        self.assertEqual(B.qa_flags({"spk": 0.8, "corrSrc": None}, self.QA), [])  # too flat to correlate: not a failure
        self.assertEqual(len(B.qa_flags({"spk": 0.4, "corrSrc": 0.7}, self.QA)), 1)
        self.assertEqual(len(B.qa_flags({"spk": 0.4, "corrSrc": -0.3}, self.QA)), 2)
        self.assertTrue(B.qa_flags(None, self.QA))
        self.assertTrue(B.qa_flags({"error": "unreadable"}, self.QA))

    def test_score_prefers_the_closer_and_the_straighter_attempt(self):
        self.assertGreater(B.qa_score({"spk": 0.8, "corrSrc": 0.5}), B.qa_score({"spk": 0.8, "corrSrc": -0.1}))
        self.assertGreater(B.qa_score({"spk": 0.8}), B.qa_score({"spk": 0.6}))
        self.assertLess(B.qa_score({"error": "x"}), B.qa_score({"spk": 0.0}))
        self.assertLess(B.qa_score(None), B.qa_score({"spk": 0.0}))


class Contour(unittest.TestCase):
    def test_corr(self):
        import numpy as np
        up = np.linspace(0, 6, 40)
        self.assertAlmostEqual(Q.corr(up, np.linspace(1, 9, 77)), 1.0, places=3)
        self.assertAlmostEqual(Q.corr(up, up[::-1].copy()), -1.0, places=3)
        self.assertIsNone(Q.corr(up, np.zeros(30)))  # a flat contour has no correlation
        self.assertIsNone(Q.corr(None, up))


class Series(unittest.TestCase):
    def test_episode_spec(self):
        self.assertEqual(S.parse_eps("1-3,5"), [1, 2, 3, 5])
        self.assertEqual(S.parse_eps("0,200,x,4-2"), [])  # out of range, not a number, reversed: nothing
        self.assertEqual(S.parse_eps(""), [])

    def test_voice_map_skips_children_and_picks_voices(self):
        run = {"voices": {"pick": {"kojiro": {"refAudio": "k.wav", "refText": "t"},
                                   "marina": {"refAudio": "m.wav", "refText": "t"},
                                   "honbucho": {"refAudio": "h.wav", "refText": "t"},
                                   "takashi": {"refAudio": "t.wav", "refText": "t"}}},
               "screen": {"speaker_abbr": {"kojiro": "koj", "marina": "mar", "honbucho": "hon", "takashi": "kai"}}}
        m = S.voice_map(run)
        self.assertNotIn("takashi", m)
        self.assertEqual(m["marina"]["voicevox"], S.V_FEMALE)
        self.assertEqual(m["honbucho"]["voicevox"], S.V_DEEP)
        self.assertEqual(m["kojiro"]["voicevox"], S.V_MALE)

    def test_inject_leaves_flagged_and_missing_lines_to_the_runner(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "final"))
            for n in ("a", "c"):
                open(os.path.join(d, "final", n + ".wav"), "wb").close()
            script = {"scenes": [{"lines": [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "z"}]}]}
            man = {"qaFlagged": ["c"], "failed": [],
                   "lines": {"a": {"finalFile": "final/a.wav"}, "b": {"finalFile": "final/b.wav"},
                             "c": {"finalFile": "final/c.wav"}}}
            out, n_set, n_left = S.inject(script, man, d)
            ids = {l["id"]: l.get("voiceFile") for l in out["scenes"][0]["lines"]}
            self.assertTrue(ids["a"].endswith("final/a.wav"))
            self.assertIsNone(ids["b"])  # no file
            self.assertIsNone(ids["c"])  # failed the gate: the runner synthesizes it
            self.assertIsNone(ids["z"])
            self.assertEqual((n_set, n_left), (1, 2))


class VoicevoxQueryParams(unittest.TestCase):
    def test_check_job(self):
        W = load_voicevox_wrapper()
        ok = {"id": "x", "text": "こんにちは", "out": "o.wav"}
        self.assertIsNone(W.check_job(dict(ok, queryParams={"intonationScale": 1.5, "pauseLengthScale": 1.2}), 0))
        for bad in ({"intonationScale": 9}, {"unknown": 1}, {"speedScale": "fast"}, {"speedScale": True}, [1]):
            self.assertIn("error", W.check_job(dict(ok, queryParams=bad), 0))


if __name__ == "__main__":
    unittest.main()
