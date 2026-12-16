"""Tests for voice_inventory.py: `python -m unittest discover tools/eve_ng/tests`.

A tiny fake data tree is generated into a temp folder: invented speakers and invented sentences,
WAVs are synthetic tones. No game data is read or written."""

import json
import math
import os
import random
import struct
import sys
import tempfile
import unittest
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import voice_inventory as vi  # noqa: E402


def slurp(path, mode="rb", **kw):
    with open(path, mode, **kw) as f:
        return f.read()


def write_bytes(path, data):
    with open(path, "wb") as f:
        f.write(data)


def write_tsv_raw(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        for r in rows:
            f.write("\t".join(r) + "\r\n")


def write_wav(path, seconds, rate=24000, speech=True, f0=140.0, clip=False):
    """Syllable-like bursts of a tone with short pauses; low noise in the pauses."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rnd = random.Random(7)
    n = int(rate * seconds)
    out = []
    for i in range(n):
        t = i / rate
        on = (t % 0.22) < 0.16 if speech else False
        env = 0.5 if on else 0.0
        v = env * math.sin(2 * math.pi * f0 * t) + 0.0005 * rnd.uniform(-1, 1)
        if clip:
            v *= 4
        out.append(int(max(-1.0, min(1.0, v)) * 32767))
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack("<%dh" % len(out), *out))


SENT_A = "これは試験用に作った文章です。"
SENT_B = "もう一つの試験用の文章をここに置きます。"


def build_tree(root):
    """Scenes S1 (point of view 甲) and S2 (point of view 乙). Speakers: 甲 (mostly unrecorded), 乙,
    丙 (a cast member), and the provisional name 少女 who is 丙 on screen in S1."""
    rows = [["通し番号", "シーン", "行番号", "話者", "台詞", "ボイス", "区分"]]
    lines = [
        # scene, line, speaker, text, voice
        ("S1", 105, "甲", SENT_A, ""),
        ("S1", 106, "", SENT_B, ""),
        ("S1", 107, "少女", SENT_A, "00001"),
        ("S1", 108, "丙", SENT_B, "00002"),
        ("S1", 109, "甲", SENT_A, "00003"),
        ("S2", 105, "乙", SENT_B, "00004"),
        ("S2", 106, "", SENT_A, ""),
        ("S2", 107, "甲", SENT_A, "00099"),  # the file is missing
    ]
    for i, (sc, ln, sp, tx, vo) in enumerate(lines, 1):
        rows.append([str(i), sc, str(ln), sp, tx, vo, vi.KIND_MAIN])
    rows.append(["99", "S2", "200", "甲", SENT_A, "", "分岐"])
    write_tsv_raw(os.path.join(root, vi.LINES_TSV), rows)
    write_tsv_raw(os.path.join(root, vi.SCENES_TSV), [["シーン", "名前", "主人公"], ["S1", "a", "甲"], ["S2", "b", "乙"]])
    write_tsv_raw(os.path.join(root, vi.CAST_TSV), [
        ["話者ID", "名前", "フルネーム", "読み", "立ち絵", "声", "ボイス付き", "台詞数", "登場シーン数"],
        ["0", "甲", "山田甲", "やまだ こう", "bs003", "あり", "1", "3", "2"],
        ["4", "乙", "", "おつ", "bs004", "あり", "1", "1", "1"],
        ["8", "丙", "", "へい（ひのえ）", "bs008", "あり", "1", "1", "1"],
        ["76", "少女", "", "しょうじょ（一般名詞の読み）", "", "あり", "1", "1", "1"],
    ])
    names = {0: "甲", 4: "乙", 8: "丙", 76: "少女"}
    text_dir = os.path.join(root, vi.TEXT_DIR, "編")
    os.makedirs(text_dir, exist_ok=True)
    for sc in ("S1", "S2"):
        with open(os.path.join(text_dir, sc + ".txt"), "w", encoding="utf-8-sig", newline="") as f:
            for k, v in names.items():
                f.write(f"{k}\t{v}\r\n")
    jdir = os.path.join(root, "01_シナリオ", "全命令", "編")
    os.makedirs(jdir, exist_ok=True)
    ev = [
        {"api": "bust_show", "args": [5000, 0, 0, 0, 0, 0, 0, 0], "chr": [8, 8]},
        {"api": "say_line", "type": "say", "args": [5000, 1, 1, 76, 107, 1, 0, 0], "speaker_id": 76, "voice": "00001"},
        {"api": "say_line", "type": "say", "args": [5000, 1, 1, 76, 107, 1, 0, 0], "speaker_id": 76, "voice": "00001"},
        {"api": "say_line", "type": "say", "args": [6000, 3, 3, 0, 109, 1, 0, 0], "speaker_id": 0, "voice": "00003"},
    ]
    with open(os.path.join(jdir, "S1.json"), "w", encoding="utf-8") as f:
        json.dump({"scene": "S1", "runs": [{"events": ev}], "branches": []}, f)
    vdir = os.path.join(root, vi.VOICE_DIR, "編", "S1")
    # 00001 (少女 = 丙) and 00002 (丙) are statements of 5-6 s; 00003 (甲) is short; 00004 (乙) is a 5 s clip
    write_wav(os.path.join(vdir, "00001.wav"), 5.5)
    write_wav(os.path.join(vdir, "00002.wav"), 6.0, f0=210.0)
    write_wav(os.path.join(vdir, "00003.wav"), 1.0)
    write_wav(os.path.join(root, vi.VOICE_DIR, "編", "S2", "00004.wav"), 5.0, f0=230.0)
    return root


class Tables(unittest.TestCase):
    def test_tsv_round_trip_has_bom_and_crlf(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.tsv")
            vi.write_tsv(p, ["a", "b"], [["1", "x\ty"], ["2", "line\nbreak"]])
            raw = slurp(p)
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertIn(b"\r\n", raw)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
            self.assertEqual(vi.read_tsv(p), [["1", "x y"], ["2", "line break"]])

    def test_missing_or_broken_files_give_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(vi.read_tsv(os.path.join(d, "none.tsv")), [])
            p = os.path.join(d, "bad.tsv")
            open(p, "wb").write(b"\xff\xfe\x00bad\n\x80\x81")
            self.assertEqual(vi.read_tsv(p), [])

    def test_lines_with_extra_tabs_keep_their_text(self):
        with tempfile.TemporaryDirectory() as d:
            write_tsv_raw(os.path.join(d, vi.LINES_TSV), [["h"] * 7, ["1", "S", "5", "甲", "a", "b", "00001", vi.KIND_MAIN]])
            r = vi.load_lines(d)
            self.assertEqual(r[0]["text"], "a\tb")
            self.assertEqual(r[0]["voice"], "00001")


class Counting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = build_tree(self.tmp.name)
        self.voices, self.problems = vi.index_voices(self.root, jobs=2)
        self.lines = vi.load_lines(self.root)
        self.povs = vi.load_scenes(self.root)
        _cast, self.main, _generic = vi.load_cast(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_reads_headers(self):
        self.assertEqual(sorted(self.voices), ["00001", "00002", "00003", "00004"])
        self.assertEqual(self.problems, [])
        self.assertAlmostEqual(self.voices["00002"]["seconds"], 6.0, places=2)
        self.assertEqual(self.voices["00001"]["rate"], 24000)

    def test_a_broken_wav_is_reported_not_fatal(self):
        p = os.path.join(self.root, vi.VOICE_DIR, "編", "S1", "00077.wav")
        open(p, "wb").write(b"RIFF\x00\x00")
        voices, problems = vi.index_voices(self.root, jobs=2)
        self.assertNotIn("00077", voices)
        self.assertEqual(len(problems), 1)

    def test_cast_marks_common_nouns_as_generic(self):
        self.assertEqual(self.main, {"甲", "乙", "丙"})

    def test_portrait_moves_a_provisional_name(self):
        ev = vi.collect_evidence(self.root)
        self.assertEqual(ev[("S1", "少女")], {"丙": 2})
        al = vi.decide_aliases(ev, self.main)
        self.assertEqual(al[("S1", "少女")]["to"], "丙")
        self.assertNotIn(("S1", "甲"), al)  # a cast name is never moved

    def test_unclear_evidence_moves_nothing(self):
        main = {"丙", "乙"}
        self.assertEqual(vi.decide_aliases({("S", "少女"): {"丙": 3, "乙": 3}}, main), {})  # split 50/50
        self.assertEqual(vi.decide_aliases({("S", "少女"): {"丙": 1, "": 9}}, main), {})  # mostly off screen
        self.assertEqual(vi.decide_aliases({("S", "少女"): {"": 4}}, main), {})  # no portrait at all
        self.assertEqual(vi.decide_aliases({("S", "少女"): {"男": 5}}, main), {})  # not a cast member
        self.assertEqual(len(vi.decide_aliases({("S", "少女"): {"丙": 4, "乙": 1}}, main)), 1)

    def test_portrait_slots_of_odd_events(self):
        self.assertEqual(vi.portrait_slots({"chr": [1, 2], "args": [9]}), [(9, (1, 2))])
        self.assertEqual(vi.portrait_slots({"chr": [1, 2]}), [])
        self.assertEqual(vi.portrait_slots({"chr": [[1, 2]], "api": "unknown_call", "args": [1]}), [])
        self.assertEqual(vi.portrait_slots({"chr": "x", "args": [1]}), [])
        e = {"api": "bg_and_two_busts_crossfade", "args": [0, 0, 0, 11], "stack": [22], "chr": [[1, 2], [3, 4]]}
        self.assertEqual(vi.portrait_slots(e), [(11, (1, 2)), (22, (3, 4))])
        short = {"api": "enter_characters", "args": [0], "chr": [[1, 2], [3, 4]]}
        self.assertEqual(vi.portrait_slots(short), [])

    def test_counts_use_the_point_of_view_for_narration(self):
        al = vi.decide_aliases(vi.collect_evidence(self.root), self.main)
        st = vi.count_speakers(self.lines, vi.KIND_MAIN, self.povs, al, self.voices)
        self.assertEqual(set(st), {"甲", "乙", "丙", vi.NARRATION + ":甲", vi.NARRATION + ":乙"})
        k = st["甲"]
        self.assertEqual((k["lines"], k["recorded"], k["unrecorded"], k["missing_file"]), (3, 1, 2, 1))
        self.assertEqual(st[vi.NARRATION + ":甲"]["unrecorded"], 1)
        self.assertEqual(st[vi.NARRATION + ":乙"]["unrecorded"], 1)
        self.assertEqual(st["丙"]["lines"], 2)
        self.assertEqual(st["丙"]["by_alias"], 1)
        self.assertAlmostEqual(st["丙"]["seconds"], 11.5, places=1)
        self.assertEqual(st["丙"]["names_seen"], {"丙": 1, "少女": 1})

    def test_without_aliases_the_provisional_name_stays(self):
        st = vi.count_speakers(self.lines, vi.KIND_MAIN, self.povs, {}, self.voices)
        self.assertIn("少女", st)
        self.assertEqual(st["丙"]["lines"], 1)

    def test_other_kinds_are_counted_only_on_request(self):
        main = vi.count_speakers(self.lines, vi.KIND_MAIN, self.povs, {}, self.voices)
        every = vi.count_speakers(self.lines, None, self.povs, {}, self.voices)
        self.assertEqual(main["甲"]["lines"], 3)
        self.assertEqual(every["甲"]["lines"], 4)

    def test_pov_falls_back_on_the_scene_prefix(self):
        self.assertEqual(vi.pov_of("K1_000", {}), "小次郎")
        self.assertEqual(vi.pov_of("M1_000", {}), "まりな")
        self.assertEqual(vi.pov_of("X", {}), "不明")


class Estimates(unittest.TestCase):
    def test_hours_follow_the_stated_rates(self):
        e = vi.estimate(3600, 70000)
        self.assertEqual(e["gpu_hours_plan_1s_per_line"], 1.0)
        self.assertEqual(e["gpu_hours_measured_4s1_synthesis_only"], 4.1)
        self.assertGreater(e["gpu_hours_measured_with_reading_checks_low"], e["gpu_hours_measured_4s1_synthesis_only"])
        self.assertEqual(e["chars_per_line"], 19.4)
        self.assertEqual(e["lines_if_adapted_like_before"], round(3600 * 0.39))

    def test_zero_lines(self):
        e = vi.estimate(0, 0)
        self.assertEqual(e["chars_per_line"], 0)
        self.assertEqual(e["gpu_hours_plan_1s_per_line"], 0.0)

    def test_cast_readings(self):
        cast = {"甲": {"reading": "やまだ こう", "full": "山田甲"}, "乙": {"reading": "おつ", "full": ""},
                "丙": {"reading": "へい（ひのえ）", "full": ""}, "少女": {"reading": "しょうじょ（一般名詞の読み）", "full": ""},
                "丁": {"reading": "てい（名前表の並びから推定）", "full": ""}}
        out, guessed = vi.cast_readings(cast)
        self.assertEqual(out["山田甲"], "やまだこう")
        self.assertEqual(out["甲"], "こう")
        self.assertEqual(out["乙"], "おつ")
        self.assertNotIn("少女", out)
        self.assertIn("丁", out)
        self.assertEqual(vi.evenly(list(range(10)), 3), [0, 3, 6])
        self.assertEqual(vi.evenly([1, 2], 5), [1, 2])


@unittest.skipUnless(vi.sibling("voice_refs") and vi.sibling("extras_voices") and vi.sibling("emotion_labels"), "tools/eve_burst helpers missing")
class References(unittest.TestCase):
    def test_pick_prefers_a_statement_and_skips_bad_audio(self):
        vr, ev = vi.sibling("voice_refs"), vi.sibling("extras_voices")
        with tempfile.TemporaryDirectory() as d:
            good = os.path.join(d, "g.wav")
            loud = os.path.join(d, "c.wav")
            write_wav(good, 6.0)
            write_wav(loud, 6.0, clip=True)
            sent = "ここにあるのは試験用に作られた長めの文章であり、静かに読み上げます。"
            clips = [
                {"id": "good", "path": good, "seconds": 6.0, "rate": 24000, "text": sent, "scenes": ["S1"]},
                {"id": "clipped", "path": loud, "seconds": 6.0, "rate": 24000, "text": sent + "あ", "scenes": ["S1"]},
                {"id": "short", "path": good, "seconds": 1.0, "rate": 24000, "text": sent, "scenes": ["S1"]},
                {"id": "digits", "path": good, "seconds": 6.0, "rate": 24000, "text": "二〇〇六年の1月", "scenes": ["S1"]},
            ]
            picks, summ = vi.pick_refs(vr, ev, clips)
            self.assertEqual([p["id"] for p in picks], ["good"])
            self.assertFalse(summ["relaxed"])
            self.assertGreater(picks[0]["f0"], 100.0)
            self.assertTrue(picks[0]["refText"])

    def test_nothing_usable_gives_no_picks(self):
        vr, ev = vi.sibling("voice_refs"), vi.sibling("extras_voices")
        picks, summ = vi.pick_refs(vr, ev, [])
        self.assertEqual(picks, [])
        self.assertEqual(summ["clips"], 0)

    def test_emotion_candidates_follow_the_text_marks(self):
        vr, el = vi.sibling("voice_refs"), vi.sibling("emotion_labels")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.wav")
            write_wav(p, 3.0)
            q = os.path.join(d, "b.wav")
            write_wav(q, 6.0)
            clips = [
                {"id": "a", "path": p, "seconds": 3.0, "rate": 24000, "text": "ちょっと待ってください！！", "scenes": ["S1"]},
                {"id": "b", "path": q, "seconds": 6.0, "rate": 24000, "text": "どうしてそんなことをあなたは急に言い出したのですか？", "scenes": ["S1"]},
            ]
            out = vi.emotion_refs(vr, el, clips)
            self.assertIn("怒り", out)
            self.assertTrue(out["怒り"]["candidates"][0]["join"])  # 3 s is under the 4 s a reference needs
            self.assertIn("問い", out)
            self.assertFalse(out["問い"]["candidates"][0]["join"])


class CommandLine(unittest.TestCase):
    def test_empty_data_folder_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(vi.main(["--root", d, "--out", os.path.join(d, "o"), "--work", os.path.join(d, "w")]), 2)

    def test_whole_run_on_the_fake_tree(self):
        with tempfile.TemporaryDirectory() as d:
            root = build_tree(os.path.join(d, "data"))
            out, work = os.path.join(d, "out"), os.path.join(d, "work")
            rc = vi.main(["--root", root, "--out", out, "--work", work, "--jobs", "2", "--no-compare",
                          "--refs-min-unrecorded", "1"])
            self.assertEqual(rc, 0)
            inv = json.loads(slurp(os.path.join(out, "inventory.json"), "r", encoding="utf-8"))
            self.assertEqual(inv["lines_total"], 8)
            self.assertEqual(inv["lines_recorded"], 4)
            self.assertEqual(inv["lines_unrecorded"], 4)
            self.assertEqual(inv["no_recording_main"], [])
            self.assertEqual(inv["alias_summary"][0]["to"], "丙")
            for f in ("speakers.tsv", "aliases.tsv", "no_recording.tsv", "names_ng.json", "inventory.json"):
                self.assertTrue(os.path.isfile(os.path.join(out, f)), f)
            self.assertTrue(slurp(os.path.join(out, "speakers.tsv")).startswith(b"\xef\xbb\xbf"))
            self.assertTrue(os.path.isfile(os.path.join(work, "wav_index.json")))
            # a second run reads the caches and gives the same answer
            self.assertEqual(vi.main(["--root", root, "--out", out, "--work", work, "--jobs", "2", "--no-compare", "--no-refs"]), 0)
            inv2 = json.loads(slurp(os.path.join(out, "inventory.json"), "r", encoding="utf-8"))
            self.assertEqual(inv2["lines_unrecorded"], 4)


if __name__ == "__main__":
    unittest.main()
