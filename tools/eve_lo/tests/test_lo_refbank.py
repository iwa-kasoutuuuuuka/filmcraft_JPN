"""Tests for tools/eve_lo/lo_refbank.py (pool, plan, select, apply). Invented lines only; nothing of the game.

Run:  python -m unittest discover -s tools/eve_lo/tests -p "test_lo_refbank.py"
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import lo_refbank as B  # noqa: E402


def clip(key, label, dur, ttype="statement", cluster="KYO-c1", code="KYO", scene="s1", no=0, **kw):
    c = {"key": key, "stem": key.upper(), "code": code, "wav": key + ".wav", "text": "テストの文です" + {"question": "？", "exclaim": "！"}.get(ttype, ""),
         "scene": scene, "no": no, "label": label, "intensity": 1, "tone": None, "cluster": cluster, "dur_s": dur,
         "text_type": ttype, "asr": {}, "mora_rate": 5.0, "dyn_db": 25.0, "f0_med_hz": 340.0, "range_st": 7.0,
         "voiced_ratio": 0.5, "final_dir": "flat"}
    c.update(kw)
    return c


def entry(i, label, secs=7.0, ttype="statement", hz=340.0, fd="flat", rate=5.0, dyn=25.0, code="KYO", inten=1, flags=None):
    return {"id": i, "code": code, "label": label, "intensity": inten, "seconds": secs, "text_type": ttype, "f0_med_hz": hz,
            "final_dir": fd, "mora_rate": rate, "dyn_db": dyn, "wav": i + ".wav", "refText": "テスト", "flags": flags or []}


def bank(entries):
    return {"entries": entries, "targets": {"_all": {"mora_rate": 5.0, "dyn_db": 25.0, "sd_rate": 1.5, "sd_dyn": 4.0},
                                            "calm": {"mora_rate": 4.5, "dyn_db": 26.0}, "tense": {"mora_rate": 7.0, "dyn_db": 22.0}}}


class TextTest(unittest.TestCase):
    def test_types(self):
        self.assertEqual(B.text_type("（心の声……）"), "inner")
        self.assertEqual(B.text_type("本当？"), "question")
        self.assertEqual(B.text_type("えっ！？"), "surprise")
        self.assertEqual(B.text_type("待って！"), "exclaim")
        self.assertEqual(B.text_type("そうね……"), "trailing")
        self.assertEqual(B.line_type("そうね……"), "statement")

    def test_ref_text(self):
        self.assertEqual(B.ref_text("（でも‥‥ちがう）"), "でも……ちがう")
        self.assertEqual(B.join_texts(["はい", "そう？"]), "はい。そう？")


class PoolTest(unittest.TestCase):
    def test_exclusions(self):
        feats = [
            {"code": "KYO", "use": 1, "key": "a", "wav": "x/A_1_ch01.wav", "text": "テストです", "dur_s": 5.0},
            {"code": "KYO", "use": 1, "key": "b", "wav": "x/B_1_ch01.wav", "text": "テストです", "dur_s": 5.0},
            {"code": "KYO", "use": 1, "key": "c", "wav": "x/C_1_ch01.wav", "text": "テストです", "dur_s": 5.0},
            {"code": "KYO", "use": 1, "key": "d", "wav": "x/D_1_ch01.wav", "text": "テストです", "dur_s": 5.0},
            {"code": "KYO", "use": 0, "key": "e", "wav": "x/E_1_ch01.wav", "text": "テストです", "dur_s": 5.0},
            {"code": "MON", "use": 1, "key": "f", "wav": "x/F_1_ch01.wav", "text": "テストです", "dur_s": 5.0},
            "junk",
        ]
        rec = {k.upper(): {"lineId": k, "label": "calm", "intensity": 2} for k in "abcde"}
        rec["bad"] = "junk"
        good = {"ph": ["t", "e"], "word_ph": ["t", "e"], "whisper": "テストです"}
        asr = {"A_1_CH01": good, "B_1_CH01": good, "C_1_CH01": {"ph": ["a"], "word_ph": ["t", "e", "s", "u"], "whisper": "全然"}}
        dist = lambda a, b: 0.0 if a == b else 1.0  # noqa: E731
        ed = lambda a, b: 0 if a == b else max(len(a), len(b))  # noqa: E731
        pool, why = B.build_pool(feats, rec, {}, asr, {"B_1_CH01"}, dist, ed)
        self.assertEqual([p["key"] for p in pool], ["a"])
        self.assertEqual(pool[0]["intensity"], 2)
        self.assertEqual(why["KYO"], {"multi_utterance": 1, "asr_mismatch": 1, "no_asr": 1, "unusable": 1})


class PlanTest(unittest.TestCase):
    def test_singles_and_joins_never_cross_emotions(self):
        pool = [clip("s1", "calm", 6.0), clip("t1", "tense", 2.5, no=1), clip("t2", "tense", 2.5, no=2),
                clip("c1", "calm", 2.0, no=3), clip("x1", "sad", 0.5, no=4), clip("big", "calm", 20.0)]
        plan = B.plan_entries(pool)
        kinds = sorted((e["kind"], e["label"], len(e["parts"])) for e in plan)
        self.assertEqual(kinds, [("joined", "tense", 2), ("single", "calm", 1)])
        for e in plan:
            self.assertEqual(len({p["label"] for p in e["parts"]}), 1)
            self.assertTrue(e["id"].startswith("kyo2-" + e["label"] + "-"))

    def test_join_keeps_questions_together(self):
        pool = [clip("q1", "question", 2.5, "question", no=1), clip("s1", "question", 2.5, no=2),
                clip("q2", "question", 2.5, "question", no=3), clip("s2", "question", 2.5, no=4)]
        plan = B.plan_entries(pool)
        qs = [e for e in plan if e["text_type"] == "question"]
        self.assertEqual(len(qs), 1)
        self.assertEqual({p["key"] for p in qs[0]["parts"]}, {"q1", "q2"})

    def test_ids_stable(self):
        a = B.plan_entries([clip("s1", "calm", 6.0)])[0]["id"]
        b = B.plan_entries([clip("s1", "calm", 6.0)])[0]["id"]
        self.assertEqual(a, b)


class SelectTest(unittest.TestCase):
    def test_emotion_first_then_prosody(self):
        b = bank([entry("calm-slow", "calm", rate=4.5, dyn=26.0), entry("calm-fast", "calm", rate=8.0, dyn=19.0),
                  entry("neu", "neutral"), entry("ken", "calm", code="KEN")])
        c = B.select("l1", "KYO", "calm", 1, None, "静かな文です。", b)
        self.assertEqual(c["id"], "calm-slow")
        self.assertFalse(c["fallback"])

    def test_fallback_and_none(self):
        b = bank([entry("neu", "neutral")])
        c = B.select("l1", "KYO", "happy", 1, None, "文", b)
        self.assertEqual(c["id"], "neu")
        self.assertTrue(c["fallback"])
        self.assertIsNone(B.select("l1", "KEN", "happy", 1, None, "文", b))
        self.assertIsNone(B.select("l1", "KYO", "happy", 1, None, "文", {"entries": "junk"}))

    def test_question_direction_follows_hash(self):
        b = bank([entry("q-rise", "question", ttype="question", fd="rise", hz=360),
                  entry("q-flat", "question", ttype="question", fd="flat", hz=360),
                  entry("q-low", "question", ttype="question", fd="rise", hz=250)])
        seen = set()
        for i in range(40):
            c = B.select(f"line{i}", "KYO", "question", 1, None, "本当なの？", b)
            self.assertNotEqual(c["id"], "q-low")
            self.assertEqual(c["id"] == "q-rise", c["wantRise"])
            seen.add(c["id"])
        self.assertEqual(seen, {"q-rise", "q-flat"})

    def test_non_rising_question_may_take_a_plain_reference(self):
        b = bank([entry("q-rise", "question", ttype="question", fd="rise", hz=360), entry("neu-high", "neutral", hz=360)])
        for i in range(40):
            c = B.select(f"line{i}", "KYO", "question", 1, None, "本当なの？", b)
            self.assertEqual(c["id"], "q-rise" if c["wantRise"] else "neu-high")
            self.assertFalse(c["fallback"] and c["wantRise"])

    def test_whisper_tone_second(self):
        b = bank([entry("sur", "surprised"), entry("calm", "calm")])
        c = B.select("l1", "KYO", "whisper", 1, "surprised", "（なに……）", b)
        self.assertEqual(c["id"], "sur")

    def test_rotation_deterministic_and_spread(self):
        b = bank([entry(f"calm{i}", "calm", rate=4.5, dyn=26.0) for i in range(4)])
        ids = [B.select(f"x{i}", "KYO", "calm", 1, None, "文です", b)["id"] for i in range(30)]
        self.assertGreater(len(set(ids)), 1)
        self.assertEqual(ids, [B.select(f"x{i}", "KYO", "calm", 1, None, "文です", b)["id"] for i in range(30)])

    def test_hostile_values(self):
        b = bank([entry("calm", "calm", secs=float("nan"), rate=None, dyn="x"), "junk", {"id": 3}])
        c = B.select("l1", "KYO", "calm", "9", None, None, b)
        self.assertEqual(c["id"], "calm")


class ApplyTest(unittest.TestCase):
    def script(self):
        return {"characters": {"kyoko": {"voice": {"refAudio": "main.wav", "refText": "x"}}, "narrator": {"name": "語り"},
                               "other": {"voice": {"refAudio": "o.wav"}}},
                "scenes": [{"pov": "kyoko", "lines": [
                    {"id": "a", "speaker": "kyoko", "text": "本当？", "instruct": "問い（中）"},
                    {"id": "b", "speaker": "kyoko", "text": "録音", "voiceFile": "v.wav"},
                    {"id": "c", "speaker": "narrator", "text": "語りの文"},
                    {"id": "d", "speaker": "other", "text": "他人"},
                    {"id": "e", "kind": "direction", "text": "x"}]}]}

    def test_apply(self):
        s = self.script()
        b = bank([entry("q", "question", ttype="question", fd="rise", hz=360), entry("n", "neutral")])
        st = B.apply_bank(s, {"c": {"label": "neutral", "intensity": 1}}, {"KYO": b})
        ls = {l["id"]: l for l in s["scenes"][0]["lines"]}
        self.assertEqual(ls["a"]["refId"], "q")
        self.assertEqual(ls["a"]["instruct"], "q")
        self.assertEqual(ls["a"]["emotion"], "question")
        self.assertEqual(ls["a"]["emotionIntensity"], 2)
        self.assertNotIn("refId", ls["b"])
        self.assertNotIn("refId", ls["d"])
        self.assertEqual(ls["c"]["refId"], "n")
        self.assertEqual(s["characters"]["kyoko"]["voice"]["styles"], {"q": {"refAudio": "q.wav", "refText": "テスト"}})
        self.assertNotIn("voice", s["characters"]["narrator"])
        self.assertEqual(st["noVoice"], ["narrator"])

    def test_cap(self):
        s = {"characters": {"kyoko": {"voice": {"refAudio": "m.wav"}}},
             "scenes": [{"lines": [{"id": f"l{i}", "speaker": "kyoko", "text": "文" * (i % 50)} for i in range(300)]}]}
        b = bank([entry(f"n{i}", "neutral", secs=4 + i * 0.05) for i in range(120)])
        B.apply_bank(s, {}, {"KYO": b})
        self.assertLessEqual(len(s["characters"]["kyoko"]["voice"]["styles"]), B.MAX_STYLES)
        used = {l["refId"] for l in s["scenes"][0]["lines"]}
        self.assertTrue(used <= set(s["characters"]["kyoko"]["voice"]["styles"]))


if __name__ == "__main__":
    unittest.main()
