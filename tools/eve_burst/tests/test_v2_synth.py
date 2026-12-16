import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import v2_synth as vs  # noqa: E402


def checkpoint(folder, speakers, kind="custom_voice"):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"tts_model_type": kind, "talker_config": {"spk_id": {s: 3000 + i for i, s in enumerate(speakers)}}}, f)
    with open(os.path.join(folder, "model.safetensors"), "wb") as f:
        f.write(b"x" * 10)
    return folder.replace("\\", "/")


def choice(tmp):
    return {
        "koj": {"method": "finetune", "checkpoint": checkpoint(os.path.join(tmp, "K"), ["koj_even_slow", "koj_short"]),
                "style_by_line": {"dialogue": "koj_even_slow", "monologue": "koj_short", "short_line": "koj_short"}},
        "mar": {"method": "finetune", "checkpoint": checkpoint(os.path.join(tmp, "M"), ["mar_short", "mar_falling_even"]),
                "style_by_line": {"dialogue": "mar_short", "monologue": "mar_falling_even", "short_line": "mar_short"}},
    }


def script_of(lines, chars=None):
    return {"version": 1, "characters": chars or {"koj": {"name": "小次郎"}, "mar": {"name": "まりな"}, "narrator": {"name": "語り"}},
            "scenes": [{"id": "s1", "lines": lines}]}


class Text(unittest.TestCase):
    def test_reading_ruby_and_long_mark(self):
        self.assertEqual(vs.speech_text({"text": "大手を振る", "reading": "｜大手《おおて》を振る"}), "おおてを振る")
        self.assertEqual(vs.speech_text({"text": "ふぁ〜、眠い～"}), "ふぁー、眠いー")
        self.assertEqual(vs.speech_text({"text": "漢字《かんじ》だ"}), "かんじだ")

    def test_head_and_tail_marks_dropped(self):
        self.assertEqual(vs.speech_text({"text": "――そうか。"}), "そうか。")
        self.assertEqual(vs.speech_text({"text": "‥‥なに、誰だ！？"}), "なに、誰だ！？")
        self.assertEqual(vs.speech_text({"text": "……　まさか――"}), "まさか")
        self.assertEqual(vs.speech_text({"text": "（……急がないと――）"}), "（急がないと）")
        self.assertEqual(vs.speech_text({"text": "んくっ‥‥ん‥‥。"}), "んくっ‥‥ん‥‥。")  # inside the line they stay

    def test_nothing_to_say(self):
        for bad in ({}, {"text": None}, {"text": 5}, {"text": "……"}, {"text": "（――）"}, {"text": ""}):
            self.assertEqual(vs.speech_text(bad), "")

    def test_line_type(self):
        self.assertEqual(vs.line_type({"kind": "monologue", "text": "あ"}, "あ"), "monologue")
        self.assertEqual(vs.line_type({"kind": "dialogue", "text": "（まずいな）"}, "（まずいな）"), "monologue")
        self.assertEqual(vs.line_type({"kind": "dialogue", "text": "３か月だ。"}, "３か月だ。"), "short_line")
        self.assertEqual(vs.line_type({"kind": "dialogue", "text": "あぁぁ、ダメだぁっ！"}, "あぁぁ、ダメだぁっ！"), "dialogue")
        self.assertEqual(vs.letters("よせ。！？　"), 2)

    def test_caps(self):
        self.assertEqual(vs.cap_seconds(""), 3.0)
        self.assertEqual(vs.cap_seconds("あ" * 30), 13.0)
        self.assertEqual(vs.cap_tokens("あ" * 30), 163)
        self.assertEqual(vs.cap_tokens("あ" * 100_000), vs.MAX_TOKENS)


class Skip(unittest.TestCase):
    def reason(self, line, chars=None):
        return vs.skip_reason(line, chars or {}, set())

    def test_reasons(self):
        self.assertEqual(self.reason({"kind": "direction", "text": "暗転"}), "direction")
        self.assertEqual(self.reason({"text": "やあ", "voiceFile": "a.wav"}), "recorded")
        self.assertEqual(self.reason({"text": "やあ", "spoken": False}), "not spoken")
        self.assertEqual(self.reason({"text": "‥‥！？"}), "symbols only")
        self.assertEqual(self.reason({"text": None}), "symbols only")
        self.assertTrue(self.reason({"text": "ガチャッ。", "speaker": "narrator", "kind": "narration"}).startswith("sound word"))
        self.assertTrue(self.reason({"text": "どすん。", "speaker": "narrator", "sfx": "se01.wav"}).startswith("sound word"))
        self.assertTrue(self.reason({"text": "なんでもいい", "speaker": "sfx"}).startswith("sound word"))
        self.assertEqual(self.reason({"text": "メモ帳か‥‥。", "speaker": "koj", "sfx": "se01.wav"}), "")
        self.assertEqual(self.reason({"text": "フン。", "speaker": "koj"}), "")


