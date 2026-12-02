import io
import json
import os
import struct
import sys
import tempfile
import time
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import v2_episode as ve  # noqa: E402


def write(p, v):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))


def read(p):
    with io.open(p, encoding="utf-8") as f:
        return json.load(f)


def make_wav(p, seconds=0.5, rate=8000):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with wave.open(p, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))


def script():
    return {"version": 1, "title": "第 1 話 テスト", "characters": {"mar": {"name": "まりな"}, "hon": {"name": "本部長"}},
            "scenes": [{"id": "s1", "transition": "fade", "lines": [
                {"id": "m-001", "kind": "narration", "text": "夜だった。"},
                {"id": "m-002", "speaker": "hon", "text": "はい。", "voiceFile": "../voice/hon1.wav"},
                {"id": "m-003", "speaker": "mar", "text": "‥‥。"},
                {"id": "m-004", "speaker": "mar", "text": "ガタッ。", "spoken": False, "sfx": "se.wav"},
                {"id": "m-005", "kind": "direction", "video": "movie.mp4"},
                {"id": "m-006", "speaker": "mar", "text": "漢字", "reading": "かんじ", "subCg": "cg.png", "slot": 1}]},
                {"id": "s2", "hideCharacters": True, "lines": [{"id": "m-007", "speaker": "mar", "text": "まだ。", "subCg": ""}]}]}


def box(kind, body):
    return struct.pack(">I4s", 8 + len(body), kind) + body


def mp4(scale=600, dur=1200, version=0):
    if version == 1:
        mvhd = bytes([1, 0, 0, 0]) + b"\0" * 16 + struct.pack(">IQ", scale, dur) + b"\0" * 80
    else:
        mvhd = bytes(4) + b"\0" * 8 + struct.pack(">II", scale, dur) + b"\0" * 80
    return box(b"ftyp", b"isom\0\0\0\0") + box(b"free", b"x" * 5) + box(b"moov", box(b"mvhd", mvhd))


