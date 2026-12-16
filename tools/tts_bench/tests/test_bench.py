"""Tests for tts_bench (no models, no GPU). Run:

    py -3.10 -X utf8 -m unittest discover -s E:/Zfilmcraft_JPN/tools/tts_bench/tests -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
sys.path.insert(0, BENCH)

import bench  # noqa: E402
from benchlib import engines as E  # noqa: E402
from benchlib import kana, pages, report, runner  # noqa: E402
from benchlib import refs as R  # noqa: E402
from benchlib import restrict as RS  # noqa: E402
from benchlib import score as S  # noqa: E402
from benchlib import suites as SU  # noqa: E402
from tts_readings import norm_tokens  # noqa: E402  (score.py put tools/eve_burst on the path)

runner.NVSMI = "none"  # never touch a real GPU in tests
FAKE = os.path.join(HERE, "fake_engine.py")


def ph(s):
    return norm_tokens(kana.phonemes(s)[0])[0]


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tts_bench_テスト_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name, data, raw=False):
        p = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if isinstance(data, bytes):
            with open(p, "wb") as f:
                f.write(data)
        else:
            with open(p, "w", encoding="utf-8") as f:
                f.write(data if raw else json.dumps(data, ensure_ascii=False))
        return p


# ---------------------------------------------------------------- kana

class KanaTest(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(kana.phonemes("こんにちは")[0], ["k", "o", "N", "n", "i", "ch", "i", "h", "a"])
        self.assertEqual(kana.phonemes("がっこう")[0], ["g", "a", "cl", "k", "o", "u"])

    def test_small_kana(self):
        self.assertEqual(kana.phonemes("きゃ")[0], ["ky", "a"])
        self.assertEqual(kana.phonemes("ティー")[0], ["t", "i", "i"])
        self.assertEqual(kana.phonemes("ふぁいる")[0], ["f", "a", "i", "r", "u"])
        self.assertEqual(kana.phonemes("じゅっぽん")[0], ["j", "u", "cl", "p", "o", "N"])
        self.assertEqual(kana.phonemes("ウィ")[0], ["w", "i"])
        self.assertEqual(kana.phonemes("ァ")[0], ["a"])  # a small kana on its own

    def test_long_vowels_fold_alike(self):
        self.assertEqual(ph("とうきょう"), ph("トーキョー"))
        self.assertEqual(ph("せんせい"), ph("センセー"))
        self.assertNotEqual(ph("おばさん"), ph("おばあさん"))

    def test_halfwidth_and_marks(self):
        self.assertEqual(kana.phonemes("ｶﾞｯｺｳ")[0], kana.phonemes("ガッコウ")[0])
        self.assertEqual(kana.phonemes("あ、い。う？")[0], ["a", "i", "u"])

    def test_unknown_characters(self):
        _, _, bad = kana.phonemes("きょうは晴れ")
        self.assertEqual(bad, ["晴"])
        self.assertFalse(kana.is_kana_reading("ABC"))
        self.assertFalse(kana.is_kana_reading(""))
        self.assertFalse(kana.is_kana_reading(None))

    def test_morae(self):
        self.assertEqual(kana.morae("きゃっと"), 3)
        self.assertEqual(kana.morae("とうきょう"), 4)
        self.assertEqual(kana.morae("ラーメン"), 4)

    def test_find_words(self):
        r = "はしの はしで、おとした はしを"
        spans = kana.find_words(r, ["はし", "はし", "はし", "ない"])
        self.assertEqual([r[a:b] for a, b in spans[:3]], ["はし", "はし", "はし"])
        self.assertEqual(len({s for s in spans[:3]}), 3)
        self.assertIsNone(spans[3])
        self.assertEqual(kana.find_words("あい う", ["いう"]), [(1, 4)])  # across a space


# ---------------------------------------------------------------- suites

class SuiteTest(Tmp):
    def test_repo_suites_are_clean(self):
        total = 0
        for n in SU.suite_names():
            s = SU.load(n)
            self.assertEqual(s["problems"], [], n)
            total += len(s["lines"])
            for l in s["lines"]:
                self.assertTrue(kana.is_kana_reading(l["reading"]), l["id"])
        self.assertGreaterEqual(total, 60)
        self.assertLessEqual(total, 90)
        self.assertEqual({"readings", "prosody", "acting", "narration", "smoke"} - set(SU.suite_names()), set())

    def test_categories_present(self):
        cats = {l["category"] for n in SU.suite_names() for l in SU.load(n)["lines"]}
        for c in ("homograph", "onyomi", "kunyomi", "name", "number", "latin", "accent-compound", "accent-pair", "question",
                  "contrast", "list", "pause", "long", "anger", "surprise", "quiet", "tease", "plead", "nonverbal", "trailing", "shout", "whisper", "narration"):
            self.assertIn(c, cats)
        long = [l for l in SU.load("prosody")["lines"] if l["category"] == "long"]
        self.assertEqual(len(long), 3)
        self.assertTrue(all(l["instruct"] for l in SU.load("acting")["lines"]))

    def test_private_lines20_shape(self):
        p = self.write("lines20.json", [{"id": "s0001-001", "gold": "テスト用の文です。", "flagged": ["文"],
                                         "variants": {"raw": "テスト用の文です。", "kana": "てすとようのぶんです"}},
                                        {"id": "bad"}, "not a dict"])
        s = SU.load(p)
        self.assertEqual(len(s["lines"]), 1)
        l = s["lines"][0]
        self.assertEqual(l["readingSource"], "parser")
        self.assertEqual(l["text"], "テスト用の文です。")
        self.assertEqual(l["words"][0]["surface"], "文")
        self.assertTrue(s["private"])

    def test_bad_suites(self):
        with self.assertRaises(SU.SuiteError):
            SU.load(os.path.join(self.tmp, "missing.json"))
        with self.assertRaises(SU.SuiteError):
            SU.load(self.write("broken.json", "{not json", raw=True))
        with self.assertRaises(SU.SuiteError):
            SU.load(self.write("shape.json", {"lines": "no"}))
        p = self.write("probs.json", {"suite": "t", "lines": [
            {"id": "a", "category": "x", "text": "雨が降る。", "reading": "あめが 降る", "words": [{"surface": "雨", "reading": "あめ"}]},
            {"id": "a", "category": "x", "text": "二つ目。", "reading": "ふたつめ"},
            {"id": "b c", "text": "x", "reading": "え"},
            {"id": "c", "text": "   ", "reading": "え"},
            {"id": "d", "text": "風が吹く。", "reading": "かぜが ふく", "words": [{"surface": "風", "reading": "かざ"}, {"surface": "雪", "reading": "かぜ"}]},
            7]})
        s = SU.load(p)
        self.assertEqual([l["id"] for l in s["lines"]], ["a", "d"])
        text = "\n".join(s["problems"])
        self.assertIn("not kana", text)
        self.assertIn("duplicate", text)
        self.assertIn("bad id", text)
        self.assertIn("empty text", text)
        self.assertIn("not found in the reading", text)
        self.assertIn("not in the text", text)


# ---------------------------------------------------------------- engines

def desc(**kw):
    d = {"name": "fake", "title": "Fake", "python": sys.executable, "script": FAKE, "cwd": HERE, "env": {"FAKE_ENV": "1"},
         "capabilities": {"clone": True, "presets": ["Anna"], "design": False, "instruct": True}}
    d.update(kw)
    return d


class EngineTest(Tmp):
    def test_good(self):
        d = E.check(desc())
        self.assertEqual(d["name"], "fake")
        self.assertEqual(E.missing_files(d), [])

    def test_bad(self):
        for bad in (None, [], {"name": "Bad Name", "python": "x", "script": "y"}, desc(python=None), desc(env={"A": 1}),
                    desc(capabilities={"presets": "Anna"}), desc(args="--x"), desc(name="../x")):
            with self.assertRaises(E.DescriptorError):
                E.check(bad)

    def test_load_all_skips_bad(self):
        d = os.path.join(self.tmp, "engines")
        self.write("engines/a.json", desc(name="a"))
        self.write("engines/b.json", "{broken", raw=True)
        self.write("engines/c.json", {"name": "c"})
        self.write("engines/terms.json", {"speakers": []})
        self.write("engines/d.json", desc(name="a"))
        got, probs = E.load_all(d)
        self.assertEqual([x["name"] for x in got], ["a"])
        self.assertEqual(len(probs), 4)
        self.assertTrue(any("not a descriptor" in p for p in probs))

    def test_missing_files(self):
        d = E.check(desc(python=os.path.join(self.tmp, "nope.exe"), cwd=os.path.join(self.tmp, "nodir")))
        self.assertEqual(len(E.missing_files(d)), 2)

    def test_modes(self):
        refs = [{"name": "ref_f1", "design": ""}, {"name": "ref_m1", "design": "低い声の男性"}]
        d = E.check(desc())
        self.assertEqual([m["mode"] for m in E.modes_for(d, refs)], ["clone:ref_f1", "clone:ref_m1", "preset:Anna", "instruct:Anna"])
        self.assertEqual([m["mode"] for m in E.modes_for(d, refs, {"clone"})], ["clone:ref_f1", "clone:ref_m1"])
        d2 = E.check(desc(capabilities={"design": True}))
        self.assertEqual([m["mode"] for m in E.modes_for(d2, refs)], ["design:ref_m1", "default"])
        d3 = E.check(desc(capabilities={"presets": ["四国めたん/ノーマル (female default, id 2)", "44 characters, 128 styles: see --list-speakers"]}))
        self.assertEqual([m["mode"] for m in E.modes_for(d3, refs, presets="all")], ["preset:四国めたん/ノーマル"])
        self.assertEqual([m["speaker"] for m in E.modes_for(d3, refs, presets="female,male")], ["female", "male"])
        d4 = E.check(desc(capabilities={"presets": ["Japanese Female 1 (female default)", "Japanese Male 1"]}))
        self.assertEqual([m["speaker"] for m in E.modes_for(d4, refs, presets="all")], ["Japanese Female 1", "Japanese Male 1"])
        self.assertTrue(E.check(desc(limits={"gpu": "none (CPU only)"}))["cpuOnly"])
        self.assertFalse(E.check(desc())["cpuOnly"])
        self.assertEqual(E.check(desc(name="qwen3-base-0.6b"))["name"], "qwen3-base-0.6b")

    def test_slug(self):
        a, b = E.mode_slug("preset:四国めたん/ノーマル"), E.mode_slug("preset:四国めたん/あまあま")
        self.assertNotEqual(a, b)
        self.assertNotIn("/", a)
        self.assertEqual(E.mode_slug("clone:ref_f1"), "clone-ref_f1")


# ---------------------------------------------------------------- runner

LINES = [{"id": "l1", "suite": "t", "category": "c", "text": "こんにちは。", "instruct": "明るく"},
         {"id": "l2", "suite": "t", "category": "c", "text": "さようなら。", "instruct": ""}]
REFS = {"ref_f1": {"name": "ref_f1", "wav": "ref.wav", "text": "参照の文。", "design": ""}}


class RunnerTest(Tmp):
    def test_build_jobs(self):
        d = E.check(desc())
        modes = E.modes_for(d, list(REFS.values()))
        jobs = runner.build_jobs("fake", modes, LINES, REFS, 2, self.tmp)
        kinds = [(j["_"]["mode"], j["_"]["line"]) for j in jobs]
        self.assertIn(("instruct:Anna", "l1"), kinds)
        self.assertNotIn(("instruct:Anna", "l2"), kinds)  # no instruct label: skipped
        clone = [j for j in jobs if j["_"]["kind"] == "clone"][0]
        self.assertEqual((clone["refAudio"], clone["refText"]), ("ref.wav", "参照の文。"))
        self.assertTrue(clone["out"].endswith("__s2.wav"))
        self.assertEqual(len({j["id"] for j in jobs}), len(jobs))
        p = os.path.join(self.tmp, "j.jsonl")
        runner.write_jobs(p, jobs)
        with open(p, encoding="utf-8") as f:
            rows = [json.loads(x) for x in f]
        self.assertTrue(all("_" not in r for r in rows))

    def run_fake(self, texts, idle=30.0):
        d = E.check(desc())
        lines = [{"id": f"x{i}", "suite": "t", "category": "c", "text": t, "instruct": ""} for i, t in enumerate(texts)]
        jobs = runner.build_jobs("fake", [{"mode": "default", "kind": "default"}], lines, {}, 1, os.path.join(self.tmp, "out"))
        got = {}
        sess = runner.run_session(d, jobs, os.path.join(self.tmp, "jobs.jsonl"), 1, "cpu", os.path.join(self.tmp, "log.txt"),
                                  idle=idle, on_clip=lambda j, r: got.__setitem__(j["_"]["line"], r), log=lambda s: None)
        return sess, got

    def test_session_ok_fail_noise_skip(self):
        sess, got = self.run_fake(["一行目。", "FAIL です", "NOISE のあと", "SKIP する", "日本語のパス"])
        self.assertTrue(got["x0"]["ok"])
        self.assertGreater(got["x0"]["seconds"], 0)
        self.assertEqual(got["x0"]["elapsedSource"], "wrapper")
        self.assertFalse(got["x1"]["ok"])
        self.assertTrue(got["x2"]["ok"])
        self.assertFalse(got["x3"]["ok"])
        self.assertIn("no result", got["x3"]["error"])
        self.assertEqual((sess["ok"], sess["failed"]), (3, 2))
        self.assertEqual(sess["loadSeconds"], 0.01)
        with open(os.path.join(self.tmp, "log.txt"), "rb") as f:
            self.assertIn(b"not protocol", f.read())

    def test_session_crash(self):
        sess, got = self.run_fake(["最初。", "CRASH", "その後。"])
        self.assertTrue(got["x0"]["ok"])
        self.assertFalse(got["x2"]["ok"])
        self.assertIn("code 3", sess["error"])

    def test_session_hang_is_killed(self):
        sess, got = self.run_fake(["HANG"], idle=3)
        self.assertIn("no output", sess["error"])
        self.assertFalse(got["x0"]["ok"])

    def test_session_cannot_start(self):
        d = E.check(desc(python=os.path.join(self.tmp, "nope.exe")))
        jobs = runner.build_jobs("fake", [{"mode": "default", "kind": "default"}], LINES[:1], {}, 1, self.tmp)
        sess = runner.run_session(d, jobs, os.path.join(self.tmp, "j.jsonl"), 1, "cpu", os.path.join(self.tmp, "l.txt"), log=lambda s: None)
        self.assertIn("cannot start", sess["error"])
        self.assertEqual(sess["failed"], 1)

    def test_probe(self):
        self.assertEqual(runner.probe(E.check(desc()))["engine"], "fake")
        self.assertIn("not found", runner.probe(E.check(desc(script=os.path.join(self.tmp, "x.py"))))["error"])

    def test_wav_info_hostile(self):
        self.assertIsNone(runner.wav_info(os.path.join(self.tmp, "none.wav")))
        self.assertIsNone(runner.wav_info(self.write("zero.wav", b"", raw=True)))
        self.assertIsNone(runner.wav_info(self.write("junk.wav", b"RIFF\x00\x00garbage", raw=True)))

    def test_lock(self):
        p = os.path.join(self.tmp, "gpu.lock")
        a = runner.GpuLock(p, "a", log=lambda s: None)
        b = runner.GpuLock(p, "b", log=lambda s: None)
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        self.assertIn("lock exists", b.reason)
        b.release()  # not held: must not remove a's lock
        self.assertTrue(os.path.exists(p))
        a.release()
        self.assertFalse(os.path.exists(p))
        with runner.GpuLock(p, "c", log=lambda s: None) as c:
            self.assertTrue(c.acquire())
        self.assertFalse(os.path.exists(p))

    def test_manifest(self):
        p = os.path.join(self.tmp, "m.json")
        self.assertEqual(runner.load_manifest(p)["clips"], {})
        self.write("m.json", "{broken", raw=True)
        self.assertEqual(runner.load_manifest(p)["clips"], {})
        with self.assertRaises(ValueError):
            runner.save_json(p, {"x": float("nan")})
        self.assertEqual(runner.safe_run_name("../x"), None)
        self.assertEqual(runner.safe_run_name("smoke-1"), "smoke-1")


# ---------------------------------------------------------------- scoring

READING = "あめが ふる。きょうわ はれ"
LINE = {"id": "s1", "suite": "t", "category": "c", "text": "雨が降る。今日は晴れ", "reading": READING, "readingAlt": [],
        "readingSource": "hand", "words": [{"surface": "雨", "reading": "あめ", "alt": []}, {"surface": "今日", "reading": "きょう", "alt": ["こんにち"]}]}
CLIP = {"ok": True, "key": "k", "elapsed": 0.5}


def raw_for(ctc, whisper, **kw):
    r = {"seconds": 2.0, "activeSeconds": 1.6, "peakDb": -3.0, "rmsDb": -20.0, "f0Median": 220.0, "rangeSemitones": 11.0,
         "silent": False, "ctcPh": ph(ctc) if isinstance(ctc, str) else ctc, "whisperPh": ph(whisper) if isinstance(whisper, str) else whisper,
         "whisper": "雨が降る今日は晴れ"}
    r.update(kw)
    return r


class ScoreTest(unittest.TestCase):
    def test_perfect(self):
        s = S.score_clip(LINE, raw_for(READING, READING), CLIP)
        self.assertEqual(s["status"], "ok")
        self.assertEqual((s["perCtc"], s["perWhisper"]), (0.0, 0.0))
        self.assertFalse(s["misread"])
        self.assertEqual(s["wordsChecked"], 2)
        self.assertEqual(s["rtf"], 0.25)
        self.assertAlmostEqual(s["moraePerSec"], kana.morae(READING) / 1.6, places=1)

    def test_both_wrong_flags(self):
        wrong = "あまが ふる。きょうわ はれ"
        s = S.score_clip(LINE, raw_for(wrong, wrong), CLIP)
        self.assertEqual([w["surface"] for w in s["misreadWords"]], ["雨"])
        self.assertGreater(s["perCtc"], 0)

    def test_one_recogniser_is_not_enough(self):
        s = S.score_clip(LINE, raw_for("あまが ふる。きょうわ はれ", READING), CLIP)
        self.assertFalse(s["misread"])

    def test_word_alt_rescues(self):
        alt = "あめが ふる。こんにちわ はれ"
        s = S.score_clip(LINE, raw_for(alt, alt), CLIP)
        self.assertFalse(s["misread"], s["misreadWords"])
        bad = "あめが ふる。さくじつわ はれ"
        self.assertEqual([w["surface"] for w in S.score_clip(LINE, raw_for(bad, bad), CLIP)["misreadWords"]], ["今日"])

    def test_reading_alt(self):
        line = dict(LINE, readingAlt=["あめが ふる。けふわ はれ"])
        s = S.score_clip(line, raw_for("あめが ふる。けふわ はれ", "あめが ふる。けふわ はれ"), CLIP)
        self.assertEqual(s["perCtc"], 0.0)
        self.assertIsNotNone(s["usedReading"])

    def test_skipped_tail(self):
        long_reading = "あいうえお かきくけこ さしすせそ たちつてと なにぬねの はひふへほ まみむめも"
        line = dict(LINE, category="long", reading=long_reading, words=[])
        head = "あいうえお かきくけこ さしすせそ たちつてと なにぬねの"
        s = S.score_clip(line, raw_for(head, head), CLIP)
        self.assertTrue(s["skippedTail"])
        s = S.score_clip(line, raw_for(long_reading, long_reading), CLIP)
        self.assertFalse(s["skippedTail"])

    def test_statuses_and_hostile(self):
        self.assertEqual(S.score_clip(LINE, None, {"ok": False, "error": "x"})["status"], "failed")
        self.assertEqual(S.score_clip(LINE, None, CLIP)["status"], "unanalysed")
        self.assertEqual(S.score_clip(LINE, {"error": "empty WAV"}, CLIP)["status"], "error")
        self.assertEqual(S.score_clip(LINE, raw_for(READING, READING, silent=True), CLIP)["status"], "silent")
        self.assertEqual(S.score_clip(LINE, raw_for(READING, READING, seconds=0), CLIP)["status"], "silent")
        weird = raw_for([None, 3, "a", {}], "not a list", f0Median="NaN", rangeSemitones=float("inf"), activeSeconds=-1)
        s = S.score_clip(LINE, weird, dict(CLIP, elapsed="x"))
        self.assertEqual(s["status"], "ok")
        self.assertIsNone(s["f0Median"])
        self.assertIsNone(s["rangeSemitones"])
        self.assertIsNone(s["moraePerSec"])
        self.assertIsNone(s["rtf"])
        self.assertEqual(S.score_clip(dict(LINE, reading="漢字だけ"), raw_for(READING, READING), CLIP)["status"], "noreading")

    def test_parser_reading(self):
        line = dict(LINE, reading="", readingSource="parser", words=[{"surface": "雨", "reading": "", "alt": []}])
        raw = raw_for(READING, READING, expectedKana="アメガフル。キョウワハレ", expectedWords={"雨": "アメ"})
        s = S.score_clip(line, raw, CLIP)
        self.assertEqual(s["status"], "ok")
        self.assertEqual(s["readingSource"], "parser")
        self.assertEqual(s["wordsChecked"], 1)

    def test_summarize(self):
        rows = [dict(S.score_clip(LINE, raw_for(READING, READING), CLIP), line="s1", seed=1),
                dict(S.score_clip(LINE, raw_for("あまが ふる。きょうわ はれ", "あまが ふる。きょうわ はれ"), CLIP), line="s1", seed=2),
                {"status": "failed", "line": "s2"}, {"status": "silent", "line": "s3"}]
        s = S.summarize(rows)
        self.assertEqual((s["clips"], s["ok"], s["failed"], s["silent"]), (4, 2, 1, 1))
        self.assertEqual((s["misreadWords"], s["wordsChecked"]), (1, 4))
        self.assertEqual(s["unstableLines"], 1)
        self.assertEqual(S.summarize([])["misreadWordRate"], None)


# ---------------------------------------------------------------- pages

class PageTest(Tmp):
    def test_listen_page_escapes(self):
        evil = "</script><script>alert(1)</script><!--"
        lines = [{"id": "x", "suite": "t", "category": "c", "text": evil, "reading": "", "words": [], "note": evil, "instruct": ""}]
        clips = [{"key": "k", "engine": "e", "mode": "m", "suite": "t", "category": "c", "line": "x", "seed": 1, "status": "ok",
                  "whisper": evil, "audio": "e/x.wav", "condition": "m"}]
        p = pages.listen_page(self.tmp, "run<1>", lines, clips)
        with open(p, encoding="utf-8") as f:
            html = f.read()
        self.assertEqual(html.count("</script>"), 2)  # the data block and the code block, nothing from the data
        self.assertTrue("<h1>TTS 聞き比べ: run<1>" not in html)
        self.assertTrue("<!--" not in html)  # would switch the script block to the escaped state
        start = html.index('type="application/json">') + len('type="application/json">')
        data = json.loads(html[start:html.index("</script>", start)].replace("<\\/", "</").replace("<\\!--", "<!--"))
        self.assertEqual(data["lines"][0]["text"], evil)

    def test_compare_page(self):
        clips = [{"key": f"k{i}", "engine": e, "mode": "clone:ref_f1", "kind": "clone", "suite": "t", "category": "c", "line": "x", "seed": 1,
                  "status": "ok", "misreadWords": [], "wordsChecked": 2, "perCtc": 0.1, "perWhisper": 0.1} for i, e in enumerate(("a", "b"))]
        rk = report.ranks(clips)
        self.assertEqual(rk[0]["condition"], "clone:ref_f1")
        self.assertEqual(len(rk[0]["rows"]), 2)
        p = pages.compare_page(self.tmp, "r", rk, bench.page_clips(self.tmp, clips), {"t|x": "文"})
        self.assertTrue(os.path.isfile(p))

    def test_rel_audio(self):
        self.assertIsNone(pages.rel_audio(self.tmp, os.path.join(self.tmp, "missing.wav")))
        w = self.write("e/a.wav", b"RIFF", raw=True)
        self.assertEqual(pages.rel_audio(self.tmp, w), "e/a.wav")


class LoudnessTest(unittest.TestCase):
    """analyze.py's loudness and listening copies (needs numpy and scipy: run with the Qwen3-TTS venv)."""

    def setUp(self):
        try:
            import numpy  # noqa: F401
            import scipy  # noqa: F401
            import soundfile  # noqa: F401
        except ImportError:
            self.skipTest("numpy / scipy / soundfile not installed in this Python")
        import analyze  # noqa: E402

        self.an = analyze

    def test_sine_reads_as_specified(self):
        import numpy as np

        for sr in (24000, 32000, 48000):
            t = np.arange(sr * 3) / sr
            w = 0.1 * np.sin(2 * np.pi * 997 * t)
            self.assertAlmostEqual(self.an.loudness_lufs(np, w, sr), -23.01, delta=0.15)  # full-scale 1 kHz sine = -3.01 LUFS
        self.assertIsNone(self.an.loudness_lufs(np, np.zeros(48000), 48000))

    def test_normalized_copy(self):
        import numpy as np
        import soundfile as sf

        tmp = tempfile.mkdtemp()
        try:
            sr = 32000
            t = np.arange(sr * 2) / sr
            quiet = 0.01 * np.sin(2 * np.pi * 440 * t)
            r = self.an.write_normalized(np, sf, quiet, sr, self.an.loudness_lufs(np, quiet, sr), 0.01, os.path.join(tmp, "a.wav"), -23.0, -1.0)
            y, sr2 = sf.read(r["norm"])
            self.assertEqual(sr2, sr)
            self.assertAlmostEqual(self.an.loudness_lufs(np, y, sr), -23.0, delta=0.2)
            self.assertFalse(r["normLimited"])
            loud = np.concatenate([0.02 * np.sin(2 * np.pi * 440 * t), [0.99]])
            r = self.an.write_normalized(np, sf, loud, sr, self.an.loudness_lufs(np, loud, sr), 0.99, os.path.join(tmp, "b.wav"), -23.0, -1.0)
            y, _ = sf.read(r["norm"])
            self.assertTrue(r["normLimited"])
            self.assertLessEqual(20 * np.log10(np.max(np.abs(y))), -0.99)
            self.assertIn("normError", self.an.write_normalized(np, sf, np.zeros(10), sr, None, 0.0, os.path.join(tmp, "c.wav"), -23.0, -1.0))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- the command line, end to end with the fake engine