class Plan(unittest.TestCase):
    def test_voices_by_kind_of_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = vs.Voices(choice(tmp), {"l7"})
            ref = os.path.join(tmp, "ref.wav")
            vs.fake_wav(ref, 1.0)
            chars = {"koj": {"voice": {"refAudio": "ref.wav", "refText": "参照"}}, "mar": {}, "narrator": {}, "n001": {"voice": {"refAudio": ref, "refText": "参照"}},
                     "kat": {}, "narrator-mar": {}}
            lines = [
                {"id": "l1", "speaker": "koj", "kind": "dialogue", "text": "依頼なら受けるさ。ただし条件がある。"},
                {"id": "l2", "speaker": "koj", "kind": "dialogue", "text": "よせ。"},
                {"id": "l3", "speaker": "koj", "kind": "monologue", "text": "（面倒な依頼を押しつけられたものだ。）"},
                {"id": "l4", "speaker": "mar", "kind": "monologue", "text": "（え？）"},
                {"id": "l5", "speaker": "narrator", "kind": "narration", "text": "十二月三日、昼。"},
                {"id": "l6", "speaker": "n001", "kind": "dialogue", "text": "どちらさまでしょうか。"},
                {"id": "l7", "speaker": "koj", "kind": "dialogue", "text": "この行は参照クローンで話す。"},
                {"id": "l8", "speaker": "kat", "kind": "dialogue", "text": "声の無い人物の行です。"},
                {"id": "l9", "speaker": "narrator-mar", "kind": "narration", "text": "まりなは歩き出した。"},
                {"id": "l10", "speaker": "koj", "text": "録音あり", "voiceFile": "k.wav"},
                {"id": "l11", "speaker": "narrator", "text": "ガチャッ。"},
            ]
            p = vs.build_plan(script_of(lines, chars), tmp, v)
            got = {i["id"]: (i["type"], i["voice"].get("speaker") or i["voice"]["method"]) for i in p["items"]}
            self.assertEqual(got, {"l1": ("dialogue", "koj_even_slow"), "l2": ("short_line", "koj_short"), "l3": ("monologue", "koj_short"),
                                   "l4": ("monologue", "mar_falling_even"), "l5": ("narration", "koj_even_slow"), "l6": ("dialogue", "clone"),
                                   "l7": ("dialogue", "clone"), "l9": ("narration", "koj_even_slow")})
            self.assertEqual([e["id"] for e in p["errors"]], ["l8"])
            self.assertEqual(p["skipped"], {"recorded": 1, "sound word": 1})
            self.assertEqual([i["id"] for i in p["items"]], ["l1", "l2", "l3", "l4", "l5", "l6", "l7", "l9"])

    def test_cache_key_follows_text_and_voice(self):
        a = {"method": "finetune", "model": "D:/k", "modelSize": 1, "speaker": "koj_short"}
        k = vs.cache_key("よせ。", a, "Japanese")
        self.assertEqual(k, vs.cache_key("よせ。", dict(a, extra="x"), "Japanese"))
        self.assertNotEqual(k, vs.cache_key("よせ！", a, "Japanese"))
        self.assertNotEqual(k, vs.cache_key("よせ。", dict(a, speaker="koj_even_slow"), "Japanese"))
        self.assertNotEqual(k, vs.cache_key("よせ。", dict(a, modelSize=2), "Japanese"))
        # a take: a key of its own; take 0 is the key made before takes existed
        self.assertEqual(k, vs.cache_key("よせ。", a, "Japanese", 0))
        k1, k2 = vs.cache_key("よせ。", a, "Japanese", 1), vs.cache_key("よせ。", a, "Japanese", 2)
        self.assertEqual(len({k, k1, k2}), 3)
        self.assertIsNone(vs.take_seed(k1, 0))
        self.assertEqual(vs.take_seed(k1, 1), int(k1[:8], 16))
        self.assertEqual(vs.take_seed("zz", 3), 3)
        self.assertRegex(k, r"^[0-9a-f]{64}$")

    def test_hostile_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = vs.Voices(choice(tmp))
            for bad in (None, [], "x", {}, {"scenes": 5}, {"scenes": [None, 3, {"lines": 7}, {"lines": [None, 4, "x"]}]}):
                p = vs.build_plan(bad, tmp, v)
                self.assertEqual(p["items"], [])
            lines = [
                {"id": "../../evil", "speaker": "koj", "text": "外へ書こうとする。"},
                {"id": 7, "speaker": "koj", "text": "番号の id。"},
                {"id": "a", "speaker": "koj", "text": "一つ目の行です。"},
                {"id": "a", "speaker": "koj", "text": "同じ id の行です。"},
                {"id": "b", "speaker": "koj", "text": "あ" * (vs.MAX_TEXT + 1)},
                {"id": "c", "speaker": None, "text": "話者が無い行です。"},
                {"id": "d", "speaker": ["koj"], "text": "話者がリストの行です。"},
                {"id": "e", "speaker": "koj", "text": "読みが数", "reading": 5},
            ]
            p = vs.build_plan(script_of(lines), tmp, v)
            self.assertEqual([i["id"] for i in p["items"]], ["a", "e"])
            self.assertEqual(len(p["errors"]), 6)

    def test_bad_voice_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            line = {"id": "a", "speaker": "koj", "kind": "dialogue", "text": "依頼なら受けるさ。ただし条件がある。"}
            c = choice(tmp)
            c["koj"]["style_by_line"]["dialogue"] = "nobody"
            c["mar"]["checkpoint"] = checkpoint(os.path.join(tmp, "B"), ["x"], kind="base")
            for bad in (None, [], {}, {"koj": 5}, {"koj": {"method": "finetune"}}, {"koj": {"method": "finetune", "checkpoint": os.path.join(tmp, "none")}}, c):
                v = vs.Voices(bad)
                self.assertIn("error", v.for_line(line, "dialogue", {}, tmp))
                self.assertIn("error", v.for_line(dict(line, speaker="narrator"), "dialogue", {}, tmp) if bad is not c else {"error": 1})
                self.assertIn("error", v.for_line(dict(line, speaker="mar"), "dialogue", {}, tmp))
            self.assertIn("error", vs.Voices(c).clone("n001", {"n001": {"voice": {"refAudio": "missing.wav", "refText": "x"}}}, tmp))


