"""Tests of the voice-code assignment with invented rows (no text of the game)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import tfa_voices as TV  # noqa: E402


def make(rows):
    d = TV.Data.__new__(TV.Data)
    d.rows = [{"no": i, "scene": s, "idx": "", "addr": "", "speaker": spk, "voice": v, "text": t}
              for i, (s, spk, v, t) in enumerate(rows, 1)]
    d.cast, d.pairs, d.wavs = {}, {}, {}
    return d


class Assign(unittest.TestCase):
    def test_protagonist_forced_and_named_speaker_by_majority(self):
        d = make([("k_a", "太郎", "abc001", "あ。"), ("k_a", "太郎", "", "い。"), ("k_a", "小次郎", "", "う。")])
        d.assign_codes()
        self.assertEqual([r["code"] for r in d.rows], ["abc", "abc", "koj"])

    def test_generic_speaker_takes_the_scene_voice(self):
        d = make([("m_x", "男", "xyz001", "あ。"), ("m_y", "男", "uvw001", "あ。"), ("m_x", "男", "", "い。"), ("m_z", "男", "", "う。")])
        d.assign_codes()
        self.assertEqual(d.rows[2]["code"], "xyz")
        self.assertEqual(d.rows[3]["code"], "")                     # no voiced line of that speaker in the scene: unknown
        self.assertEqual(d.rows[3]["how"], "unknown")

    def test_kind(self):
        self.assertEqual(TV.Data.kind("‥‥‥‥"), "symbol")
        self.assertEqual(TV.Data.kind("！？"), "symbol")
        self.assertEqual(TV.Data.kind("（そうか。）"), "thought")
        self.assertEqual(TV.Data.kind("そうか。"), "speech")

    def test_refuses_to_write_inside_the_repo(self):
        with self.assertRaises(SystemExit):
            TV.write_private(os.path.join(TV._REPO, "tfa_must_not_exist.txt"), "x")


if __name__ == "__main__":
    unittest.main()