class CliTest(Tmp):
    def setUp(self):
        super().setUp()
        self.saved = (bench.ROOT, E.ENGINES_DIR, R.REFS_DIR, RS.RESTRICTIONS_FILE)
        RS.RESTRICTIONS_FILE = self.write("restrictions.json", {"engines": {"locked": {
            "noReference": True, "noTarget": True, "noExport": True, "cpuOnly": True, "reason": "test licence"}}})
        bench.ROOT = os.path.join(self.tmp, "root")
        E.ENGINES_DIR = os.path.join(self.tmp, "engines")
        R.REFS_DIR = os.path.join(self.tmp, "root", "refs")
        os.makedirs(E.ENGINES_DIR)
        self.write("engines/fake.json", desc())
        ref = os.path.join(R.REFS_DIR, "ref_f1.wav")
        os.makedirs(R.REFS_DIR)
        with open(ref, "wb") as f:
            f.write(b"RIFF")
        self.write("root/refs/refs.json", {"refs": [{"name": "ref_f1", "path": ref, "text": "参照の文です。", "reading": "さんしょうの ぶんです"}]})

    def tearDown(self):
        bench.ROOT, E.ENGINES_DIR, R.REFS_DIR, RS.RESTRICTIONS_FILE = self.saved
        super().tearDown()

    def cli(self, *args):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = bench.main(list(args))
        return code, err.getvalue()

    def test_run_resume_pages(self):
        code, err = self.cli("run", "--engines", "fake", "--suite", "smoke", "--refs", "ref_f1", "--seeds", "1,2", "--run", "t1", "--device", "cpu", "--wait", "0")
        self.assertEqual(code, 0, err)
        rdir = os.path.join(bench.ROOT, "out", "t1")
        with open(os.path.join(rdir, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        modes = {c["mode"] for c in man["clips"].values()}
        self.assertEqual(modes, {"clone:ref_f1", "preset:Anna", "instruct:Anna"})
        n = len(man["clips"])
        self.assertEqual(n, 3 * 2 + 3 * 2 + 1 * 2)  # instruct only for the smoke line that has a label
        self.assertTrue(all(c["ok"] for c in man["clips"].values()))
        self.assertTrue(os.path.isfile(os.path.join(rdir, "fake", "smoke-1__clone-ref_f1__s2.wav")))
        code, err = self.cli("run", "--engines", "fake", "--suite", "smoke", "--refs", "ref_f1", "--seeds", "1,2", "--run", "t1", "--device", "cpu", "--wait", "0")
        self.assertEqual(code, 0)
        self.assertIn("0 of", err)  # nothing left to make
        # canned recogniser output instead of evaluate's analyse step
        _, man = bench.load_run("t1")
        lines, _ = bench.manifest_lines(man)
        raw = {}
        for k, c in man["clips"].items():
            l = lines[(c["suite"], c["line"])]
            raw[k] = raw_for(l["reading"], l["reading"])
        clips, info, problems = bench.score_run(rdir, man, raw)
        self.assertTrue(all(c["status"] == "ok" for c in clips))
        md = report.build("t1", man, clips, info, problems)
        self.assertIn("約1割", md)
        self.assertIn("fake / clone:ref_f1", md)
        runner.save_json(os.path.join(rdir, "scores.json"), {"clips": clips})
        self.assertEqual(self.cli("listen", "--run", "t1")[0], 0)
        self.assertEqual(self.cli("compare", "--run", "t1")[0], 0)
        self.assertTrue(os.path.isfile(os.path.join(rdir, "index.html")))
        self.assertTrue(os.path.isfile(os.path.join(rdir, "compare.html")))

    def test_restricted_engine(self):
        self.write("engines/locked.json", desc(name="locked", capabilities={"presets": ["Voice A"]}))
        # a GPU lock held by someone else does not stop a cpuOnly engine
        with open(os.path.join(bench.ROOT, "gpu.lock"), "w", encoding="utf-8") as f:
            f.write("someone else\n")
        code, err = self.cli("run", "--engines", "locked", "--suite", "smoke", "--run", "r1", "--device", "cuda:0", "--wait", "0")
        self.assertEqual(code, 0, err)
        rdir = os.path.join(bench.ROOT, "out", "r1")
        out = os.path.join(rdir, "locked", "smoke-1__preset-Voice-A-" + E.mode_slug("preset:Voice A").rsplit("-", 1)[1] + "__s1.wav")
        self.assertTrue(os.path.isfile(out), os.listdir(os.path.join(rdir, "locked")))
        self.assertTrue(os.path.isfile(os.path.join(rdir, "locked", RS.MARKER)))
        _, man = bench.load_run("r1")
        self.assertTrue(man["engines"]["locked"]["restrictions"]["noReference"])
        # its output as a reference: refused, by folder and by content (a copy elsewhere)
        copy = os.path.join(self.tmp, "elsewhere", "copy.wav")
        os.makedirs(os.path.dirname(copy))
        shutil.copyfile(out, copy)
        for i, path in enumerate((out, copy)):
            self.write("root/refs/refs.json", {"refs": [{"name": "ref_f1", "path": path, "text": "参照の文です。"}]})
            code, err = self.cli("run", "--engines", "fake", "--suite", "smoke", "--modes", "clone", "--run", f"r2{i}", "--device", "cpu")
            self.assertEqual(code, 2, err)
            self.assertIn("refused", err)
            self.assertIn("REFUSED", self.cli("refs")[1])
        # export leaves its audio out, keeps the others'
        os.remove(os.path.join(bench.ROOT, "gpu.lock"))
        self.write("root/refs/refs.json", {"refs": [{"name": "ref_f1", "path": os.path.join(R.REFS_DIR, "ref_f1.wav"), "text": "参照の文です。"}]})
        self.assertEqual(self.cli("run", "--engines", "fake", "--suite", "smoke", "--modes", "clone", "--run", "r1", "--device", "cpu")[0], 0)
        dest = os.path.join(self.tmp, "exported")
        code, err = self.cli("export", "--run", "r1", "--to", dest)
        self.assertEqual(code, 0, err)
        files = [f for _, _, fs in os.walk(dest) for f in fs if f.endswith(".wav")]
        self.assertEqual(len(files), 3)
        self.assertTrue(all("Voice" not in f for f in files))
        with open(os.path.join(dest, "index.html"), encoding="utf-8") as f:
            self.assertIn("利用規約", f.read())
        self.assertEqual(self.cli("export", "--run", "r1", "--to", os.path.join(rdir, "inside"))[0], 2)

    def test_bad_input_exits_2(self):
        self.assertEqual(self.cli("run", "--engines", "nope", "--suite", "smoke", "--run", "t")[0], 2)
        self.assertEqual(self.cli("run", "--engines", "fake", "--suite", "nosuch", "--run", "t")[0], 2)
        self.assertEqual(self.cli("run", "--engines", "fake", "--suite", "smoke", "--run", "../evil")[0], 2)
        self.assertEqual(self.cli("run", "--engines", "fake", "--suite", "smoke", "--refs", "ref_x", "--run", "t")[0], 2)
        self.assertEqual(self.cli("run", "--engines", "fake", "--suite", "smoke", "--seeds", "a", "--run", "t")[0], 2)
        self.assertEqual(self.cli("run", "--engines", "fake", "--suite", "smoke", "--modes", "magic", "--run", "t")[0], 2)
        self.assertEqual(self.cli("evaluate", "--run", "never")[0], 2)
        self.assertEqual(self.cli("listen", "--run", "never")[0], 2)

    def test_engine_failures_do_not_stop_the_run(self):
        self.write("engines/broken.json", desc(name="broken", python=os.path.join(self.tmp, "nope.exe")))
        code, err = self.cli("run", "--engines", "broken,fake", "--suite", "smoke", "--modes", "clone", "--run", "t2", "--device", "cpu", "--wait", "0")
        self.assertEqual(code, 1)
        _, man = bench.load_run("t2")
        self.assertIn("not found", man["engines"]["broken"]["skipped"])
        self.assertEqual(sum(1 for c in man["clips"].values() if c["ok"]), 3)

    def test_gpu_lock_busy_skips(self):
        with open(os.path.join(bench.ROOT, "gpu.lock"), "w", encoding="utf-8") as f:
            f.write("someone else\n")
        code, err = self.cli("run", "--engines", "fake", "--suite", "smoke", "--modes", "clone", "--run", "t3", "--device", "cuda:0", "--wait", "0")
        self.assertEqual(code, 1)
        self.assertIn("lock exists", err)
        self.assertTrue(os.path.exists(os.path.join(bench.ROOT, "gpu.lock")))  # never removes someone else's lock
        # a CPU run does not need the lock
        code, err = self.cli("run", "--engines", "fake", "--suite", "smoke", "--modes", "clone", "--run", "t3", "--device", "cpu", "--wait", "0")
        self.assertEqual(code, 0, err)

    def test_dry_run_and_lists(self):
        code, _ = self.cli("run", "--engines", "all", "--suite", "smoke", "--run", "t4", "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isfile(os.path.join(bench.ROOT, "out", "t4", "jobs", "fake_s1.jsonl")))
        self.assertEqual(self.cli("list", "--no-probe")[0], 0)
        self.assertEqual(self.cli("suites")[0], 0)
        self.assertEqual(self.cli("refs")[0], 0)


if __name__ == "__main__":
    unittest.main()