class Gpu(unittest.TestCase):
    def test_state(self):
        self.assertEqual(vs.gpu_state("16, 5410, 16303\n0, 0, 8000\n"), (16, 5410, 16303))
        for bad in ("", None, "x", "1, 2", "a, b, c", "5, 5, 0", "-1, 5, 100"):
            self.assertIsNone(vs.gpu_state(bad))

    def test_wait_reason(self):
        self.assertEqual(vs.gpu_wait_reason([(10, 5400, 16303)] * 3, 9000, 60), "")
        self.assertIn("free", vs.gpu_wait_reason([(10, 5400, 16303), (0, 9000, 16303)], 9000, 60))
        self.assertIn("in use", vs.gpu_wait_reason([(90, 1000, 16303), (80, 1000, 16303)], 9000, 60))
        self.assertEqual(vs.gpu_wait_reason([(100, 1000, 16303), (0, 1000, 16303), None], 9000, 60), "")
        self.assertEqual(vs.gpu_wait_reason([None, None], 9000, 60), "")
        self.assertEqual(vs.gpu_wait_reason([], 9000, 60), "")

    def test_batches(self):
        b = vs.plan_batches([5, 100, 6, 7, 300, 8], 4, 400)
        self.assertEqual(sorted(i for g in b for i in g), [0, 1, 2, 3, 4, 5])
        self.assertEqual(b, [[0, 2, 3, 5], [1], [4]])
        self.assertEqual(vs.plan_batches([], 8, 100), [])
        self.assertEqual(vs.plan_batches([10_000], 0, 1), [[0]])
        self.assertTrue(all(len(g) <= vs.MAX_BATCH for g in vs.plan_batches([1] * 100, 10_000, 10**9)))

    def test_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "x.lock")
            a, b = vs.Lock(p), vs.Lock(p)
            self.assertTrue(a.acquire(0))
            self.assertFalse(b.acquire(0.1))
            a.release()
            self.assertTrue(b.acquire(0))
            old = os.path.getmtime(p) - 5000
            os.utime(p, (old, old))        # the holder died long ago
            c = vs.Lock(p, stale=900)
            self.assertTrue(c.acquire(0))
            c.release()
            self.assertFalse(os.path.exists(p))
            b.held = False


