"""Tests for tools/eve_ng/episode_plan.py.

Run:  python -m unittest discover -s tools/eve_ng/tests
Everything is invented: a small dump made by hand in a temp directory (as in test_ng_to_script.py) and
scenes written in the tests. No line of the game is in this file. The check with the first series'
check_adaptation.py runs when that file is there.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import episode_plan as P  # noqa: E402
import ng_to_script as N  # noqa: E402
import test_ng_to_script as T  # noqa: E402


def line(i, text, speaker="a", voice=None, **kw):
    d = {"id": i, "speaker": speaker, "text": text}
    if voice:
        d["voiceFile"] = voice
    d.update(kw)
    return d


def scene(sid, lines, title="K0_000 x"):
    return {"id": sid, "title": title, "lines": lines, "pov": "a"}


class Plan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="epplan-")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def tsv(self, rows, header="話\t題\t実行の範囲\t日付\t行数\t録音あり行\t目標の分\t始まり\t終わり"):
        p = os.path.join(self.tmp, "plan.tsv")
        with open(p, "w", encoding="utf-8-sig", newline="") as f:
            f.write("\r\n".join([header] + rows) + "\r\n")
        return p

    def test_read_plan(self):
        p = self.tsv(["1\tx\t1-8\t9/10\t100\t20\t27.0\tdoor\tscene", "2\ty\t9-9/12-14\t10\t50\t5\t27.0\tscene\tsite-change"])
        plan = P.read_plan(p)
        self.assertEqual([x["ranges"] for x in plan], [[(1, 8)], [(9, 9), (12, 14)]])
        self.assertEqual((plan[0]["rawLines"], plan[0]["minutes"], plan[0]["starts"], plan[1]["ends"]), (100, 27.0, "door", "site-change"))

    def test_read_plan_refuses_bad_files(self):
        for rows in (["1\tx\t3-1\t\t\t\t\t\t"], ["2\tx\t1-2\t\t\t\t\t\t"], ["1\tx\t1-5\t\t\t\t\t\t", "2\tx\t5-9\t\t\t\t\t\t"],
                     ["1\tx\tabc\t\t\t\t\t\t"], []):
            with self.assertRaises(P.PlanError, msg=rows):
                P.read_plan(self.tsv(rows))
        with self.assertRaises(P.PlanError):
            P.read_plan(self.tsv(["1\t1-2"], header="a\tb"))
        with self.assertRaises(P.PlanError):
            P.read_plan(os.path.join(self.tmp, "missing.tsv"))
        # odd minutes and counts fall back instead of failing
        plan = P.read_plan(self.tsv(["1\tx\t1-2\t\t-5\t\tabc\t\t"]))
        self.assertEqual((plan[0]["minutes"], plan[0]["rawLines"]), (27.0, None))


class Fold(unittest.TestCase):
    def runs(self, spec):
        """spec: [(run, [(text, voice)])] -> scenes r<run>-01 of one scene of the game."""
        out = []
        for run, items in spec:
            out.append(scene(f"r{run:03d}-01", [line(f"r{run:03d}-01-{k:03d}", t, voice=v) for k, (t, v) in enumerate(items, 1)]))
        return out

    def test_three_in_a_row_go_two_stay(self):
        sc = self.runs([(1, [("a", None), ("b", None), ("c", None), ("d", None)]),
                        (2, [("a", None), ("b", None), ("x", None), ("c", None), ("d", None), ("a", None)])])
        out, info = P.fold_repeats(sc, 3)
        self.assertEqual([ln["text"] for s in out for ln in s["lines"]], ["a", "b", "c", "d", "a", "b", "x"])
        self.assertEqual([(i, k) for i, k, _r in info["dropped"]], [("r002-01-004", "revisit"), ("r002-01-005", "revisit"), ("r002-01-006", "revisit")])
        out2, info2 = P.fold_repeats(sc, 0)
        self.assertEqual(sum(len(s["lines"]) for s in out2), 10)
        self.assertEqual(info2["dropped"], [])

    def test_rerun_in_one_run_recorded_counted_and_input_unchanged(self):
        sc = self.runs([(1, [("a", "/v/1.wav"), ("b", None), ("c", None), ("a", "/v/1.wav"), ("b", None), ("c", None)])])
        before = json.dumps(sc)
        out, info = P.fold_repeats(sc, 3)
        self.assertEqual(json.dumps(sc), before)
        self.assertEqual([k for _i, k, _r in info["dropped"]], ["rerun"] * 3)
        self.assertEqual([r for _i, _k, r in info["dropped"]], [True, False, False])
        self.assertEqual(len(out[0]["lines"]), 3)

    def test_other_scene_of_the_game_does_not_count_and_a_new_run_breaks_the_row(self):
        a = scene("r001-01", [line("r001-01-001", "a"), line("r001-01-002", "b"), line("r001-01-003", "c")], "K0_000 x")
        b = scene("r002-01", [line("r002-01-001", "a"), line("r002-01-002", "b"), line("r002-01-003", "c")], "K0_001 x")
        out, info = P.fold_repeats([a, b], 3)
        self.assertEqual(info["dropped"], [])
        c = scene("r003-01", [line("r003-01-001", "a"), line("r003-01-002", "b")], "K0_000 x")
        d = scene("r004-01", [line("r004-01-001", "c")], "K0_000 x")
        out, info = P.fold_repeats([a, c, d], 3)   # 2 + 1 repeats, but in two runs
        self.assertEqual(info["dropped"], [])

    def test_scene_left_empty_goes_directions_stay(self):
        a = scene("r001-01", [line("r001-01-001", "a"), line("r001-01-002", "b"), line("r001-01-003", "c")])
        b = scene("r002-01", [line("r002-01-001", "a"), {"id": "r002-01-d", "kind": "direction", "sfx": "/s.wav"},
                              line("r002-01-002", "b"), line("r002-01-003", "c")])
        c = scene("r002-02", [line("r002-02-001", "a"), line("r002-02-002", "b"), line("r002-02-003", "c")])
        out, info = P.fold_repeats([a, b, c], 3)
        self.assertEqual([s["id"] for s in out], ["r001-01", "r002-01"])
        self.assertEqual([ln["id"] for ln in out[1]["lines"]], ["r002-01-d"])
        self.assertEqual(info["scenesDropped"], ["r002-02"])
        self.assertEqual(len(info["dropped"]), 6)

    def test_hostile_lines(self):
        sc = [{"id": "r001-01", "lines": [None, "x", {"id": "a"}, {"id": "b", "text": 5}, line("c", "t")]}, {"id": "r002-01"}]
        out, info = P.fold_repeats(sc, 3)
        self.assertEqual(info["dropped"], [])
        self.assertEqual(len(out), 1)


class Marks(unittest.TestCase):
    def test_candidates_classes_in_order(self):
        scenes = [scene("r001-01", [line("r001-01-001", "a"), line("r001-01-002", "b", voice="/v/x.wav")], "K0_000 x"),
                  scene("r002-01", [line("r002-01-001", "c"), line("r002-01-002", "d")], "K0_905 x"),
                  scene("r003-01", [line("r003-01-001", "‥‥。"), line("r003-01-002", "‥‥", voice="/v/y.wav"),
                                    line("r003-01-003", "long reply " * 30), line("r003-01-004", "e")], "K0_001 x")]
        segs = [{"command": True, "run": 1, "lines": ["r001-01-001"]},
                {"command": False, "run": 1, "lines": ["r001-01-002"]},
                {"command": True, "run": 2, "lines": ["r002-01-001"]},                      # already a detour
                {"command": True, "run": 3, "lines": ["r003-01-003"]},                      # too long
                {"command": True, "run": 3, "lines": ["r003-01-004", "r003-01-001", "r003-01-002"]}]  # three lines
        est = P.Estimator()
        c = P.candidates(scenes, segs, set(), est)
        self.assertEqual(c["detour"], ["r002-01-001", "r002-01-002"])
        self.assertEqual(c["reaction"], ["r001-01-001"])
        self.assertEqual(c["dots"], ["r003-01-001"])    # the recorded dots line is not a candidate
        # a stock phrase makes a long reply a candidate
        c2 = P.candidates(scenes, segs, {"long reply " * 30}, est)
        self.assertIn("r003-01-003", c2["reaction"])

    def test_stock_phrases(self):
        segs = [{"command": True, "lines": [f"i{k}"]} for k in range(P.STOCK_MIN_SEGMENTS)] + [{"command": False, "lines": ["j"]}]
        texts = {f"i{k}": "same" for k in range(P.STOCK_MIN_SEGMENTS)}
        texts["j"] = "same"
        self.assertEqual(P.stock_phrases(segs, texts), {"same"})
        self.assertEqual(P.stock_phrases(segs[:-2], texts), set())
        texts.update({f"i{k}": "x" * (P.STOCK_MAX_CHARS + 1) for k in range(P.STOCK_MIN_SEGMENTS)})
        self.assertEqual(P.stock_phrases(segs, texts), set())

    def test_id_ranges_and_text(self):
        order = {f"l{k}": k for k in range(10)}
        r = P.id_ranges(["l1", "l2", "l3", "l7", "l5", "zz", "l1"], order)
        self.assertEqual(r, [("l1", "l3", 3), ("l5", "l5", 1), ("l7", "l7", 1)])
        self.assertIn("3 行", P.ranges_text(r))
        self.assertIn("ほか", P.ranges_text(r, 2))
        self.assertEqual(P.id_ranges([], order), [])

    def test_estimator_matches_anime_build_defaults(self):
        est = P.Estimator()
        self.assertAlmostEqual(est.line(line("a", "あ" * 14)), 14 / 7 + 0.35)
        self.assertAlmostEqual(est.line(line("a", "あ")), 0.8 + 0.35)
        self.assertAlmostEqual(est.line(line("a", "あ", pauseAfter=2)), 0.8 + 2)
        self.assertAlmostEqual(est.line({"kind": "direction", "sfx": "/no/such.wav"}), 1.0)
        self.assertAlmostEqual(est.scene(scene("s", [line("a", "あ")])), 0.6 + 0.8 + 0.35)
        with self.assertRaises(P.PlanError):
            P.Estimator(cps=0)

    def test_titles(self):
        self.assertEqual(P.side_label({"小次郎", "まりな"}), "小次郎・まりな編")
        self.assertEqual(P.side_label({"まりな"}), "まりな編")
        self.assertEqual(P.side_label(set()), "")
        self.assertEqual(P.day_text("9/10", 8), "8月9日〜10日")
        self.assertEqual(P.day_text("12", None), "8月12日")
        self.assertEqual(P.day_text("", 8), "")


class Duration(unittest.TestCase):
    def sample(self):
        return [scene("r001-01", [line("r001-01-001", "あ" * 14, voice="/no/such.wav"), line("r001-01-002", "い" * 7),
                                  {"id": "r001-01-003", "kind": "direction", "sfx": "/no/such.wav"}]),
                scene("r001-02", [line("r001-02-001", "う" * 7)])]

    def test_breakdown_classes_and_totals(self):
        est = P.Estimator()
        bd = P.breakdown(self.sample(), est)
        s = bd["seconds"]
        self.assertAlmostEqual(s["recorded"], 14 / 7 + 0.35)
        self.assertAlmostEqual(s["unrecorded"], 2 * (1.0 + 0.35))
        self.assertAlmostEqual(s["direction"], 1.0)
        self.assertAlmostEqual(s["gap"], 1.2)
        self.assertAlmostEqual(s["total"], sum(est.scene(sc) for sc in self.sample()))
        self.assertAlmostEqual(bd["fixed"], s["recorded"] + s["direction"] + s["gap"])
        self.assertEqual([p["lines"] for p in bd["perScene"]], [3, 1])
        self.assertEqual([p["recordedLines"] for p in bd["perScene"]], [1, 0])

    def test_ruby_and_reading_are_read_out_like_check_adaptation(self):
        est = P.Estimator()
        self.assertAlmostEqual(est.line(line("a", "あ《かな》" * 7)), 7 * 2 / 7 + 0.35)     # the kana, not the base text
        self.assertAlmostEqual(est.line(line("a", "あ" * 70, reading="い" * 14)), 2.0 + 0.35)

    def episode(self, **kw):
        ep = {"plan": {"minutes": 27.0}, "bd": P.breakdown(self.sample(), P.Estimator()), "replay": []}
        ep.update(kw)
        return ep

    def test_duration_note_with_room_and_without(self):
        md = "\n".join(P.duration_md(self.episode()))
        for needle in ("尺の内訳", "削れない分", "録音なしを", "分まで", "場面ごとの分数", "`r001-01`", "統合では尺は縮まない"):
            self.assertIn(needle, md)
        self.assertNotIn("目安は負", md)
        # a story whose recordings alone are longer than the target: say so, with the minutes to delete
        long_scene = [scene("r001-01", [line(f"r001-01-{k:03d}", "あ" * 7, voice="/no/such.wav") for k in range(2000)])]
        bd = P.breakdown(long_scene, P.Estimator())
        md = "\n".join(P.duration_md({"plan": {"minutes": 27.0}, "bd": bd, "replay": []}))
        self.assertIn("目安は負", md)
        self.assertIn(f"{bd['fixed'] / 60 - 27:.1f} 分", md)
        self.assertIn("録音のある行", md)

    def test_operation_and_narration_run_candidates(self):
        def narr(i, t="情景の文。"):
            return line(i, t, speaker="narrator", kind="narration")

        lines = [narr("n01"), narr("n02", "Ｌ１ボタンで進む。"), narr("n03"), narr("n04"), narr("n05"), narr("n06"), narr("n07"),
                 narr("n08"), narr("n09", "アイコンを選ぶ。"), narr("n10"), narr("n11"), line("n12", "会話", speaker="a"),
                 narr("n13"), narr("n14"), {"id": "n15", "kind": "direction", "sfx": "/s.wav"}, narr("n16"), narr("n17"),
                 narr("n18"), narr("n19"), narr("n20"),
                 line("n21", "録音", speaker="narrator", kind="narration", voice="/v/r.wav"), narr("n22"), narr("n23")]
        c = P.candidates([scene("r001-01", lines)], [], set(), P.Estimator())
        self.assertEqual(c["operationHits"], ["n02", "n09"])
        # two lines before and after a hit; two hits six lines apart are not joined
        self.assertEqual(c["operation"], ["n01", "n02", "n03", "n04", "n07", "n08", "n09", "n10", "n11"])
        # the rest of the first row of narration (n05, n06), and the second row, which a sound does not break but
        # the dialogue before it and the recorded line after it do; n22 n23 are only two
        self.assertEqual(c["narration_run"], ["n05", "n06", "n13", "n14", "n16", "n17", "n18", "n19", "n20"])
        self.assertEqual(c["narration_runs"], 2)
        self.assertEqual(set(c["operation"]) & set(c["narration_run"]), set())
        for k in ("detour", "reaction", "dots"):
            self.assertEqual(c[k], [])

    def test_operation_words_are_general_words_only(self):
        for t in ("L1", "R2ボタン", "Ｒ１を押す", "アイコン", "十字キー"):
            self.assertTrue(P.operation_text({"text": t}), t)
        for t in ("LR", "ALL1", "普通の文", "", None):
            self.assertFalse(P.operation_text({"text": t}), t)

    def test_operation_needs_unrecorded_lines_and_a_gap_joins_two_hits(self):
        lines = [line("a1", "ボタン"), line("a2", "x"), line("a3", "y"), line("a4", "アイコン"), line("a5", "z", voice="/v/z.wav"),
                 line("a6", "ボタン", voice="/v/w.wav")]
        c = P.candidates([scene("r001-01", lines)], [], set(), P.Estimator())
        self.assertEqual(c["operation"], ["a1", "a2", "a3", "a4"])
        self.assertEqual(c["operationHits"], ["a1", "a4"])        # the recorded line that names a button is not a hit

    def test_replay_note(self):
        e = {"replay": [
            {"id": "r010-01-003", "scene": "r010-01", "head": "K5_001", "srcEpisode": 2, "srcScene": "r005-01", "srcId": "r005-01-010", "srcHead": "K1_000"},
            {"id": "r010-01-004", "scene": "r010-01", "head": "K5_001", "srcEpisode": 2, "srcScene": "r005-01", "srcId": "r005-01-011", "srcHead": "K1_000"},
            {"id": "r010-02-001", "scene": "r010-02", "head": "K1_000", "srcEpisode": 1, "srcScene": "r002-01", "srcId": "r002-01-001", "srcHead": "K1_000"}]}
        md = "\n".join(P.replay_md(e))
        self.assertIn("録音の再生 3 行、2 区間", md)
        self.assertIn("`r010-01-003`〜`r010-01-004`（2 行、場面 `r010-01`）: 第 2 話の `r005-01` の `r005-01-010`〜`r005-01-011`", md)
        self.assertIn("別の場面での再生（回想）", md)
        self.assertIn("同じ場面の再訪", md)
        self.assertIn("（なし）", "\n".join(P.replay_md({"replay": []})))


class Splitting(unittest.TestCase):
    def long_episode(self, per_scene_min, runs):
        """Scenes of ``per_scene_min`` recorded minutes each; ``runs`` gives the run of each scene."""
        scenes = []
        for k, r in enumerate(runs, 1):
            scenes.append(scene(f"r{r:03d}-{k:02d}", [line(f"r{r:03d}-{k:02d}-001", "x", voice="/v.wav")], f"K0_{r:03d} x"))
        return scenes, [m * 60.0 for m in per_scene_min]

    def test_cut_is_balanced_and_a_good_break_outweighs_some_imbalance(self):
        scenes, rec = self.long_episode([5] * 8, [1] * 8)                 # nothing to prefer: the even cut
        self.assertEqual(P.choose_cuts(scenes, rec, 2, 30 * 60), ([4], True))
        scenes, rec = self.long_episode([5] * 8, [1, 1, 1, 2, 2, 2, 2, 2])  # a site change 5 minutes off the middle
        scenes[3]["when"] = "D01-0001"                                       # that also changes the day
        scenes[2]["when"] = "D00-0001"
        self.assertEqual(P.choose_cuts(scenes, rec, 2, 30 * 60), ([3], True))

    def test_chapter_movie_day_change_and_viewpoint_rank_breaks(self):
        scenes, rec = self.long_episode([5] * 8, [1] * 8)
        scenes[3]["when"] = "D01-0001"
        scenes[4]["when"] = "D02-0001"
        scenes[4]["pov"] = "b"
        scenes[4]["lines"].insert(0, {"id": "m", "kind": "direction", "video": "/m.mp4"})
        self.assertGreater(P.boundary_quality(scenes[3], scenes[4]), P.boundary_quality(scenes[1], scenes[2]) + 5)
        self.assertEqual(P.choose_cuts(scenes, rec, 2, 30 * 60), ([4], True))

    def test_every_part_stays_within_the_maximum_for_three_parts(self):
        scenes, rec = self.long_episode([10] * 7, [1, 1, 2, 2, 3, 3, 3])   # 70 minutes, max 30 -> 3 parts
        cuts, ok = P.choose_cuts(scenes, rec, 3, 30 * 60)
        self.assertTrue(ok)
        bounds = [0] + cuts + [len(scenes)]
        sizes = [sum(rec[a:b]) / 60 for a, b in zip(bounds, bounds[1:])]
        self.assertTrue(all(10 <= s <= 30 for s in sizes), sizes)

    def test_not_enough_breaks(self):
        scenes, rec = self.long_episode([60], [1])
        self.assertEqual(P.choose_cuts(scenes, rec, 2, 30 * 60), ([], False))

    def test_clip_ranges(self):
        self.assertEqual(P.clip_ranges([(1, 8)], 3, 5), [(3, 5)])
        self.assertEqual(P.clip_ranges([(1, 3), (6, 9)], 4, None), [(6, 9)])
        self.assertEqual(P.clip_ranges([(1, 3), (6, 9)], None, 6), [(1, 3), (6, 6)])
        self.assertEqual(P.clip_ranges([(1, 3)], 5, 9), [])

    def test_plan_split_renumbers_and_marks_parts(self):
        scenes, rec = self.long_episode([15] * 4, [1, 1, 2, 2])
        other, orec = self.long_episode([10], [3])
        eps = []
        for n, (ss, rr, ranges) in enumerate([(scenes, rec, [(1, 2)]), (other, orec, [(3, 3)])], 1):
            eps.append({"plan": {"episode": n, "ranges": ranges, "minutes": 27.0, "starts": "door", "ends": "scene", "days": "9",
                                 "rawLines": 5, "rawRecorded": 1},
                        "scenes": ss, "bd": {"perScene": [{"recorded": x} for x in rr]}})

        class A:
            max_recorded_minutes = 30.0

        plan, report = P.plan_split({"eps": eps}, A)
        self.assertEqual([p["episode"] for p in plan], [1, 2, 3])
        self.assertEqual([p["ranges"] for p in plan], [[(1, 2)], [(2, 2)], [(3, 3)]])
        self.assertEqual((plan[0]["splitFrom"], plan[1]["splitFrom"], plan[2].get("splitFrom")), (1, 1, None))
        self.assertEqual((plan[0]["partOf"], plan[1]["partOf"]), ((1, 2), (2, 2)))
        self.assertEqual(plan[0]["untilScene"], scenes[2]["id"])
        self.assertEqual(plan[1]["fromScene"], scenes[2]["id"])
        self.assertIsNone(plan[0]["fromScene"])
        self.assertIsNone(plan[1]["untilScene"])
        self.assertEqual((plan[0]["starts"], plan[1]["ends"]), ("door", "scene"))
        self.assertIn("分割点", plan[0]["ends"])
        self.assertEqual([r["newEpisodes"] for r in report], [[1, 2], [3]])
        self.assertEqual((report[0]["status"], report[1]["status"]), ("split in 2", "kept"))
        self.assertNotIn("fromScene", plan[2])
        md = P.split_md(report, [], A)
        self.assertIn("| 1 |", md)
        self.assertIn("サイトチェンジ", md)


class Whole(T.Base):
    """A dump of four runs cut into two episodes, run end to end."""

    def make(self):
        body = T.BODY + ["‥‥。"]
        self.d.text("小次郎編", "K0_000", body)
        self.d.text("小次郎編", "K0_901", body)
        R = T.R
        dots = T.N.NAME_ROWS + 7
        ev1 = [T.movie("k0809d"), T.bg(300), T.say(R[0], T.HERO), T.say(R[1], T.FRIEND, voice="00001"), T.inp("p", 18),
               T.say(R[2]), T.say(R[3]), T.inp("p", 18), T.say(R[4]), T.inp("m", 0), T.say(dots)]
        ev2 = [T.bg(301), T.say(R[5], kj="K0_901"), T.say(R[6], kj="K0_901")]
        ev4 = [T.bg(300), T.inp("p", 18), T.say(R[4])]                     # the same reply again: left out by the converter
        ev3 = [T.movie("m0809d"), T.bg(300), T.say(R[0], T.HEROINE, kj="M0_000"), T.say(R[1], kj="M0_000"),
               T.say(R[1], T.FRIEND, voice="00001", kj="M0_000")]     # a recording episode 1 already played
        self.d.scene("小次郎編", "K0_000", "甲太", [(1, ev1, False), (4, ev4, False)])
        self.d.scene("小次郎編", "K0_901", "甲太", [(2, ev2, True)], label="寄り道")
        self.d.scene("まりな編", "M0_000", "乙子", [(3, ev3, False)])
        with open(os.path.join(self.tmp, "plan.tsv"), "w", encoding="utf-8-sig", newline="") as f:
            f.write("\r\n".join(["話\t題\t実行の範囲\t日付\t行数\t録音あり行\t目標の分\t始まり\t終わり",
                                 "1\tx\t1-2\t9\t10\t1\t27.0\tdoor\tsite-change",
                                 "2\ty\t3-4\t9/10\t4\t0\t27.0\tdoor\tscene"]) + "\r\n")
        return os.path.join(self.tmp, "plan.tsv")

    def run_tool(self, *extra):
        plan = self.make()
        out = os.path.join(self.tmp, "series")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = P.main(["--root", self.root, "--plan", plan, "--out-dir", out, *extra])
        return rc, out, buf.getvalue()

    def load(self, out, name):
        with open(os.path.join(out, name), encoding="utf-8") as f:
            return json.load(f) if name.endswith(".json") else f.read()

    def test_files_cut_notes_and_marks(self):
        rc, out, printed = self.run_tool()
        self.assertEqual(rc, 0, printed)
        names = set(os.listdir(out))
        for n in ("eve_ng.ep01.fcscript.json", "eve_ng.ep02.fcscript.json", "eve_ng.ep01.context.md", "eve_ng.ep02.context.md",
                  "eve_ng.ep01.candidates.json", "eve_ng.plan.md", "eve_ng.plan.json", "solid_000000.png"):
            self.assertIn(n, names)
        ep1, ep2 = self.load(out, "eve_ng.ep01.fcscript.json"), self.load(out, "eve_ng.ep02.fcscript.json")
        self.assertEqual({N.scene_run(s) for s in ep1["scenes"]}, {1, 2})
        self.assertEqual({N.scene_run(s) for s in ep2["scenes"]}, {3})
        self.assertEqual(ep1["route"], [s["id"] for s in ep1["scenes"]])
        self.assertNotIn("_meta", ep1["scenes"][0])
        self.assertTrue(ep1["title"].startswith("第1話 甲太編"), ep1["title"])
        cand = self.load(out, "eve_ng.ep01.candidates.json")
        k901 = [s for s in ep1["scenes"] if s["title"].startswith("K0_901")][0]
        self.assertEqual(cand["detour"], [ln["id"] for ln in k901["lines"]])
        self.assertTrue(cand["reaction"])
        self.assertEqual(len(cand["dots"]), 1)
        plan = self.load(out, "eve_ng.plan.json")
        self.assertEqual([e["episode"] for e in plan["episodes"]], [1, 2])
        self.assertEqual(plan["uncoveredRuns"], [])
        self.assertEqual(plan["episodes"][1]["converterLines"], 1)      # the reply of run 4
        self.assertEqual(plan["episodes"][0]["voicedLines"], 1)
        self.assertEqual(plan["episodes"][0]["spokenRecorded"] + plan["episodes"][0]["spokenUnrecorded"],
                         sum(1 for s in ep1["scenes"] for ln in s["lines"] if ln.get("kind") != "direction"))

    def test_context_notes(self):
        _rc, out, _p = self.run_tool()
        c1, c2 = self.load(out, "eve_ng.ep01.context.md"), self.load(out, "eve_ng.ep02.context.md")
        self.assertIn("最初の話", c1)
        self.assertIn("最後の話", c2)
        self.assertIn("この話が初めて", c2)
        # episode 2 leaves out a reply that episode 1 shows: episode 1 says it is leaned on
        self.assertIn("第 2 話の `K0_000`", c1)
        self.assertIn("頼る行", c1)
        self.assertIn("（なし）", c2.split("## 後の話で再訪")[1].split("##")[0])
        self.assertIn("録音あり 1 行", c1)
        # the end of episode 1 is shown in episode 2 as reference, with its line ids
        ep1 = self.load(out, "eve_ng.ep01.fcscript.json")
        last_id = [ln["id"] for s in ep1["scenes"] for ln in s["lines"]][-1]
        self.assertIn(last_id, c2)

    def test_plan_md_has_the_rules_and_the_table(self):
        _rc, out, _p = self.run_tool()
        md = self.load(out, "eve_ng.plan.md")
        for needle in ("録音のある行", "削除だけ", "generated", "550〜700", "check_adaptation.py", "| 1 |", "| 2 |"):
            self.assertIn(needle, md)

    def test_only_writes_one_episode(self):
        rc, out, _p = self.run_tool("--only", "2")
        self.assertEqual(rc, 0)
        names = os.listdir(out)
        self.assertIn("eve_ng.ep02.fcscript.json", names)
        self.assertNotIn("eve_ng.ep01.fcscript.json", names)

    def test_a_draft_passes_the_first_series_check_and_it_still_finds_faults(self):
        if not os.path.isfile(P.BURST_CHECK):
            self.skipTest("tools/eve_burst/check_adaptation.py is not here")
        _rc, out, _p = self.run_tool()
        src = os.path.join(out, "eve_ng.ep01.fcscript.json")

        def check(edited):
            r = subprocess.run([sys.executable, "-B", "-X", "utf8", P.BURST_CHECK, "--source", src, "--edited", edited],
                               capture_output=True, text=True, encoding="utf-8")
            return r.returncode, json.loads(r.stdout)

        rc, res = check(src)
        self.assertEqual((rc, res["ok"], res["errors"], res["deleted"]), (0, True, [], 0))
        with open(src, encoding="utf-8") as f:
            ep = json.load(f)
        rec = next(ln for s in ep["scenes"] for ln in s["lines"] if ln.get("voiceFile"))
        rec["text"] += "!"
        bad = os.path.join(out, "bad.fcscript.json")
        with open(bad, "w", encoding="utf-8") as f:
            json.dump(ep, f, ensure_ascii=False)
        rc, res = check(bad)
        self.assertEqual(rc, 1)
        self.assertTrue(any("recorded" in e for e in res["errors"]), res["errors"])

    def test_output_inside_the_repository_is_refused(self):
        plan = self.make()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = P.main(["--root", self.root, "--plan", plan, "--out-dir", os.path.join(P.REPO, "target", "not-here")])
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(os.path.join(P.REPO, "target", "not-here")))

    def test_bad_inputs(self):
        plan = self.make()
        for args in (["--root", os.path.join(self.tmp, "nothing")], ["--plan", os.path.join(self.tmp, "nothing.tsv")],
                     ["--stem", "bad/stem"], ["--min-run", "-1"]):
            base = ["--root", self.root, "--plan", plan, "--out-dir", os.path.join(self.tmp, "o")]
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = P.main(base + args)
            self.assertEqual(rc, 2, args)
        # a plan that names runs the dump does not have
        with open(plan, "a", encoding="utf-8") as f:
            f.write("3\tz\t50-60\t\t\t\t\t\t\r\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = P.main(["--root", self.root, "--plan", plan, "--out-dir", os.path.join(self.tmp, "o2")])
        self.assertEqual(rc, 2)

    def test_replay_and_duration_notes(self):
        _rc, out, _p = self.run_tool()
        c1, c2 = self.load(out, "eve_ng.ep01.context.md"), self.load(out, "eve_ng.ep02.context.md")
        replay = c2.split("## この話の回想")[1].split("## 登場人物")[0]
        self.assertIn("第 1 話の", replay)
        self.assertIn("別の場面での再生", replay)
        self.assertIn("（なし）", c1.split("## この話の回想")[1].split("## 登場人物")[0])
        plan = self.load(out, "eve_ng.plan.json")
        self.assertEqual([e["replayLines"] for e in plan["episodes"]], [0, 1])
        for e in plan["episodes"]:
            self.assertAlmostEqual(e["fixedMinutes"] + e["unrecordedMinutes"], e["draftMinutes"], delta=0.11)
            self.assertAlmostEqual(e["unrecordedRoomMinutes"], e["targetMinutes"] - e["fixedMinutes"], delta=0.11)
        self.assertIn("尺の内訳", c1)
        cand = self.load(out, "eve_ng.ep01.candidates.json")
        for k in ("operation", "narration_run", "operationHits"):
            self.assertIn(k, cand)
        md = self.load(out, "eve_ng.plan.md")
        self.assertIn("録音のある行だけで 30 分を超える話", md)
        self.assertIn("統合では尺は縮まない", md)

    @staticmethod
    def read_all(folder):
        """Bytes of every draft, note and mark (the plan table shows --max-recorded-minutes, so it is left out)."""
        res = {}
        for n in os.listdir(folder):
            if n.startswith("eve_ng.plan"):
                continue
            with open(os.path.join(folder, n), "rb") as f:
                res[n] = f.read()
        return res

    def test_split_long_is_a_separate_set_and_never_the_default(self):
        _rc, out, _p = self.run_tool()
        self.assertFalse(os.path.exists(out + "_split"))
        before = self.read_all(out)
        ep1 = self.load(out, "eve_ng.ep01.fcscript.json")
        rec_min = P.breakdown(ep1["scenes"], P.Estimator())["seconds"]["recorded"] / 60
        self.assertGreater(rec_min, 0)
        rc, out2, printed = self.run_tool("--split-long", "--max-recorded-minutes", str(rec_min * 0.6))
        self.assertEqual((rc, out2), (0, out), printed)
        after = self.read_all(out)
        self.assertEqual(before, after)          # the drafts and notes are the same bytes with or without the flag
        sp = out + "_split"
        names = set(os.listdir(sp))
        for n in ("eve_ng.ep01.fcscript.json", "eve_ng.ep02.fcscript.json", "eve_ng.ep03.fcscript.json", "eve_ng.split.md",
                  "eve_ng.split.json", "eve_ng.plan.md"):
            self.assertIn(n, names)
        self.assertIn("eve_ng.ep04.fcscript.json", names)       # both episodes hold a recording as long as episode 1's
        self.assertNotIn("eve_ng.ep05.fcscript.json", names)
        ids = lambda d: [s["id"] for s in d["scenes"]]          # noqa: E731
        a, b, c, d = (self.load(sp, f"eve_ng.ep0{k}.fcscript.json") for k in (1, 2, 3, 4))
        ep2 = self.load(out, "eve_ng.ep02.fcscript.json")
        self.assertEqual(ids(a) + ids(b), ids(ep1))
        self.assertEqual(ids(c) + ids(d), ids(ep2))
        self.assertIn("(1/2)", a["title"].replace("（", "(").replace("）", ")"))
        note = self.load(sp, "eve_ng.ep02.context.md")
        self.assertIn("元の第 1 話", note)
        self.assertNotIn("元の第 1 話", self.load(out, "eve_ng.ep01.context.md"))
        report = self.load(sp, "eve_ng.split.json")
        self.assertEqual([r["newEpisodes"] for r in report["episodes"]], [[1, 2], [3, 4]])
        self.assertIn("| 1 |", self.load(sp, "eve_ng.split.md"))

    def test_split_dir_must_be_outside_the_repository_and_not_the_out_dir(self):
        plan = self.make()
        out = os.path.join(self.tmp, "series")
        for bad in (os.path.join(P.REPO, "target", "not-here-split"), out):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = P.main(["--root", self.root, "--plan", plan, "--out-dir", out, "--split-long", "--split-out-dir", bad])
            self.assertEqual(rc, 2, bad)
        self.assertFalse(os.path.exists(os.path.join(P.REPO, "target", "not-here-split")))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = P.main(["--root", self.root, "--plan", plan, "--out-dir", out, "--max-recorded-minutes", "0"])
        self.assertEqual(rc, 2)



if __name__ == "__main__":
    unittest.main()
