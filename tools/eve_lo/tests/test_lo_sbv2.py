"""Tests for tools/eve_lo/lo_train_data.py (text, audio, selection) and lo_sbv2_synth.py (style choice, jobs,
protocol with a stub engine).

Run:  python -m unittest discover -s tools/eve_lo/tests -p "test_lo_sbv2*.py"
Only invented lines are used; nothing of the game. No engine, no GPU: the engine is replaced by a stub package.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import lo_sbv2_synth as S  # noqa: E402
import lo_train_data as T  # noqa: E402

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None


class CleanText(unittest.TestCase):
    def test_brackets_quotes_and_markers_go_punctuation_stays(self):
        t, flags = T.clean_text("（どうしよう‥‥）「わかった」／それで？　うん！")
        self.assertEqual(t, "どうしよう……わかった、それで？うん！")
        self.assertIn("inner_voice", flags)

    def test_gaiji_names_and_readings(self):
        t, flags = T.clean_text("SNAKE、ＥＶＥは３日で", [("ＥＶＥ", "イブ"), ("３日", "ミッカ")])
        self.assertEqual(t, "スネーク、イブはミッカで")
        self.assertNotIn("latin_or_digit", flags)

    def test_unread_latin_and_nonspeech_are_flagged(self):
        self.assertIn("latin_or_digit", T.clean_text("ＸＹＺだ")[1])
        self.assertIn("nonspeech", T.clean_text("あははは")[1])
        self.assertIn("no_words", T.clean_text("……！？")[1])

    def test_opening_pause_dropped_and_ruby_read(self):
        t, _ = T.clean_text("……｜明日《あした》だ――")
        self.assertEqual(t, "あしただ…")

    def test_hostile_length_is_capped(self):
        t, _ = T.clean_text("あ" * 10000)
        self.assertLessEqual(len(t), 400)


class Readings(unittest.TestCase):
    def test_split_into_replacements_and_dictionary(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.json")
            with io.open(p, "w", encoding="utf-8") as f:
                json.dump({"words": {"ＥＶＥ": {"reading": "いぶ", "confidence": "高"},
                                     "架空": {"reading": "かくう", "confidence": "中"},
                                     "謎語": {"reading": "なぞご", "confidence": "低"},
                                     "１日": {"reading": "", "confidence": "高"}}}, f, ensure_ascii=False)
            rep, dic = T.load_readings(p)
        self.assertEqual(rep, [("ＥＶＥ", "イブ")])
        self.assertEqual(dic, {"架空": "カクウ"})
        self.assertEqual(T.asr_text("架空の話", dic), "カクウの話")

    def test_missing_file_is_empty(self):
        self.assertEqual(T.load_readings("Z:/does/not/exist.json"), ([], {}))


@unittest.skipIf(np is None, "numpy needed")
class Audio(unittest.TestCase):
    def tone(self, parts, rate=18900):
        out = []
        for kind, s in parts:
            n = int(rate * s)
            out.append(np.zeros(n) if kind == "sil" else 0.3 * np.sin(np.arange(n) * 2 * np.pi * 220 / rate))
        return np.concatenate(out)

    def test_trim_and_inner_gap(self):
        x = self.tone([("sil", 0.5), ("v", 1.0), ("sil", 1.2), ("v", 1.0), ("sil", 0.4)])
        an = T.analyse(x, 18900)
        self.assertGreaterEqual(an["gap_s"], 1.1)
        self.assertAlmostEqual(an["start"] / 18900, 0.5 - T.PAD_S, delta=0.02)

    def test_all_zero(self):
        self.assertTrue(T.analyse(np.zeros(12096), 18900)["all_zero"])
        self.assertTrue(T.analyse(np.zeros(0), 18900)["all_zero"])

    def test_write_clip_is_44k_peak_safe(self):
        try:
            import soxr  # noqa: F401
        except ImportError:
            self.skipTest("soxr needed")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.wav")
            gain, dur = T.write_clip(self.tone([("v", 2.0)]) * 3.0, 18900, p)
            with wave.open(p) as w:
                self.assertEqual(w.getframerate(), 44100)
                y = np.frombuffer(w.readframes(w.getnframes()), "<i2") / 32768
            self.assertLess(float(np.max(np.abs(y))), 0.75)
            self.assertAlmostEqual(dur, 2.0, delta=0.01)


class Selection(unittest.TestCase):
    def row(self, **kw):
        r = {"id": "X", "code": "KYO", "wav": "KYO/X.wav", "exclude": [], "asr": {"ok": True},
             "g2p": {"phones": "_ a _", "ph_dist": 0.05}}
        r.update(kw)
        return r

    def test_usable_reasons(self):
        self.assertEqual(T.usable(self.row()), (True, ""))
        self.assertEqual(T.usable(self.row(exclude=["silent"]))[1], "silent")
        self.assertEqual(T.usable(self.row(asr={"ok": False}))[1], "asr_mismatch")
        self.assertEqual(T.usable(self.row(asr=None))[1], "asr_pending")
        self.assertEqual(T.usable(self.row(g2p={"phones": "a", "ph_dist": 0.6}))[1], "g2p_vs_heard")

    def test_styles_and_rare_merge(self):
        self.assertEqual(T.style_of({"code": "KYO", "emotion": "calm"}), "Neutral")
        self.assertEqual(T.style_of({"code": "KYO", "emotion": "angry"}), "Tense")
        self.assertEqual(T.style_of({"code": "MON", "emotion": "angry"}), "Neutral")
        self.assertEqual(T.merge_rare({"Neutral": 3, "Sad": 9, "Happy": 2}), {"Neutral": "Neutral", "Sad": "Sad", "Happy": "Neutral"})

    def test_sbv2_phones_to_openjtalk(self):
        self.assertEqual(T.sbv2_to_ojt(["_", "k", "o:", "q", "t", "o", ".", "_"]), ["k", "o", "cl", "t", "o"])

    def test_error_run_finds_a_misread_word(self):
        heard = "s o sh i t e m e m o r i i o m o cl t e".split()      # a word said differently in the recording
        text = "s o sh i t e k i o k u o m o cl t e".split()
        self.assertGreaterEqual(T.max_error_run(heard, text), T.MAX_ERR_RUN)
        self.assertLess(T.max_error_run("a k a i u m i g a m i e r u".split(), "a k a i u m u g a m i e t u".split()), T.MAX_ERR_RUN)
        self.assertEqual(T.max_error_run([], list("abc")), 3)

    def test_output_inside_repo_refused(self):
        with self.assertRaises(ValueError):
            T.guard(os.path.join(HERE, "x.json"))


class SynthPure(unittest.TestCase):
    SMAP = {"KYO": {"calm": "Neutral", "sad": "Sad", "angry": "Tense", "whisper": "Whisper"}}

    def test_style_single_speaker(self):
        st = {"Neutral": 0, "Sad": 1, "Tense": 2}
        self.assertEqual(S.resolve_style({"emotion": "sad", "emotionIntensity": 3}, "KYO", st, self.SMAP), ("Sad", 2.2))
        self.assertEqual(S.resolve_style({"emotion": "calm"}, "KYO", st, self.SMAP), ("Neutral", 1.0))
        self.assertEqual(S.resolve_style({"emotion": "whisper"}, "KYO", st, self.SMAP), ("Neutral", 1.0))  # no Whisper style
        self.assertEqual(S.resolve_style({"emotion": "sad", "emotionIntensity": "x"}, "KYO", st, self.SMAP), ("Sad", 1.0))
        self.assertEqual(S.resolve_style({"style": "Tense", "styleWeight": 99}, "KYO", st, self.SMAP), ("Tense", 1.0))

    def test_style_multi_speaker(self):
        st = {"Neutral": 0, "KYO_Sad": 1, "KEN_Sad": 2}
        self.assertEqual(S.resolve_style({"emotion": "sad", "emotionIntensity": 2}, "KYO", st, self.SMAP), ("KYO_Sad", 1.6))
        self.assertEqual(S.resolve_style({"emotion": "angry"}, "KYO", st, self.SMAP), ("Neutral", 1.0))
        st = {"ADO_Neutral": 0, "KEN_Neutral": 1, "KYO_Neutral": 2, "KYO_Sad": 3}
        self.assertEqual(S.resolve_style({"emotion": "calm"}, "KYO", st, self.SMAP), ("KYO_Neutral", 1.0))
        self.assertEqual(S.resolve_style({"style": "Neutral"}, "KEN", st, self.SMAP), ("KEN_Neutral", 1.0))
        self.assertEqual(S.resolve_style({"emotion": "sad"}, "KEN", st, self.SMAP), ("KEN_Neutral", 1.0))

    def test_speaker_and_text(self):
        self.assertEqual(S.speaker_code("kyoko", {"KYO": 0, "KEN": 1}), "KYO")
        self.assertIsNone(S.speaker_code("nobody", {"KYO": 0, "KEN": 1}))
        self.assertEqual(S.speaker_code(None, {"KYO": 0}), "KYO")
        self.assertEqual(S.spoken_text({"text": "x", "reading": "｜架空《かくう》の（話）‥"}), "かくうの話…")

    def test_jobs_from_script(self):
        script = {"scenes": [{"lines": [
            {"id": "a/1", "speaker": "kyoko", "text": "こんにちは", "emotion": "sad", "emotionIntensity": 2},
            {"id": "b", "speaker": "kyoko", "text": "録音", "voiceFile": "x.wav"},
            {"id": "c", "speaker": "other", "text": "べつ"},
            {"id": "d", "speaker": "kyoko", "text": "……"},
            "junk"]}, "junk"]}
        jobs = S.jobs_from_script(script, {"kyoko"}, "OUT")
        self.assertEqual([j["id"] for j in jobs], ["a/1"])
        self.assertEqual(jobs[0]["emotion"], "sad")
        self.assertTrue(jobs[0]["out"].endswith("a_1.wav"))


class SynthInstruct(unittest.TestCase):
    def test_parse_instruct(self):
        self.assertEqual(S.parse_instruct("sbv2:style=KYO_Sad;w=4.5;split=60;centre=engine"),
                         {"style": "KYO_Sad", "w": 4.5, "split": 60, "centre": "engine"})
        self.assertEqual(S.parse_instruct("怒って"), {})
        self.assertEqual(S.parse_instruct(None), {})
        self.assertEqual(S.parse_instruct("sbv2:style=../x;w=99;split=-1;centre=bad"), {"w": 1.0, "split": 0})

    def test_instruct_style_wins_and_stays_with_its_speaker(self):
        st = {"ADO_Neutral": 0, "KYO_Neutral": 1, "KYO_Sad": 2, "KEN_Neutral": 3}
        self.assertEqual(S.resolve_style({"instruct": "sbv2:style=KYO_Sad;w=5"}, "KYO", st, {}), ("KYO_Sad", 5.0))
        self.assertEqual(S.resolve_style({"instruct": "sbv2:style=KYO_Neutral;w=5"}, "KYO", st, {}), ("KYO_Neutral", 1.0))
        # another speaker's style is never used
        self.assertEqual(S.resolve_style({"instruct": "sbv2:style=KYO_Sad;w=5"}, "KEN", st, {}), ("KEN_Neutral", 1.0))
        self.assertEqual(S.resolve_style({"instruct": "sbv2:style=Nope;w=5"}, "KYO", st, {}), ("KYO_Neutral", 1.0))

    def test_split_text(self):
        self.assertEqual(S.split_text("短い。", 60), "短い。")
        t = "あ" * 40 + "。" + "い" * 40 + "！" + "う" * 10 + "？"
        self.assertEqual(S.split_text(t, 60).split("\n"), ["あ" * 40 + "。", "い" * 40 + "！" + "う" * 10 + "？"])
        self.assertEqual(S.split_text("え" * 100, 60), "え" * 100)   # no sentence end: unchanged
        self.assertEqual(S.split_text(t, 0), t)

    @unittest.skipIf(np is None, "numpy needed")
    def test_centred_vector(self):
        vec = np.array([[0.0, 0.0], [1.0, 1.0], [2.0, 1.0]])
        st = {"ADO_Neutral": 0, "KYO_Neutral": 1, "KYO_Sad": 2}
        self.assertEqual(S.centred_vector(vec, st, 2, 3.0).tolist(), [4.0, 1.0])      # around KYO_Neutral
        self.assertEqual(S.centred_vector(vec, {"Neutral": 0, "Sad": 2}, 2, 2.0).tolist(), [4.0, 2.0])  # engine's rule


class VoicePlan(unittest.TestCase):
    def test_plan(self):
        import lo_sbv2_voice_plan as VP

        script = {"characters": {"kyoko": {"name": "杏子"}}, "scenes": [
            {"pov": "kyoko", "lines": [
                {"id": "1", "speaker": "kyoko", "text": "どうして？"},
                {"id": "2", "speaker": "narrator", "text": "地の文。"},
                {"id": "3", "speaker": "kyoko", "text": "録音", "voiceFile": "x.wav"},
                {"id": "4", "speaker": "kyoko", "text": "……", "spoken": False},
                {"id": "5", "speaker": "nobody", "text": "だれ", "voiceFile": "y.wav"},
                {"id": "6", "speaker": "kyoko", "text": "（心の声）"}]}]}
        labels = {"1": {"label": "question", "intensity": 3}, "2": {"label": "calm", "intensity": 1},
                  "3": {"label": "angry", "intensity": 3}, "6": {"label": "whisper", "intensity": 1, "tone": "sad"}}
        styles = {"KYO_Neutral", "KYO_Question", "KYO_Whisper", "ADO_Neutral"}
        rep = VP.apply(script, labels, styles, {"kyoko": "KYO"}, {"narrator": "kyoko"},
                       {"default": 4, "question": 5, "whisper": 3}, split=0)
        lines = {l["id"]: l for l in script["scenes"][0]["lines"]}
        self.assertEqual(lines["1"]["instruct"], "sbv2:style=KYO_Question;w=5;split=0;centre=speaker")
        self.assertEqual(lines["2"]["instruct"], "sbv2:style=KYO_Neutral;w=1;split=0;centre=speaker")
        self.assertEqual(lines["6"]["instruct"], "sbv2:style=KYO_Whisper;w=3;split=0;centre=speaker")
        self.assertNotIn("instruct", lines["3"])
        self.assertNotIn("emotion", lines["3"])           # recorded: untouched
        self.assertNotIn("instruct", lines["4"])
        self.assertEqual(script["characters"]["narrator"]["voice"], {"speaker": "KYO"})
        self.assertEqual(script["characters"]["kyoko"], {"name": "杏子", "voice": {"speaker": "KYO"}})
        self.assertNotIn("nobody", script["characters"])
        self.assertEqual(rep["missing"], {})

    def test_missing_code_is_reported(self):
        import lo_sbv2_voice_plan as VP

        script = {"scenes": [{"pov": "snake", "lines": [{"id": "1", "speaker": "stranger", "text": "やあ"}]}]}
        rep = VP.apply(script, {}, {"KEN_Neutral"}, {"snake": "KEN"}, {}, {})
        self.assertEqual(rep["missing"], {"stranger": 1})

    def test_weight_bounds(self):
        import lo_sbv2_voice_plan as VP

        self.assertEqual(VP.weight_for("sad", 3, {"sad": 5}, 0.5, 3, 5), 5)
        self.assertEqual(VP.weight_for("sad", 1, {"sad": 5}, 0.5, 3, 5), 4.5)
        self.assertEqual(VP.weight_for("whisper", 1, {"whisper": 3}, 0.5, 3, 5), 3)
        self.assertEqual(VP.weight_for("x", "bad", {"default": "junk"}, 0.5, 3, 5), 4.0)


STUB_TTS = '''
import numpy as np
class TTSModel:
    def __init__(self, st, cfg, sv, device="cpu"):
        pass
    def load(self):
        pass
    def infer(self, text, **kw):
        if "ERR" in text:
            raise RuntimeError("boom")
        return 44100, (np.zeros(4410) + 100).astype(np.int16)
'''


@unittest.skipIf(np is None, "numpy needed")
class SynthProtocol(unittest.TestCase):
    def test_stub_engine_run(self):
        try:
            import soundfile  # noqa: F401
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("soundfile and torch needed for the protocol test")
        with tempfile.TemporaryDirectory() as d:
            pkg = os.path.join(d, "style_bert_vits2")
            os.makedirs(os.path.join(pkg, "nlp"))
            for f, body in (("__init__.py", ""), ("constants.py", "class Languages:\n    JP = 'JP'\n"),
                            ("tts_model.py", STUB_TTS),
                            (os.path.join("nlp", "__init__.py"), "class bert_models:\n    @staticmethod\n    def load_model(*a):\n        pass\n"
                             "    @staticmethod\n    def load_tokenizer(*a):\n        pass\n")):
                with io.open(os.path.join(pkg, f), "w", encoding="utf-8") as fh:
                    fh.write(body)
            md = os.path.join(d, "m")
            os.makedirs(md)
            with io.open(os.path.join(md, "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"data": {"spk2id": {"KYO": 0}, "style2id": {"Neutral": 0, "Sad": 1}}}, fh)
            open(os.path.join(md, "m_e1_s10.safetensors"), "wb").close()
            jobs = os.path.join(d, "j.jsonl")
            with io.open(jobs, "w", encoding="utf-8") as fh:
                for j in ({"id": "1", "text": "こんにちは", "out": os.path.join(d, "o", "1.wav"), "speaker": "kyoko", "emotion": "sad"},
                          {"id": "2", "text": "ERR", "out": os.path.join(d, "o", "2.wav")},
                          {"id": "3", "text": "だれ", "out": os.path.join(d, "o", "3.wav"), "speaker": "nobody"}):
                    fh.write(json.dumps(j, ensure_ascii=False) + "\n")
                fh.write("not json\n")
            env = dict(os.environ, SBV2_ROOT=d, CUDA_VISIBLE_DEVICES="")
            r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(HERE, "..", "lo_sbv2_synth.py"), "--jobs", jobs,
                                "--model", md, "--dict", "", "--device", "cpu"], capture_output=True, text=True,
                               encoding="utf-8", env=env, timeout=300)
            ev = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
            by = {e.get("id"): e for e in ev if "id" in e}
            self.assertTrue(by["1"].get("ok"), r.stderr[-2000:])
            self.assertEqual(by["1"]["style"], "Sad")
            self.assertIn("error", by["2"])
            self.assertIn("not in the model", by["3"]["error"])
            self.assertIn("error", by["line4"])
            self.assertEqual(ev[-1], {"done": True, "ok": 1, "failed": 2, "loadSeconds": ev[-1]["loadSeconds"]})
            self.assertTrue(os.path.isfile(os.path.join(d, "o", "1.wav")))


if __name__ == "__main__":
    unittest.main()