class Pure(unittest.TestCase):
    def test_needs_voice(self):
        ls = ve.lines_of(script())
        self.assertEqual([ve.needs_voice(x) for x in ls], [True, False, False, False, False, True, True])
        for bad in (None, 3, [], {"text": 5}, {"text": None, "reading": []}):
            self.assertFalse(ve.needs_voice(bad))

    def test_lines_of_hostile(self):
        for bad in (None, 1, "x", [], {"scenes": 3}, {"scenes": [1, None, {"lines": 4}, {"lines": [1, "a"]}]}):
            self.assertEqual(ve.lines_of(bad), [])

    def test_bind_voices(self):
        with tempfile.TemporaryDirectory() as d:
            wavs = os.path.join(d, "tts", "eve2.ep01")
            make_wav(os.path.join(wavs, "m-001.wav"), 0.5)
            make_wav(os.path.join(wavs, "m-007.wav"), 0.25)
            make_wav(os.path.join(wavs, "m-002.wav"))          # a synthesized file for a recorded line: not used
            write(os.path.join(wavs, "m-006.wav"), "not a wav")
            s = script()
            synth = {"lines": [{"id": "m-001", "voice": {"method": "finetune", "speaker": "koj_even_slow"}},
                               {"id": "m-007", "voice": {"method": "clone"}, "capped": True}, 7, {"id": 3}]}
            rep = ve.bind_voices(s, wavs, os.path.join(d, "ep01"), synth)
            ls = {x["id"]: x for x in ve.lines_of(s)}
            self.assertEqual(ls["m-001"]["voiceFile"], "../tts/eve2.ep01/m-001.wav")
            self.assertEqual(ls["m-007"]["voiceFile"], "../tts/eve2.ep01/m-007.wav")
            self.assertEqual(ls["m-002"]["voiceFile"], "../voice/hon1.wav")
            for i in ("m-003", "m-004", "m-005", "m-006"):
                self.assertNotIn("voiceFile", ls[i])
            self.assertEqual((rep["bound"], rep["recorded"], rep["silent"], rep["bad"], rep["missing"]), (2, 1, 3, ["m-006"], []))
            self.assertEqual(rep["seconds"], 0.75)
            self.assertEqual(rep["byVoice"], {"koj_even_slow": 1, "clone": 1})
            self.assertEqual(rep["capped"], ["m-007"])

    def test_bind_voices_missing_and_hostile_ids(self):
        with tempfile.TemporaryDirectory() as d:
            s = {"scenes": [{"lines": [{"id": "../../x", "text": "あ"}, {"id": "a" * 300, "text": "あ"}, {"id": 5, "text": "あ"},
                                       {"id": "CON:evil", "text": "あ"}, {"id": "ok-1", "text": "あ"}]}]}
            for synth in (None, 3, {"lines": 4}, {"lines": [None]}):
                rep = ve.bind_voices(json.loads(json.dumps(s)), d, d, synth)
                self.assertEqual(rep["missing"], ["ok-1"])
                self.assertEqual(len(rep["unsafe"]), 4)
                self.assertEqual(rep["bound"], 0)

    def test_wav_seconds(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.wav")
            make_wav(p, 1.5)
            self.assertAlmostEqual(ve.wav_seconds(p), 1.5)
            make_wav(p, 0)
            self.assertIsNone(ve.wav_seconds(p))
            for junk in (b"", b"RIFF", b"RIFF\xff\xff\xff\xffWAVEfmt ", os.urandom(200)):
                with open(p, "wb") as f:
                    f.write(junk)
                self.assertIsNone(ve.wav_seconds(p))
            self.assertIsNone(ve.wav_seconds(os.path.join(d, "none.wav")))

    def test_screen_usage(self):
        use = ve.screen_usage(script())
        self.assertEqual(use, {"videos": 1, "fades": 1, "hidden": 1, "insets": 1, "slots": 1})
        self.assertEqual(ve.unused_features(use), [])
        none = ve.screen_usage({"scenes": [{"lines": [{"id": "a", "text": "あ", "slot": 9, "video": "", "subCg": 3}]}, 5]})
        self.assertEqual(ve.unused_features(none), list(ve.FEATURES))
        self.assertEqual(ve.unused_features(ve.screen_usage(None)), list(ve.FEATURES))

    def test_title_episode(self):
        self.assertEqual(ve.title_episode({"title": "第 12 話 12月2日"}), 12)
        self.assertEqual(ve.title_episode({"title": "第3話"}), 3)
        for bad in ({"title": 5}, {}, None, {"title": "話"}):
            self.assertIsNone(ve.title_episode(bad))

    def test_mp4_seconds(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.mp4")
            for data, want in ((mp4(), 2.0), (mp4(1000, 1_800_500, 1), 1800.5), (mp4(0, 5), None), (mp4(600, 0xFFFFFFFF), None),
                               (b"", None), (b"\0" * 7, None), (box(b"moov", b""), None), (box(b"ftyp", b"x"), None),
                               (struct.pack(">I4s", 5, b"moov"), None), (struct.pack(">I4s", 1, b"moov") + b"\xff" * 8, None),
                               (struct.pack(">I4s", 0xFFFFFFF0, b"moov") + b"\0" * 40, None)):
                with open(p, "wb") as f:
                    f.write(data)
                self.assertEqual(ve.mp4_seconds(p), want)
            good = mp4()
            for cut in range(0, len(good), 3):     # every truncation: a number or None, never an exception
                with open(p, "wb") as f:
                    f.write(good[:cut])
                ve.mp4_seconds(p)
            self.assertIsNone(ve.mp4_seconds(os.path.join(d, "none.mp4")))

    def test_integrated_lufs(self):
        self.assertEqual(ve.integrated_lufs("x\n  I:  -30.0 LUFS\nSummary:\n  Integrated loudness:\n    I:         -16.4 LUFS\n"), -16.4)
        for bad in ("", None, "I: LUFS", "nothing"):
            self.assertIsNone(ve.integrated_lufs(bad))

    def test_warnings_by_kind(self):
        probs = [{"kind": "loudness", "severity": "warning"}, {"kind": "loudness", "severity": "warning"}, {"kind": "gap", "severity": "error"}, 3,
                 {"kind": "silence"}]
        self.assertEqual(ve.warnings_by_kind(probs), {"loudness": 2, "silence": 1})
        self.assertEqual(ve.warnings_by_kind(None), {})

    def test_inside(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(ve.inside(os.path.join(d, "tts", "x"), os.path.join(d, "tts")))
            self.assertTrue(ve.inside(os.path.join(d, "tts"), os.path.join(d, "tts")))
            self.assertFalse(ve.inside(os.path.join(d, "tts2"), os.path.join(d, "tts")))
            self.assertFalse(ve.inside(os.path.join(d, "ep01"), os.path.join(d, "tts")))

    def test_summarize(self):
        build = {"ok": True, "steps": [{"step": "build", "seconds": 60.0, "clips": {"videos": 1}, "leveledVoices": 3, "withoutAudio": []},
                                       {"step": "check", "errors": 0, "warnings": 1, "problems": [{"kind": "loudness", "severity": "warning"}],
                                        "stats": {"medianVoiceLufs": -21.0}}, 7]}
        use = {"videos": 1, "fades": 0, "hidden": 2, "insets": 0, "slots": 0}
        r = ve.summarize(build, {"errors": 0, "warnings": 0}, {"bound": 2, "missing": []}, use, {"noMouth": ["mar00ad"]}, "none.mp4", False)
        self.assertTrue(r["ok"])
        self.assertEqual((r["seconds"], r["checkErrors"], r["warningsByKind"], r["unusedFeatures"]), (60.0, 0, {"loudness": 1}, ["fades", "insets", "slots"]))
        self.assertEqual(r["loudness"]["voicesOffMedian"], 1)
        self.assertEqual(r["spritesWithoutMouth"], ["mar00ad"])
        # an export that was asked for and left no file is not ok; nor is a check error; nor rubbish
        self.assertFalse(ve.summarize(build, {"errors": 0}, {}, use, {}, "none.mp4", True)["ok"])
        self.assertFalse(ve.summarize(build, {"errors": 2}, {}, use, {}, "none.mp4", False)["ok"])
        self.assertFalse(ve.summarize({"steps": 5}, {}, {}, {}, {}, "none.mp4", False)["ok"])


def make_png(p, w=640, h=448):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", w, h) + b"\x08\x06\0\0\0")


def sprite_script():
    return {"characters": {"koj": {"name": "小次郎", "defaultExpression": "00ad", "expressions": {
                "00ad": {"image": "pics/koj00ad.png"}, "01ad": {"image": "pics/koj01ad_closed.png", "openImage": "cut/koj01ad_a.png"}}},
            "aka": {"name": "茜", "expressions": {"05ad": {"image": "pics/aka05ad.png"}}}, "narrator": {"name": "語り"}},
            "scenes": [{"id": "s1", "lines": [
                {"id": "a1", "speaker": "koj", "text": "あ", "voiceFile": "v.wav"},
                {"id": "a2", "speaker": "koj", "text": "あ", "voiceFile": "v.wav", "expression": "01ad"},
                {"id": "a3", "speaker": "aka", "text": "あ", "voiceFile": "v.wav"},
                {"id": "a4", "speaker": "narrator", "text": "あ", "voiceFile": "v.wav"},
                {"id": "a5", "speaker": "koj", "text": "ガタッ", "spoken": False},
                {"id": "a6", "speaker": "koj", "text": "あ"}]},
                {"id": "s2", "hideCharacters": True, "lines": [{"id": "b1", "speaker": "koj", "text": "あ", "voiceFile": "v.wav"}]}]}


class Extras(unittest.TestCase):
    def test_png_size(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.png")
            make_png(p, 640, 448)
            self.assertEqual(ve.png_size(p), (640, 448))
            for junk in (b"", b"\x89PNG", b"x" * 40, b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 0, 5),
                         b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IDAT", 5, 5), b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 0xFFFFFFFF, 5)):
                with open(p, "wb") as f:
                    f.write(junk)
                self.assertIsNone(ve.png_size(p))
            self.assertIsNone(ve.png_size(os.path.join(d, "none.png")))

    def test_ok_extras(self):
        rep = {"pictures": {"koj00ad": {"kinds": {"a": {"status": "ok"}, "i": {"status": "failed"}, "blink": {"status": "kept (exists)"}, "zz": {"status": "ok"}, "u": 5}},
                            "../evil": {"kinds": {"a": {"status": "ok"}}}, "x": 3, "y": {"kinds": []}}}
        ok, other = ve.ok_extras(rep)
        self.assertEqual(ok, {("koj00ad", "a")})
        self.assertEqual(sorted(other), ["koj00ad_blink", "koj00ad_i", "koj00ad_u"])
        for bad in (None, 3, [], {"pictures": 4}, {"pictures": [1]}):
            self.assertEqual(ve.ok_extras(bad), (set(), {}))

    def test_stage_extras_takes_only_ok_pictures_of_the_right_size(self):
        with tempfile.TemporaryDirectory() as d:
            make_png(os.path.join(d, "pics", "koj00ad.png"))
            make_png(os.path.join(d, "pics", "koj01ad_closed.png"))
            make_png(os.path.join(d, "pics", "aka05ad.png"))
            gen = os.path.join(d, "gen")
            for name, size in (("koj00ad_a", (640, 448)), ("koj00ad_i", (640, 448)), ("koj00ad_u", (2400, 1792)), ("koj01ad_blink", (640, 448)),
                               ("aka05ad_a", (640, 448)), ("zzz00ad_a", (640, 448))):
                make_png(os.path.join(gen, name + ".png"), *size)
            write(os.path.join(gen, "koj00ad_e.png"), "not a png")
            kinds = lambda *ks: {"kinds": {k: {"status": "ok"} for k in ks}}  # noqa: E731
            report = {"pictures": {"koj00ad": kinds("a", "i", "u", "e", "o"), "koj01ad": kinds("blink"), "zzz00ad": kinds("a"),
                                   "aka05ad": {"kinds": {"a": {"status": "failed"}}}}}
            dest = os.path.join(d, "work", "variants_extra")
            rep = ve.stage_extras(sprite_script(), d, gen, report, dest)
            self.assertEqual(sorted(rep["staged"]), ["koj00ad_a", "koj00ad_i", "koj01ad_blink"])
            self.assertEqual(sorted(os.listdir(dest)), ["koj00ad_a.png", "koj00ad_i.png", "koj01ad_blink.png"])
            self.assertEqual(rep["overClosed"], ["koj01ad_blink"])
            report["pictures"]["koj00ad"]["kinds"]["i"]["status"] = "failed"       # thrown out since: its copy goes
            ve.stage_extras(sprite_script(), d, gen, report, dest)
            self.assertEqual(sorted(os.listdir(dest)), ["koj00ad_a.png", "koj01ad_blink.png"])
            report["pictures"]["koj00ad"]["kinds"]["i"]["status"] = "ok"
            rep = ve.stage_extras(sprite_script(), d, gen, report, dest)
            left = rep["leftOut"]
            self.assertIn("2400x1792", left["koj00ad_u"])
            self.assertEqual((left["koj00ad_e"], left["koj00ad_o"]), ("no such PNG file", "no such PNG file"))
            self.assertEqual((left["aka05ad_a"], left["zzz00ad_a"]), ("status failed", "not a sprite of this episode"))
            for bad in (None, {}, {"characters": 5}, {"characters": {"a": {"expressions": {"x": {"image": 3}}}}}):
                self.assertEqual(ve.stage_extras(bad, d, gen, report, dest)["staged"], [])

    def test_mouth_stats(self):
        s = sprite_script()
        st = ve.mouth_stats(s, ve.moving(s))
        self.assertEqual((st["voicedLinesOnScreen"], st["mouthMoves"], st["percent"]), (3, 1, 33.3))
        self.assertEqual(st["stillSprites"], {"koj00ad": 1, "aka05ad": 1})
        s["characters"]["koj"]["expressions"]["00ad"]["vowelImages"] = {"a": "gen/koj00ad_a.png"}
        self.assertEqual(ve.mouth_stats(s, ve.moving(s))["mouthMoves"], 2)
        self.assertEqual(ve.variant_files(s), {"koj01ad_a.png", "koj00ad_a.png"})
        for bad in (None, 3, {"scenes": 5}, {"characters": [], "scenes": [{"lines": [{"speaker": 5, "voiceFile": "x"}, 7]}]}):
            self.assertEqual(ve.mouth_stats(bad, set())["voicedLinesOnScreen"], 0)
        self.assertIsNone(ve.shown_expression({"expressions": {}}, {}))
        self.assertEqual(ve.shown_expression({"expressions": {"b": {}, "a": {}}}, {"expression": "zz"}), "a")


class Lock(unittest.TestCase):
    def test_lock_is_released_and_a_dead_one_is_taken(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.lock")
            said = []
            with ve.BuildLock(p, said.append):
                self.assertTrue(os.path.isfile(p))
            self.assertFalse(os.path.exists(p))
            write(p, "999999 long ago")
            old = time.time() - ve.LOCK_STALE_SECONDS - 10
            os.utime(p, (old, old))
            with ve.BuildLock(p, said.append, poll=0.01):
                self.assertTrue(os.path.isfile(p))
            self.assertFalse(os.path.exists(p))


class Runs(unittest.TestCase):
    """The stages up to the build, with a stand-in for filmcraft-cli (a python script)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.out = os.path.join(d, "v2")
        s = script()
        write(os.path.join(self.out, "read", "eve2.ep01.fcscript.json"), s)
        for i in ("m-001", "m-006", "m-007"):
            make_wav(os.path.join(self.out, "tts", "eve2.ep01", i + ".wav"))
        write(os.path.join(self.out, "tts", "eve2.ep01.synth.json"), {"lines": [{"id": "m-001", "voice": {"speaker": "koj"}}]})
        os.makedirs(os.path.join(d, "dump"))
        os.makedirs(os.path.join(d, "first"))
        # the stand-in: script.validate -> no errors; anime.run -> a build and a check, and the mp4 when asked
        self.cli = os.path.join(d, "cli.py")
        write(self.cli, "import json, sys\n"
                        "a = sys.argv[1:]\n"
                        "i = a.index('exec')\n"
                        "cmd, p = a[i + 1], json.loads(a[i + 2])\n"
                        "open(p['path'], encoding='utf-8').read()\n"
                        "if cmd == 'script.validate':\n"
                        "    print(json.dumps({'result': {'ok': True, 'errors': ERRORS, 'warnings': 0}}))\n"
                        "else:\n"
                        "    steps = [{'step': 'build', 'ok': True, 'seconds': 12.5, 'clips': {}}, {'step': 'check', 'ok': True, 'errors': 0, 'warnings': 0}]\n"
                        "    if p.get('export'):\n"
                        "        open(p['export'], 'wb').write(b'')\n"
                        "        steps.append({'step': 'export', 'ok': True, 'path': p['export']})\n"
                        "    assert p['synthesize'] is False and p['backgroundFit'] == 'fit' and p['fps'] == 24\n"
                        "    print(json.dumps({'result': {'ok': True, 'steps': steps}}))\n".replace("ERRORS", "0"))
        bat = os.path.join(d, "cli.bat" if os.name == "nt" else "cli.sh")
        write(bat, f'@"{sys.executable}" "{self.cli}" %*\n' if os.name == "nt" else f'#!/bin/sh\nexec "{sys.executable}" "{self.cli}" "$@"\n')
        os.chmod(bat, 0o755)
        self.bat = bat

    def tearDown(self):
        self.tmp.cleanup()

    def go(self, *more):
        o, e = io.StringIO(), io.StringIO()
        with redirect_stdout(o), redirect_stderr(e):
            code = ve.main(["--episode", "1", "--out", self.out, "--root", os.path.join(self.d, "dump"), "--first", os.path.join(self.d, "first"),
                            "--sprites", os.path.join(self.d, "sprites"), "--cli", self.bat, "--allow-stale-cli", "--no-loudness", *more])
        return code, o.getvalue(), e.getvalue()

    def test_run_resume_and_inputs_untouched(self):
        before = {}
        for root in ("read", "tts"):
            for base, _, files in os.walk(os.path.join(self.out, root)):
                for f in files:
                    p = os.path.join(base, f)
                    before[p] = (os.path.getsize(p), os.path.getmtime(p))
        code, o, e = self.go()
        self.assertEqual(code, 0, e)
        work = os.path.join(self.out, "ep01")
        r = read(os.path.join(work, "ep01.result.json"))
        self.assertTrue(r["ok"])
        self.assertEqual(r["voices"]["bound"], 3)
        self.assertEqual(r["seconds"], 12.5)
        self.assertEqual(r["screen"]["videos"], 1)
        self.assertEqual(r["stagesRun"], ["fetch", "sprites", "sounds", "variants", "voices", "validate", "build"])
        s = read(os.path.join(work, "ep01.5-voices.fcscript.json"))
        self.assertEqual(ve.lines_of(s)[0]["voiceFile"], "../tts/eve2.ep01/m-001.wav")
        self.assertTrue(os.path.isfile(os.path.join(work, "ep01.mp4")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "v2_episode.lock")))
        for p, was in before.items():
            self.assertEqual((os.path.getsize(p), os.path.getmtime(p)), was, p)
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "tts", "eve2.ep01"))), ["m-001.wav", "m-006.wav", "m-007.wav"])
        # again: nothing runs
        code, o, e = self.go()
        self.assertEqual(code, 0, e)
        self.assertEqual(read(os.path.join(work, "ep01.result.json"))["stagesRun"], [])
        # one stage forced: it and what follows it run
        code, o, e = self.go("--force", "voices")
        self.assertEqual(read(os.path.join(work, "ep01.result.json"))["stagesRun"], ["voices", "validate", "build"])

    def test_missing_voice_stops_before_the_build(self):
        os.remove(os.path.join(self.out, "tts", "eve2.ep01", "m-006.wav"))
        code, o, e = self.go()
        self.assertEqual(code, 1)
        self.assertIn("m-006", e)
        self.assertFalse(os.path.exists(os.path.join(self.out, "ep01", "ep01.5-voices.fcscript.json")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "ep01", "ep01.mp4")))
        code, o, e = self.go("--allow-missing-voices", "--no-export")
        self.assertEqual(code, 0, e)
        r = read(os.path.join(self.out, "ep01", "ep01.result.json"))
        self.assertEqual((r["voices"]["missing"], r["mp4"]), (["m-006"], None))

    def test_stale_synthesis_is_refused(self):
        write(os.path.join(self.out, "tts", "eve2.ep01.synth.json"), {"scriptSha256": "0" * 64, "lines": []})
        code, o, e = self.go()
        self.assertEqual(code, 1)
        self.assertIn("another version", e)
        self.assertEqual(self.go("--allow-stale-synth")[0], 0)

    def test_refusals(self):
        for args, word in ((["--work-dir", os.path.join(self.out, "tts", "ep01")], "only read"),
                           (["--work-dir", os.path.join(self.out, "read")], "only read"),
                           (["--work-dir", os.path.join(self.d, "first", "ep01")], "only read")):
            code, o, e = self.go(*args)
            self.assertEqual(code, 1)
            self.assertIn(word, e)
        self.assertEqual(self.go("--pause", "nan")[0], 2)
        p = os.path.join(self.out, "read", "eve2.ep01.fcscript.json")
        for bad, word in (("{", "cannot read"), ("[1]", "not a script"), ('{"title": "第 2 話", "scenes": []}', "titled episode 2"),
                          ('{"scenes": 5}', "no lines"), ('{"scenes": [{"lines": [{"id": "a"}, {"id": "a"}]}]}', "more than once")):
            write(p, bad)
            code, o, e = self.go()
            self.assertEqual(code, 1, bad)
            self.assertIn(word, e)
        os.remove(p)
        self.assertEqual(self.go()[0], 1)

    def test_another_script_starts_the_work_folder_again(self):
        self.assertEqual(self.go()[0], 0)
        other = os.path.join(self.d, "fix", "eve2.ep01.fix.fcscript.json")
        s = script()
        s["scenes"][0]["lines"][0]["text"] = "朝だった。"
        write(other, s)
        old = time.time() - 86400                                     # older than every file of the first run
        os.utime(other, (old, old))
        code, o, e = self.go("--script", other, "--source-kind", "fixed")
        self.assertEqual(code, 0, e)
        work = os.path.join(self.out, "ep01")
        r = read(os.path.join(work, "ep01.result.json"))
        self.assertEqual(r["stagesRun"], ["fetch", "sprites", "sounds", "variants", "voices", "validate", "build"])
        self.assertEqual(r["sourceKind"], "fixed")
        self.assertEqual(ve.lines_of(read(os.path.join(work, "ep01.5-voices.fcscript.json")))[0]["text"], "朝だった。")
        self.assertEqual(read(os.path.join(work, "ep01.result.json"))["stagesRun"] and self.go("--script", other)[0], 0)
        self.assertEqual(read(os.path.join(work, "ep01.result.json"))["stagesRun"], [])

    def test_mp4_elsewhere_is_not_written_over_unless_this_folder_made_it(self):
        self.assertEqual(self.go()[0], 0)
        first = os.path.join(self.out, "ep01", "ep01.mp4")
        work = os.path.join(self.out, "ep01_v")
        code, o, e = self.go("--work-dir", work, "--mp4", first)
        self.assertEqual(code, 1)
        self.assertIn("not written over", e)
        other = os.path.join(self.out, "ep01", "ep01.withvariants.mp4")
        code, o, e = self.go("--work-dir", work, "--mp4", other)
        self.assertEqual(code, 0, e)
        self.assertTrue(os.path.isfile(other))
        self.assertEqual(read(os.path.join(work, "ep01.result.json"))["mp4"], other.replace("\\", "/"))
        self.assertEqual(self.go("--work-dir", work, "--mp4", other, "--force", "build")[0], 0)      # its own file: made again
        self.assertEqual(self.go("--work-dir", work, "--mp4", os.path.join(self.out, "tts", "x.mp4"))[0], 1)
        self.assertEqual(self.go("--work-dir", work, "--mp4", os.path.join(self.out, "x.txt"))[0], 1)

    def test_extra_variants_fill_what_the_first_set_lacks(self):
        s = script()
        s["characters"]["mar"]["expressions"] = {"00ad": {"image": "../pics/mar00ad.png"}}
        s["characters"]["hon"]["expressions"] = {"00ad": {"image": "../pics/hon00ad.png"}}
        write(os.path.join(self.out, "read", "eve2.ep01.fcscript.json"), s)
        for n in ("mar00ad", "hon00ad"):
            make_png(os.path.join(self.out, "pics", n + ".png"))
        cut, gen = os.path.join(self.d, "sprites"), os.path.join(self.d, "gen")
        make_png(os.path.join(cut, "hon", "hon00ad_a.png"))
        for n in ("mar00ad_a", "mar00ad_blink", "hon00ad_a", "hon00ad_blink"):
            make_png(os.path.join(gen, n + ".png"))
        write(os.path.join(gen, "paste_report.json"), {"pictures": {
            "mar00ad": {"kinds": {"a": {"status": "ok"}, "blink": {"status": "failed"}}}, "hon00ad": {"kinds": {"a": {"status": "ok"}, "blink": {"status": "ok"}}}}})
        code, o, e = self.go("--extra-variants", gen)
        self.assertEqual(code, 0, e)
        work = os.path.join(self.out, "ep01")
        chars = read(os.path.join(work, "ep01.4-variants.fcscript.json"))["characters"]
        self.assertIn("variants_extra/mar00ad_a.png", chars["mar"]["expressions"]["00ad"]["openImage"])
        self.assertNotIn("blink", chars["mar"]["expressions"]["00ad"])                      # failed: not used
        self.assertIn("sprites/hon/hon00ad_a.png", chars["hon"]["expressions"]["00ad"]["openImage"])   # the first set stays
        self.assertIn("variants_extra/hon00ad_blink.png", chars["hon"]["expressions"]["00ad"]["blink"])
        v = read(os.path.join(work, "ep01.result.json"))["variants"]
        self.assertEqual((v["fromCutOutSet"], v["fromExtra"], v["extraFiles"]), (1, 2, ["hon00ad_blink.png", "mar00ad_a.png"]))
        self.assertEqual((v["mouthLinesBefore"]["mouthMoves"], v["mouthLinesAfter"]["mouthMoves"], v["mouthLinesAfter"]["voicedLinesOnScreen"]), (1, 2, 2))   # m-007 is in a scene without sprites
        self.assertEqual(v["stillWithoutMouth"], {})
        r = read(os.path.join(work, "ep01.result.json"))
        self.assertEqual((r["spritesWithoutMouth"], r["spritesWithoutBlink"]), ([], ["mar00ad"]))
        self.assertEqual(v["extraLeftOut"]["mar00ad_blink"], "status failed")
        self.assertEqual(sorted(os.listdir(gen)), ["hon00ad_a.png", "hon00ad_blink.png", "mar00ad_a.png", "mar00ad_blink.png", "paste_report.json"])
        self.assertEqual(self.go("--extra-variants", os.path.join(self.d, "none"))[0], 1)

    def test_dry_run_writes_nothing(self):
        code, o, e = self.go("--dry-run")
        self.assertEqual(code, 0, e)
        self.assertFalse(os.path.exists(os.path.join(self.out, "ep01")))


if __name__ == "__main__":
    unittest.main()