class Files(unittest.TestCase):
    def test_wav_seconds_of_bad_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "a.wav")
            self.assertEqual(vs.wav_seconds(p), 0.0)
            for junk in (b"", b"RIFF", b"RIFF\xff\xff\xff\xffWAVEfmt ", os.urandom(200)):
                with open(p, "wb") as f:
                    f.write(junk)
                self.assertEqual(vs.wav_seconds(p), 0.0)
            vs.fake_wav(p, 0.5)
            self.assertAlmostEqual(vs.wav_seconds(p), 0.5, places=2)

    def test_stem(self):
        self.assertEqual(vs.stem_of("E:/x/eve2.ep02.fcscript.json"), "eve2.ep02")
        self.assertEqual(vs.stem_of("第二話.json"), "___")
        self.assertEqual(vs.stem_of(""), "script")

    def test_run_with_the_fake_synthesizer_and_the_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "choice.json"), "w", encoding="utf-8") as f:
                json.dump(choice(tmp), f)
            lines = [
                {"id": "a1", "speaker": "koj", "kind": "dialogue", "text": "依頼なら受けるさ。ただし条件がある。"},
                {"id": "a2", "speaker": "koj", "kind": "dialogue", "text": "よせ。"},
                {"id": "a3", "speaker": "mar", "kind": "monologue", "text": "（急がないと。）"},
                {"id": "a4", "speaker": "koj", "kind": "dialogue", "text": "よせ。"},
                {"id": "a5", "speaker": "narrator", "kind": "narration", "text": "‥‥。"},
            ]
            sp = os.path.join(tmp, "t.ep01.fcscript.json")
            with open(sp, "w", encoding="utf-8") as f:
                json.dump(script_of(lines), f, ensure_ascii=False)
            out = os.path.join(tmp, "out")
            args = ["--script", sp, "--out", out, "--voice-choice", os.path.join(tmp, "choice.json"), "--refs", os.path.join(tmp, "none.json"),
                    "--voices-dir", tmp, "--root", tmp, "--python", sys.executable, "--fake", "--ignore-gpu", "--lock", os.path.join(tmp, "l.lock")]
            self.assertEqual(vs.main(args), 0)
            with open(os.path.join(out, "t.ep01.synth.json"), encoding="utf-8") as f:
                r = json.load(f)
            self.assertEqual(r["counts"]["lines"], 4)
            self.assertEqual(r["counts"]["synthesized"], 4)
            self.assertEqual(r["counts"]["skipped"], {"symbols only": 1})
            self.assertTrue(all(os.path.isfile(os.path.join(out, "t.ep01", f"a{i}.wav")) for i in (1, 2, 3, 4)))
            rows = {x["id"]: x for x in r["lines"]}
            self.assertEqual(rows["a2"]["key"], rows["a4"]["key"])      # the same text in the same voice: one file
            self.assertEqual(rows["a3"]["voice"]["speaker"], "mar_falling_even")
            self.assertFalse(os.path.exists(os.path.join(tmp, "l.lock")))
            # again: everything from the cache; one text changed: that line only
            self.assertEqual(vs.main(args), 0)
            with open(os.path.join(out, "t.ep01.synth.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["counts"]["synthesized"], 0)
            lines[0]["text"] = "依頼なら受ける。"
            with open(sp, "w", encoding="utf-8") as f:
                json.dump(script_of(lines), f, ensure_ascii=False)
            self.assertEqual(vs.main(args), 0)
            with open(os.path.join(out, "t.ep01.synth.json"), encoding="utf-8") as f:
                c = json.load(f)["counts"]
            self.assertEqual((c["synthesized"], c["cached"]), (1, 3))
            # another take of two lines: made again under keys of their own, the usual files are not touched
            r0 = {x["id"]: x["key"] for x in json.load(open(os.path.join(out, "t.ep01.synth.json"), encoding="utf-8"))["lines"]}
            out2 = os.path.join(tmp, "out2")
            args2 = [x if x != out else out2 for x in args] + ["--take", "2", "--only", "a1,a2"]
            self.assertEqual(vs.main(args2), 0)
            with open(os.path.join(out2, "t.ep01.synth.json"), encoding="utf-8") as f:
                r2 = json.load(f)
            self.assertEqual(r2["take"], 2)
            self.assertEqual(r2["counts"]["synthesized"], 2)
            for row in r2["lines"]:
                self.assertEqual(row["take"], 2)
                self.assertNotEqual(row["key"], r0[row["id"]])
            self.assertEqual(vs.main(args + ["--take", "100"]), 2)
            self.assertEqual(vs.main(args + ["--take", "-1"]), 2)

    def test_unreadable_inputs_give_a_code_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.fcscript.json")
            with open(bad, "w", encoding="utf-8") as f:
                f.write("{not json")
            with open(os.path.join(tmp, "choice.json"), "w", encoding="utf-8") as f:
                json.dump(choice(tmp), f)
            base = ["--out", os.path.join(tmp, "o"), "--dry-run", "--lock", os.path.join(tmp, "l.lock")]
            self.assertEqual(vs.main(["--script", bad, "--voice-choice", os.path.join(tmp, "choice.json")] + base), 1)
            self.assertEqual(vs.main(["--script", bad, "--voice-choice", os.path.join(tmp, "missing.json")] + base), 1)
            self.assertEqual(vs.main(["--script", os.path.join(tmp, "no*.json"), "--voice-choice", bad] + base), 2)


if __name__ == "__main__":
    unittest.main()
