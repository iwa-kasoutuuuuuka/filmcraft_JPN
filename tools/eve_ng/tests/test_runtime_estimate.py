"""Tests for tools/eve_ng/runtime_estimate.py.

Run:  python -m unittest discover -s tools/eve_ng/tests
The dump is made by hand in a temp directory (invented ids and invented filler text, nothing from the
game). Nothing is read from or written to the real dump.
"""
import json
import os
import struct
import sys
import tempfile
import unittest
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import runtime_estimate as R  # noqa: E402


def write_wav(path, seconds, rate=8000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))


def write_mp4(path, seconds, scale=1000):
    """ftyp + moov(mvhd v0), enough for the duration."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mvhd = struct.pack(">B3sIIII", 0, b"\0\0\0", 0, 0, scale, int(seconds * scale)) + b"\0" * 80
    mvhd_box = struct.pack(">I4s", 8 + len(mvhd), b"mvhd") + mvhd
    moov = struct.pack(">I4s", 8 + len(mvhd_box), b"moov") + mvhd_box
    ftyp = struct.pack(">I4s", 16, b"ftyp") + b"isom\0\0\0\0"
    with open(path, "wb") as f:
        f.write(ftyp + moov)


def say(idx, voice=None, kj=None):
    e = {"api": "say_line", "type": "say", "voice": voice, "text_idx": idx, "speaker_id": -1}
    if kj:
        e["kj"] = kj
    return e


def inp(choice=10, kind="p"):
    return {"type": "input", "kind": kind, "choice": choice}


def movie(name):
    return {"api": "movie_play", "movie": name}


def make_dump(root, scenes, texts, voices=None, movies=None):
    """scenes: {scene: [run dicts]}; texts: {scene: {idx: text}}; voices {'00001': seconds}; movies {name: seconds}"""
    for scene, runs in scenes.items():
        hen = "小次郎編" if scene.startswith("K") else "まりな編"
        d = os.path.join(root, "01_シナリオ", "全命令", hen)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, scene + ".json"), "w", encoding="utf-8") as f:
            json.dump({"scene": scene, "runs": runs}, f, ensure_ascii=False)
    for scene, t in texts.items():
        hen = "小次郎編" if scene.startswith("K") else "まりな編"
        d = os.path.join(root, "01_シナリオ", "テキスト", hen)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, scene + ".txt"), "w", encoding="utf-8-sig") as f:
            f.write("# header line\n" + "\n".join("%d\t%s" % (i, s) for i, s in t.items()) + "\n")
    for v, sec in (voices or {}).items():
        write_wav(os.path.join(root, "03_音声", "ボイス", "小次郎編", "K0_000", v + ".wav"), sec)
    for m, sec in (movies or {}).items():
        write_mp4(os.path.join(root, "04_動画", "章扉", m + ".mp4"), sec)


def run(n, events, visit=1, exit_flag=0, nxt="X"):
    return {"source": R.THROUGH, "run": n, "visit": visit, "next": nxt, "exit_flag": exit_flag, "events": events}


class Media(unittest.TestCase):
    def test_wav_and_mp4_lengths(self):
        with tempfile.TemporaryDirectory() as t:
            write_wav(os.path.join(t, "a.wav"), 2.5)
            write_mp4(os.path.join(t, "a.mp4"), 12.5)
            self.assertAlmostEqual(R.wav_seconds(os.path.join(t, "a.wav")), 2.5, places=3)
            self.assertAlmostEqual(R.mp4_seconds(os.path.join(t, "a.mp4")), 12.5, places=3)

    def test_bad_media_is_none_not_an_error(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "bad")
            with open(p, "wb") as f:
                f.write(b"not a media file at all")
            self.assertIsNone(R.wav_seconds(p))
            self.assertIsNone(R.mp4_seconds(p))
            self.assertIsNone(R.wav_seconds(os.path.join(t, "missing.wav")))
            self.assertIsNone(R.mp4_seconds(os.path.join(t, "missing.mp4")))


class Lines(unittest.TestCase):
    def test_recording_wins_and_unrecorded_uses_characters(self):
        p = R.Params(cps=10.0, pause=0.5, min_line=0.8)
        self.assertEqual(R.line_seconds(3.0, 99, p), (3.0, 3.5))
        self.assertEqual(R.line_seconds(None, 50, p), (5.0, 5.5))
        self.assertEqual(R.line_seconds(None, 2, p), (0.8, 1.3))  # the minimum

    def test_params_refuse_nonsense(self):
        with self.assertRaises(R.EstimateError):
            R.Params(cps=0)
        with self.assertRaises(R.EstimateError):
            R.Params(pause=-1)

    def test_scene_names(self):
        self.assertEqual(R.parse_scene("K2_015"), ("K", 2, 15))
        self.assertEqual(R.parse_scene("M5_901"), ("M", 5, 901))
        self.assertIsNone(R.parse_scene("K6"))
        self.assertIsNone(R.parse_scene(None))
        self.assertEqual(R.hen_of("K", 6), "E")
        self.assertEqual(R.chapter_label(0), "序章")


class OneDump(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        texts = {
            "K0_000": {105: "x" * 14, 106: "y" * 7, 107: "…" * 3},
            "K1_000": {105: "a" * 21, 106: "b" * 7},
            "M0_000": {105: "c" * 14},
            "K1_901": {105: "d" * 7},
        }
        scenes = {
            "K0_000": [run(1, [movie("k0809d"), say(105, "00001"), say(106), say(107)], nxt="K1_000"),
                       {"source": "寄り道", "events": []}],
            "K1_000": [run(2, [say(105), inp(10), say(106), inp(10), say(106), say(106)], nxt="K1_901", exit_flag=3),
                       run(5, [say(105), inp(10), say(106)], visit=2)],
            "K1_901": [run(3, [say(105), movie("k0809d"), movie("k0809d")], nxt="M0_000")],
            "M0_000": [run(4, [movie("m0809d"), say(105), {"api": "buzzer"}], nxt="K1_000")],
        }
        make_dump(self.root, scenes, texts, voices={"00001": 2.0}, movies={"k0809d": 12.0, "m0809d": 12.0})
        self.dump = R.Dump(self.root)
        self.p = R.Params(cps=7.0, pause=0.35, min_line=0.8, scene_gap=0.6)
        self.runs, self.stock, self.waste = R.analyse(self.dump, self.p)

    def tearDown(self):
        self.tmp.cleanup()

    def test_runs_in_order_and_through_play_only(self):
        self.assertEqual([r["run"] for r in self.runs], [1, 2, 3, 4, 5])

    def test_run_one_adds_up(self):
        r = self.runs[0]
        self.assertEqual(r["n_lines"], 3)
        self.assertEqual(r["n_rec"], 1)
        # recording 2.0 + 0.35; 7 chars at cps 7 = 1.0 -> max(0.8, 1.0) + 0.35; the dots line min 0.8 + 0.35
        self.assertAlmostEqual(r["line_sec"], 2.35 + 1.35 + 1.15, places=3)
        self.assertAlmostEqual(r["movie_sec"], 12.0, places=3)
        self.assertAlmostEqual(r["sec"], 2.35 + 1.35 + 1.15 + 12.0 + 0.6, places=3)
        self.assertEqual(r["doors"], [("K", 9)])

    def test_the_same_movie_twice_in_a_row_is_one_showing(self):
        self.assertEqual(len(self.runs[2]["movies"]), 1)

    def test_dates_follow_the_door_movies(self):
        self.assertEqual([r["date"] for r in self.runs], [9, 9, 9, 9, 9])
        runs = [{"doors": [("K", 9)], "side": "K", "chapter": 0}, {"doors": [], "side": "K", "chapter": 1},
                {"doors": [("K", 10)], "side": "K", "chapter": 1}, {"doors": [("M", 9)], "side": "M", "chapter": 0},
                {"doors": [], "side": "M", "chapter": 1}, {"doors": [], "side": "K", "chapter": 6}]
        R.assign_dates(runs)
        self.assertEqual([r["date"] for r in runs], [9, 9, 10, 9, 9, 10])

    def test_site_change_flag(self):
        self.assertEqual([r["site_change"] for r in self.runs], [False, True, False, False, False])

    def test_buzzers_are_counted(self):
        self.assertEqual(self.runs[3]["buzzers"], 1)
        self.assertEqual(self.waste["buzzer_events"], 1)

    def test_waste_classes(self):
        by = {r["run"]: [l["waste"] for l in r["lines"]] for r in self.runs}
        self.assertIsNone(by[1][0])
        self.assertEqual(by[1][2], "dots")
        # run 2: 105 shown; after an input 106 once (a short reaction); then 106 again twice (shown again)
        self.assertEqual(by[2], [None, "brute", "rerun", "rerun"])
        # run 3 is a 9xx scene: every line is a detour
        self.assertEqual(by[3], ["detour"])
        # run 5 is the second showing of K1_000: both lines were shown before
        self.assertEqual(by[5], ["revisit", "revisit"])
        total = self.waste["total"]
        self.assertEqual(total["lines"], sum(self.waste[k]["lines"] for k in R.WASTE_ORDER))

    def test_net_and_mechanical(self):
        r = self.runs[4]
        self.assertAlmostEqual(r["net_sec"], r["sec"] - r["waste_sec"])
        self.assertEqual(r["net_lines"], 0)
        self.assertAlmostEqual(r["mech_sec"], r["waste_sec"])  # revisit is mechanical

    def test_group_totals_add_up(self):
        g = R.group_totals(self.runs, lambda r: r["hen"])
        self.assertEqual(sum(x["lines"] for x in g.values()), sum(r["n_lines"] for r in self.runs))
        self.assertAlmostEqual(sum(x["sec"] for x in g.values()), sum(r["sec"] for r in self.runs))

    def test_outputs_are_bom_and_crlf_and_hold_no_game_text_in_json(self):
        out = os.path.join(self.root, "out")
        summary = R.summarise(self.runs, self.waste, self.p, 0.5, 1.0)
        R.write_all(out, self.runs, self.stock, summary)
        with open(os.path.join(out, "runs.tsv"), "rb") as f:
            data = f.read()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        with open(os.path.join(out, "summary.json"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotIn("xxxxxxx", js)
        self.assertEqual(json.loads(js)["totals"]["runs"], 5)

    def test_dump_without_runs_is_an_error_not_a_crash(self):
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, "01_シナリオ", "全命令"))
            with self.assertRaises(R.EstimateError):
                R.analyse(R.Dump(t), self.p)
        with self.assertRaises(R.EstimateError):
            R.Dump(os.path.join(self.root, "nowhere")).check()

    def test_main_exit_codes(self):
        out = os.path.join(self.root, "out2")
        self.assertEqual(R.main(["--data", self.root, "--work", "", out, "--keep", "0.5", "--episode-minutes", "1"]), 0)
        self.assertTrue(os.path.exists(os.path.join(out, "plan_a.tsv")))
        self.assertEqual(R.main(["--data", os.path.join(self.root, "nowhere"), "--work", "", out]), 2)
        self.assertEqual(R.main(["--data", self.root, "--work", "", out, "--keep", "0"]), 2)


class Hostile(unittest.TestCase):
    def test_bad_events_do_not_crash(self):
        with tempfile.TemporaryDirectory() as t:
            scenes = {"K0_000": [run(1, [None, 5, "x", {"type": "say"}, {"type": "say", "text_idx": "no", "voice": 7},
                                          {"type": "input", "choice": "z"}, {"api": "movie_play", "movie": 3}, say(10 ** 9)])]}
            make_dump(t, scenes, {"K0_000": {105: "ok"}})
            runs, _stock, _w = R.analyse(R.Dump(t), R.Params())
            self.assertEqual(len(runs), 1)
            self.assertGreaterEqual(runs[0]["sec"], 0)

    def test_broken_scene_file_is_skipped_with_a_warning(self):
        with tempfile.TemporaryDirectory() as t:
            make_dump(t, {"K0_000": [run(1, [say(105)])]}, {"K0_000": {105: "ok"}})
            bad = os.path.join(t, "01_シナリオ", "全命令", "小次郎編", "K9_999.json")
            with open(bad, "w", encoding="utf-8") as f:
                f.write("{not json")
            d = R.Dump(t)
            runs, _s, _w = R.analyse(d, R.Params())
            self.assertEqual(len(runs), 1)
            self.assertTrue(d.warnings)

    def test_unknown_movie_counts_as_zero_and_is_reported(self):
        with tempfile.TemporaryDirectory() as t:
            make_dump(t, {"K0_000": [run(1, [movie("nope"), say(105)])]}, {"K0_000": {105: "ok"}})
            runs, _s, _w = R.analyse(R.Dump(t), R.Params())
            self.assertEqual(runs[0]["movie_sec"], 0.0)
            self.assertEqual(R.calibration(runs, R.Params())["unknown_movies"], ["nope"])


class Plans(unittest.TestCase):
    def fake_runs(self, secs, sc=(), doors=()):
        runs = []
        for i, s in enumerate(secs, 1):
            runs.append({"run": i, "scene": "K1_%03d" % i, "side": "K", "chapter": 1, "number": i, "hen": "K", "sec": s, "net_sec": s,
                         "mech_sec": 0.0, "waste_sec": 0.0, "waste_lines": 0, "n_lines": 10, "n_rec": 5, "net_lines": 10, "net_rec": 5,
                         "site_change": i in sc, "doors": [("K", 9)] if i in doors else [], "movies": [], "date": 9, "lines": [],
                         "visit": 1, "next": "", "inputs": 0, "buzzers": 0, "occurrence": 1})
        return runs

    def test_split_even_is_balanced_and_never_empty(self):
        secs = [10.0] * 12
        ends = R.split_even(secs, [1] * 12, 4)
        self.assertEqual(ends, [2, 5, 8, 11])
        # more parts than runs: one run each
        self.assertEqual(R.split_even([5.0, 5.0], [1, 1], 9), [0, 1])
        self.assertEqual(R.split_even([], [], 3), [])

    def test_split_prefers_a_site_change_near_the_ideal_cut(self):
        secs = [10.0] * 10
        pens = [1] * 10
        pens[3] = 0  # cutting after index 3 (40 s) is a site change; the ideal for 2 parts is 50 s
        self.assertEqual(R.split_even(secs, pens, 2), [4, 9])  # a small weight: the exact middle wins
        self.assertEqual(R.split_even(secs, pens, 2, weight=0.5), [3, 9])  # a large weight: the site change wins
        pens[0] = 0  # too far from the ideal to win even then
        self.assertEqual(R.split_even(secs, pens, 2, weight=0.5), [3, 9])

    def test_spans(self):
        self.assertEqual(R.spans([3, 4, 5, 9, 10, 20]), "3-5,9-10,20")
        self.assertEqual(R.spans([]), "")

    def test_plan_a_covers_every_run_once(self):
        runs = self.fake_runs([120.0] * 40, sc=(10, 25))
        eps = R.plan_a(runs, 0.5, 30.0)
        got = []
        for e in eps:
            got += sorted(R.run_set(e))
        self.assertEqual(sorted(got), list(range(1, 41)))
        self.assertEqual(len(got), len(set(got)))
        # 40 runs * 2 min = 80 min; kept 50 % = 40 min; 30-minute episodes -> 1 (rounded)
        self.assertEqual(len(eps), 1)

    def test_plan_groups_joins_a_small_group_to_the_one_before(self):
        a = self.fake_runs([1800.0] * 4)
        b = [dict(r, run=r["run"] + 100) for r in self.fake_runs([60.0])]
        eps = R.plan_groups([("a", a), ("b", b)], 0.5, 30.0)
        self.assertTrue(any("a/b" in e["title"] for e in eps))
        self.assertEqual(sum(e["n_runs"] for e in eps), 5)

    def test_plan_c_groups_by_chapter(self):
        runs = self.fake_runs([60.0] * 6)
        for i, r in enumerate(runs):
            r["chapter"] = [0, 1, 1, 0, 2, 7][i]
        eps = R.plan_c(runs, 0.5)
        self.assertEqual([e["title"] for e in eps], ["序章", "第1章", "第2章", "終章"])
        self.assertEqual(eps[0]["runs"], "1,4")

    def test_cut_report_entries(self):
        runs = self.fake_runs([60.0] * 6, sc=(3,), doors=(5,))
        eps = [R.make_episode(1, "a", runs[:3], 0.5), R.make_episode(2, "b", runs[3:4], 0.5), R.make_episode(3, "c", runs[4:], 0.5)]
        rep = R.cut_report(runs, eps)
        self.assertEqual(rep[0]["entries"], ["start"])
        self.assertEqual(rep[1]["entries"], ["site-change"])
        self.assertEqual(rep[2]["entries"], ["door"])


if __name__ == "__main__":
    unittest.main()
