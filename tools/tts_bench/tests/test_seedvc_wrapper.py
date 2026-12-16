"""Tests for the Seed-VC wrapper's ffmpeg lookup (no models, no GPU)."""
import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("seedvc_tts", os.path.join(os.path.dirname(HERE), "wrappers", "seedvc_tts.py"))
W = importlib.util.module_from_spec(spec)
spec.loader.exec_module(W)


class FfmpegLookup(unittest.TestCase):
    def setUp(self):
        self.saved = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)

    def test_finds_candidate_and_prepends_to_process_path_only(self):
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "ffmpeg.exe")
            open(exe, "w").close()
            os.environ["PATH"] = os.path.join(d, "nowhere")  # nothing on PATH
            self.assertIsNone(W.find_ffmpeg([os.path.join(d, "missing.exe")]))
            self.assertEqual(W.find_ffmpeg([exe]), d)
            self.assertEqual(W.ensure_ffmpeg_on_path([exe]), d)
            self.assertTrue(os.environ["PATH"].startswith(d + os.pathsep))

    def test_none_when_nothing_found(self):
        os.environ["PATH"] = ""
        self.assertIsNone(W.ensure_ffmpeg_on_path([]))


if __name__ == "__main__":
    unittest.main()
