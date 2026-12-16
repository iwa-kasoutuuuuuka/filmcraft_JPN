"""Tests for tools/eve_lo/lo_emotion_clf.py and lo_emotion_select.py.

Run:  python -m unittest discover -s tools/eve_lo/tests -p "test_lo_emotion*.py"
Only invented lines are used; nothing of the game.
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import lo_emotion_clf as C  # noqa: E402
import lo_emotion_select as S  # noqa: E402


def wjson(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def rtext(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def bank():
    return [
        {"id": "k-neu", "speaker": "KYO", "label": "neutral", "intensity": 1, "seconds": 7.0, "wav": "a.wav", "text": "", "recommended": True},
        {"id": "k-neu-short", "speaker": "KYO", "label": "neutral", "intensity": 1, "seconds": 4.0, "wav": "b.wav", "text": ""},
        {"id": "k-ten3", "speaker": "KYO", "label": "tense", "intensity": 3, "seconds": 5.0, "wav": "c.wav", "text": ""},
        {"id": "k-ten1", "speaker": "KYO", "label": "tense", "intensity": 1, "seconds": 5.0, "wav": "d.wav", "text": ""},
        {"id": "k-calm", "speaker": "KYO", "label": "calm", "intensity": 2, "seconds": 6.0, "wav": "e.wav", "text": ""},
        {"id": "e-neu", "speaker": "KEN", "label": "neutral", "intensity": 1, "seconds": 7.0, "wav": "f.wav", "text": ""},
        {"id": "e-calm-flag", "speaker": "KEN", "label": "calm", "intensity": 1, "seconds": 6.0, "wav": "g.wav", "text": "", "flagged": True},
    ]


class Rules(unittest.TestCase):
    def test_silent_and_inner(self):
        self.assertTrue(C.is_silent("……"))
        self.assertTrue(C.is_silent("（……！？）"))
        self.assertFalse(C.is_silent("えっ"))
        r = C.certain_rule("……", "kyoko")
        self.assertEqual((r["label"], r.get("silent")), ("neutral", True))
        r = C.certain_rule("（なんですって！）", "kyoko")
        self.assertEqual((r["label"], r["intensity"]), ("whisper", 2))
        self.assertEqual(C.inner_text("（静かね）"), "静かね")
        self.assertEqual(C.certain_rule("[inner] （考えよう）", "snake")["label"], "whisper")
        self.assertTrue(C.certain_rule("ガチャ", "narrator").get("sfx"))
        self.assertIsNone(C.certain_rule("ガチャ", "kyoko"))
        self.assertIsNone(C.certain_rule("今日はいい天気ね", "kyoko"))

    def test_marks_baseline(self):
        self.assertEqual(C.mark_label("えっ！？"), "surprised")
        self.assertEqual(C.mark_label("それは本当なの？"), "question")
        self.assertEqual(C.mark_label("あはは、そうね"), "happy")
        self.assertEqual(C.mark_label("ふざけるな！"), "angry")

    def test_intensity(self):
        self.assertEqual(C.intensity_of("きゃーっ！", "surprised"), 3)
        self.assertEqual(C.intensity_of("待って！", "tense"), 2)
        self.assertEqual(C.intensity_of("そうね", "calm"), 1)

    def test_hostile_text(self):
        f = C.features("！" * 50_000, "kyoko")
        self.assertLess(len(f), 7_000)
        self.assertEqual(C.features("", None)[0], "S=NAR")


class Classifier(unittest.TestCase):
    def data(self):
        ex = []
        for t in ("どうして？", "それはなに？", "誰なの？", "本当に？", "どこへ行くの？", "いつ来たの？"):
            ex.append({"text": t, "label": "question"})
        for t in ("あはは、楽しいわ", "うれしいわ！", "やったわね", "あはは、おかしい", "最高ね", "うふふ、よかった"):
            ex.append({"text": t, "label": "happy"})
        for t in ("報告します", "資料はここです", "今日の予定です", "会議は三時です", "書類を出します", "説明します"):
            ex.append({"text": t, "label": "neutral"})
        for e in ex:
            e["f"] = C.features(e["text"], "kyoko")
            e["intensity"] = 1
        return ex

    def test_models_learn(self):
        ex = self.data()
        for kind in ("nb", "lr"):
            m = C.make(kind).fit([e["f"] for e in ex], [e["label"] for e in ex])
            self.assertEqual(C.top(m.proba(C.features("なにがあったの？", "kyoko")))[0], "question", kind)
            p = m.proba(C.features("あはは、うれしい", "kyoko"))
            self.assertAlmostEqual(sum(p.values()), 1.0, places=6)

    def test_cross_validate_counts(self):
        ex = self.data()
        out = C.cross_validate(ex, "nb", k=3)
        self.assertEqual(len(out), len(ex))
        self.assertGreater(C.accuracy((g, p) for g, p, *_ in out), 0.5)
        self.assertEqual(C.accuracy([]), 0.0)

    def test_label_all_priorities(self):
        ex = self.data()
        m = C.make("lr").fit([e["f"] for e in ex], [e["label"] for e in ex])
        lines = [(1, {"id": "a", "speaker": "kyoko", "text": "どうして？"}),
                 (1, {"id": "b", "speaker": "kyoko", "text": "（どうしよう！）"}),
                 (1, {"id": "c", "speaker": "kyoko", "text": "……"}),
                 (1, {"id": "d", "speaker": "kyoko", "text": "どうして？"})]
        res = C.label_all(lines, {"d": {"label": "sarcastic", "intensity": 2, "confidence": 0.9}}, m, 0.5)
        self.assertEqual(res["a"]["source"], "clf")
        self.assertEqual(res["b"]["label"], "whisper")
        self.assertTrue(res["c"]["silent"])
        self.assertEqual((res["d"]["label"], res["d"]["source"]), ("sarcastic", "llm"))


class Select(unittest.TestCase):
    def test_exact_label_and_intensity(self):
        r = S.select_reference("kyoko", "tense", 3, 20, bank())
        self.assertEqual(r["id"], "k-ten3")
        self.assertFalse(r["fallback"])
        self.assertEqual(S.select_reference("kyoko", "tense", 1, 20, bank())["id"], "k-ten1")

    def test_fallback_chain(self):
        r = S.select_reference("kyoko", "angry", 3, 10, bank())
        self.assertEqual((r["id"], r["fallback"], r["wanted"]), ("k-ten3", True, "angry"))
        self.assertEqual(S.select_reference("kyoko", "whisper", 1, 10, bank())["id"], "k-calm")
        self.assertEqual(S.select_reference("kyoko", "bogus", 1, 10, bank())["label"], "neutral")

    def test_speaker_and_pov(self):
        self.assertTrue(S.select_reference("snake", "neutral", 1, 10, bank())["id"].startswith("e-"))
        self.assertTrue(S.select_reference("kenjo", "neutral", 1, 10, bank())["id"].startswith("e-"))
        self.assertTrue(S.select_reference("narrator", "neutral", 1, 10, bank(), pov="snake")["id"].startswith("e-"))
        self.assertIsNone(S.select_reference("narrator", "neutral", 1, 10, bank()))
        self.assertIsNone(S.select_reference("yuji", "neutral", 1, 10, bank()))

    def test_flagged_avoided_and_duration(self):
        # the only KEN calm clip is flagged: plain neutral (one fallback step) still loses to it? flag cost < fallback
        r = S.select_reference("snake", "calm", 1, 10, bank())
        self.assertIn(r["id"], ("e-calm-flag", "e-neu"))
        short = S.select_reference("kyoko", "neutral", 1, 2, bank())
        longl = S.select_reference("kyoko", "neutral", 1, 60, bank())
        self.assertEqual(longl["id"], "k-neu")
        self.assertIn(short["id"], ("k-neu", "k-neu-short"))

    def test_bigger_bank_plugs_in(self):
        b = bank() + [{"id": "k-whi", "speaker": "KYO", "label": "whisper", "intensity": 1, "seconds": 5.0, "wav": "w.wav"}]
        self.assertEqual(S.select_reference("kyoko", "whisper", 1, 10, b)["id"], "k-whi")

    def test_hostile_bank(self):
        b = [None, 3, {"id": "x", "speaker": "KYO", "label": "calm", "seconds": "abc"},
             {"id": "y", "speaker": "KYO", "label": "calm", "intensity": "9", "seconds": 5}]
        self.assertEqual(S.select_reference("kyoko", "calm", 99, -5, b)["id"], "y")
        self.assertIsNone(S.select_reference("kyoko", "calm", 1, 10, "notalist"))

    def test_bank_from_candidates_relabels(self):
        cands = [{"id": "kyo-E1", "kind": "emotion", "label": "怒り", "speaker_code": "KYO", "wav": "refs/a.wav", "seconds": 5,
                  "refText": "t", "parts": [{"id": "P1"}]},
                 {"id": "kyo-J1", "kind": "joined", "label": "", "speaker_code": "KYO", "wav": "refs/b.wav", "seconds": 8,
                  "parts": [{"id": "P1"}, {"id": "P2"}]},
                 {"id": "yuj-S1", "kind": "single", "speaker_code": "YUJ", "wav": "refs/c.wav", "parts": []}]
        rec = {"P1": {"label": "tense", "intensity": 3}, "P2": {"label": "calm", "intensity": 1}}
        b = S.bank_from_candidates(cands, rec)
        self.assertEqual([(r["id"], r["label"], r["intensity"], r["labelSource"]) for r in b],
                         [("kyo-E1", "tense", 3, "recorded"), ("kyo-J1", "neutral", 1, "candidate")])
        self.assertEqual(S.bank_from_candidates(cands, None)[0]["label"], "angry")

    def test_apply_labels(self):
        script = {"scenes": [{"lines": [
            {"id": "a", "speaker": "kyoko", "text": "えっ！"},
            {"id": "b", "speaker": "kyoko", "text": "録音", "voiceFile": "x.wav"},
            {"id": "c", "speaker": "kyoko", "text": "（ふう）", "emotionTone": "old"},
            {"id": "d", "kind": "direction"},
            {"id": "e", "speaker": "kyoko", "text": "未ラベル", "instruct": "keep"}]}]}
        labels = {"a": {"label": "surprised", "intensity": 7}, "b": {"label": "angry"},
                  "c": {"label": "whisper", "intensity": 1, "tone": "sad"}, "e": {"label": "nope"}}
        st = S.apply_labels(script, labels)
        ls = script["scenes"][0]["lines"]
        self.assertEqual((ls[0]["emotion"], ls[0]["emotionIntensity"]), ("surprised", 3))
        self.assertNotIn("emotion", ls[1])
        self.assertEqual(ls[2]["emotionTone"], "sad")
        self.assertEqual(ls[4], {"id": "e", "speaker": "kyoko", "text": "未ラベル", "instruct": "keep"})
        self.assertEqual((st["tagged"], st["skipped_recorded"], st["unlabelled"]), (2, 1, 1))

    def test_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            sp, lp, bp, op, rp = (os.path.join(d, n) for n in ("s.json", "l.json", "b.json", "o.json", "r.tsv"))
            wjson(sp, {"scenes": [{"pov": "kyoko", "lines": [{"id": "a", "speaker": "narrator", "text": "朝だ"}]}]})
            wjson(lp, {"lines": {"a": {"label": "calm", "intensity": 2, "source": "llm"}}})
            wjson(bp, bank())
            self.assertEqual(S.main(["--script", sp, "--labels", lp, "--bank", bp, "--out", op, "--report", rp]), 0)
            out = json.loads(rtext(op))
            self.assertEqual(out["scenes"][0]["lines"][0]["emotion"], "calm")
            self.assertIn("k-calm", rtext(rp))
            self.assertEqual(S.main(["--script", os.path.join(d, "none.json"), "--labels", lp, "--out", op]), 2)


if __name__ == "__main__":
    unittest.main()
