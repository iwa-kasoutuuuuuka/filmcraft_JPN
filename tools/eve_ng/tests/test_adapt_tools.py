"""Tests for tools/eve_ng/adapt_tools.py.

Run:  python -m unittest discover -s tools/eve_ng/tests
Everything is invented: small scripts written into a temp directory (short sine-free WAV files made here for the
recordings). No line of the game is in this file.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import episode_plan as P  # noqa: E402  (this folder's; adapt_tools must leave it alone)
import adapt_tools as A  # noqa: E402

A14 = "あ" * 14      # 14 characters: 2.0 s at 7 characters/s, plus the 0.35 s pause


def write_wav(path, seconds):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))


def ln(i, text, speaker="a", voice=None, **kw):
    d = {"id": i, "kind": "dialogue", "speaker": speaker, "text": text}
    if voice:
        d["voiceFile"] = voice
    d.update(kw)
    return d


def draft_script():
    return {"version": 1, "title": "t", "language": "ja",
            "characters": {"a": {"name": "A"}, "b": {"name": "B"}, "narrator": {"name": "N"}},
            "scenes": [
                {"id": "s1", "title": "S1", "pov": "a", "lines": [
                    ln("s1-001", "rec one", voice="v1.wav"),
                    ln("s1-002", A14), ln("s1-003", A14), ln("s1-004", A14),
                    ln("s1-005", "short"),
                    {"id": "s1-006", "kind": "direction", "sfx": "missing.wav"}]},
                {"id": "s2", "title": "S2", "pov": "a", "lines": [
                    ln("s2-001", A14, speaker="narrator", kind="narration"),
                    ln("s2-002", "rec two", voice="v2.wav"),
                    ln("s2-003", A14), ln("s2-004", A14), ln("s2-005", A14)]}],
            "route": ["s1", "s2"]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="adapttools-")
        write_wav(os.path.join(self.tmp, "v1.wav"), 2.0)
        write_wav(os.path.join(self.tmp, "v2.wav"), 3.0)
        self.draft = draft_script()
        self.path = self.save("draft.fcscript.json", self.draft)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def save(self, name, obj):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        return p

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = A.main(list(args))
        return rc, out.getvalue(), err.getvalue()


class Isolation(Base):
    def test_burst_tools_do_not_leak_into_this_folders_modules(self):
        self.assertIsNot(A.burst()["Estimator"], P.Estimator)
        self.assertIs(sys.modules["episode_plan"], P)
        self.assertTrue(hasattr(P, "candidates"))
        # in a fresh interpreter, where nothing else has put eve_burst on the path
        code = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]); import episode_plan as P; "
                "import adapt_tools as A; A.burst(); import episode_plan; "
                "assert sys.modules['episode_plan'] is P and hasattr(P, 'candidates'); "
                "assert sys.argv[2] not in sys.path; assert 'check_adaptation' in sys.modules")
        r = subprocess.run([sys.executable, "-X", "utf8", "-c", code, os.path.join(HERE, ".."), A.BURST],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)


class Stats(Base):
    def test_breakdown_adds_up_and_agrees_with_check_adaptation(self):
        st = A.stats(self.draft, self.tmp)
        m = st["seconds"]
        self.assertAlmostEqual(m["recorded"], (2.0 + 0.35) + (3.0 + 0.35))
        self.assertAlmostEqual(m["unrecorded"], 7 * (2.0 + 0.35) + (max(0.8, 5 / 7) + 0.35))
        self.assertAlmostEqual(m["direction"], 1.0)
        self.assertAlmostEqual(m["gap"], 1.2)
        self.assertAlmostEqual(m["total"], m["recorded"] + m["unrecorded"] + m["direction"] + m["gap"])
        self.assertEqual((st["lines"], st["recordedLines"], st["unrecordedLines"], st["directionLines"]), (11, 2, 8, 1))
        self.assertEqual([s["id"] for s in st["perScene"]], ["s1", "s2"])
        self.assertAlmostEqual(sum(s["total"] for s in st["perScene"]), m["total"])
        res = A.burst()["check"].check(self.draft, self.draft, self.tmp, self.tmp, None, None, A.burst()["Estimator"](self.tmp))
        self.assertAlmostEqual(res["minutes"], st["minutes"]["total"], places=1)
        # episode_plan's own breakdown (the context notes) gives the same numbers
        bd = P.breakdown(self.draft["scenes"], P.Estimator())
        # the notes' estimator reads absolute paths, the draft here has relative ones: compare what does not depend on them
        self.assertAlmostEqual(bd["seconds"]["gap"], m["gap"])
        self.assertEqual(sum(p["recordedLines"] for p in bd["perScene"]), 2)

    def test_notes_estimator_agrees_with_absolute_paths(self):
        d = draft_script()
        for sc in d["scenes"]:
            for x in sc["lines"]:
                if x.get("voiceFile"):
                    x["voiceFile"] = os.path.join(self.tmp, x["voiceFile"])
        a = A.stats(d, self.tmp)["seconds"]
        b = P.breakdown(d["scenes"], P.Estimator())["seconds"]
        for k in ("recorded", "unrecorded", "direction", "gap", "total"):
            self.assertAlmostEqual(a[k], b[k], msg=k)

    def test_budget_is_target_minus_what_cannot_shrink(self):
        st = A.stats(self.draft, self.tmp)
        fixed = (5.7 + 1.0 + 1.2) / 60
        self.assertAlmostEqual(st["fixedMinutes"], fixed)
        self.assertAlmostEqual(A.unrecorded_budget(st, 27), 27 - fixed)
        self.assertLess(A.unrecorded_budget(st, 0.05), 0)
        self.assertIn("NOT reachable", A.stats_text(st, 0.05, False))
        self.assertIn("s2", A.stats_text(st, 27, True))

    def test_cli_stats_text_and_json(self):
        rc, out, _e = self.run_main("stats", "--script", self.path, "--target", "27", "--scenes")
        self.assertEqual(rc, 0)
        self.assertIn("unrecorded", out)
        rc, out, _e = self.run_main("stats", "--script", self.path, "--json")
        self.assertEqual(rc, 0)
        self.assertIn("unrecordedBudgetMinutes", json.loads(out))


class View(Base):
    def test_one_row_per_line_with_seconds_and_subtotals(self):
        text = A.view(self.draft, self.tmp)
        rows = [r for r in text.splitlines() if r.startswith("s1-") or r.startswith("s2-")]
        self.assertEqual(len(rows), 11)
        r1 = next(r for r in rows if r.startswith("s1-001"))
        self.assertIn(" R ", r1)
        self.assertIn("2.4", r1)                       # 2.0 s recording + 0.35 s pause
        self.assertIn(" - ", next(r for r in rows if r.startswith("s1-002")))
        self.assertIn("(direction sfx)", next(r for r in rows if r.startswith("s1-006")))
        heads = [r for r in text.splitlines() if r.startswith("## ")]
        self.assertEqual(len(heads), 2)
        self.assertIn("rec ", heads[0])
        self.assertIn("running", heads[1])
        self.assertTrue(text.rstrip().splitlines()[-1].startswith("recorded"))

    def test_generated_lines_are_starred(self):
        d = draft_script()
        d["scenes"][0]["lines"][1]["generated"] = True
        text = A.view(d, self.tmp)
        self.assertRegex(text, r"s1-002 a - +2\.4\*")

    def test_output_goes_outside_the_repository(self):
        inside = os.path.join(A.REPO, "target", "adapt-tools-view-test.txt")
        rc, _o, err = self.run_main("view", "--script", self.path, "--out", inside)
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(inside))
        self.assertIn("repository", err)
        out = os.path.join(self.tmp, "sub", "view.txt")
        rc, _o, _e = self.run_main("view", "--script", self.path, "--out", out)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(out))
        rc, o, _e = self.run_main("view", "--script", self.path, "--out", "-")
        self.assertEqual(rc, 0)
        self.assertIn("s1-001", o)


class Combine(Base):
    def comb(self, *stages):
        return A.combine(self.draft, list(stages))

    def apply(self, edits):
        return A.burst()["adapt"].apply_edits(self.draft, edits)

    def texts(self, script):
        return {x["id"]: x.get("text") for sc in script["scenes"] for x in sc["lines"]}

    M3 = {"merge": [{"ids": ["s1-002", "s1-003", "s1-004"], "text": "まとめ"}]}

    def test_stages_add_up_and_the_result_applies(self):
        e, rep = self.comb({"delete": ["s1-005"], **self.M3}, {"delete": ["s2-003..s2-004"], "rewrite": {"s2-001": "新"}})
        self.assertEqual(e["delete"], ["s1-005", "s2-003", "s2-004"])
        self.assertEqual(e["rewrite"], {"s2-001": "新"})
        out = self.apply(e)
        t = self.texts(out)
        self.assertEqual(t["s1-002"], "まとめ")
        self.assertNotIn("s1-003", t)
        self.assertNotIn("s2-004", t)
        self.assertEqual(rep["merge"], 1)

    def test_deleting_the_first_line_of_a_merge_is_an_error_not_a_revival(self):
        # the bug of the first combine.py: the rest of the merge came back with the draft's text
        for dele in (["s1-002"], ["s1-003"], ["s1-004"], ["s1-002..s1-003"]):
            with self.assertRaises(A.ToolError, msg=dele) as cm:
                self.comb(self.M3, {"delete": dele})
            self.assertIn("merge starting at s1-002", str(cm.exception))
            self.assertIn("stage 2", str(cm.exception))

    def test_a_merge_can_be_remade_after_a_delete(self):
        # delete the first line and cancel the merge, then merge what is left
        e, _r = self.comb(self.M3, {"delete": ["s1-002"], "unmerge": ["s1-002"],
                                    "merge": [{"ids": ["s1-003", "s1-004"], "text": "二つ"}]})
        t = self.texts(self.apply(e))
        self.assertNotIn("s1-002", t)
        self.assertEqual(t["s1-003"], "二つ")
        self.assertNotIn("s1-004", t)
        # or restate it with the same first id and fewer lines in the same stage as the delete
        e, _r = self.comb(self.M3, {"delete": ["s1-004"], "merge": [{"ids": ["s1-002", "s1-003"], "text": "二"}]})
        t = self.texts(self.apply(e))
        self.assertEqual((t["s1-002"], t.get("s1-003"), t.get("s1-004")), ("二", None, None))

    def test_a_merge_whose_lines_are_all_deleted_is_dropped(self):
        e, rep = self.comb(self.M3, {"delete": ["s1-002..s1-004"]})
        self.assertNotIn("merge", e)
        self.assertEqual(e["delete"], ["s1-002..s1-004"])
        e2, _r = self.comb(self.M3, {"deleteScenes": ["s1"]})
        self.assertNotIn("merge", e2)
        self.assertEqual(e2["deleteScenes"], ["s1"])

    def test_text_replaces_a_merge_text_or_rewrites(self):
        e, _r = self.comb(self.M3, {"text": {"s1-002": "別", "s2-001": "語り"}})
        self.assertEqual(e["merge"][0]["text"], "別")
        self.assertEqual(e["rewrite"], {"s2-001": "語り"})
        with self.assertRaises(A.ToolError):
            self.comb(self.M3, {"text": {"s1-003": "x"}})          # a later line of the merge

    def test_rewrite_of_a_merged_line_and_overlapping_merges_are_errors(self):
        with self.assertRaises(A.ToolError):
            self.comb(self.M3, {"rewrite": {"s1-003": "x"}})
        with self.assertRaises(A.ToolError):
            self.comb(self.M3, {"merge": [{"ids": ["s1-003", "s1-004"], "text": "x"}]})
        with self.assertRaises(A.ToolError):
            self.comb({"rewrite": {"s1-003": "x"}}, self.M3)
        # unrewrite first and it works
        e, _r = self.comb({"rewrite": {"s1-003": "x"}}, {"unrewrite": ["s1-003"], **self.M3})
        self.assertNotIn("rewrite", e)

    def test_same_first_id_replaces_the_merge(self):
        e, _r = self.comb(self.M3, {"merge": [{"ids": ["s1-002", "s1-003"], "text": "二"}]})
        self.assertEqual(e["merge"], [{"ids": ["s1-002", "s1-003"], "text": "二"}])
        t = self.texts(self.apply(e))
        self.assertEqual(t["s1-004"], A14)                                # no longer part of the merge

    def test_undelete_cuts_a_hole_in_a_range(self):
        e, _r = self.comb({"delete": ["s1-002..s1-005"]}, {"undelete": ["s1-003..s1-004"]})
        self.assertEqual(e["delete"], ["s1-002", "s1-005"])
        e, _r = self.comb({"deleteScenes": ["s1", "s2"]}, {"undeleteScenes": ["s1"]})
        self.assertEqual(e["deleteScenes"], ["s2"])
        e, _r = self.comb({"delete": ["s1-002"]}, {"undelete": ["s1-002"]})
        self.assertNotIn("delete", e)

    def test_later_stage_wins_for_text_reading_and_pause(self):
        e, _r = self.comb({"rewrite": {"s2-003": "一"}, "reading": {"s2-003": "いち"}, "pause": {"s2-003": 1}},
                          {"rewrite": {"s2-003": "二"}, "pause": {"s2-003": 2}})
        self.assertEqual((e["rewrite"]["s2-003"], e["reading"]["s2-003"], e["pause"]["s2-003"]), ("二", "いち", 2))

    def test_edits_of_deleted_lines_are_dropped_and_counted(self):
        e, rep = self.comb({"rewrite": {"s2-003": "x"}, "reading": {"s2-003": "y"}}, {"delete": ["s2-003"]})
        self.assertNotIn("rewrite", e)
        self.assertNotIn("reading", e)
        self.assertEqual((rep["droppedRewrites"], rep["droppedOther"]), (1, 1))

    def test_insert_on_a_deleted_anchor_is_an_error(self):
        ins = {"insert": [{"after": "s2-003", "speaker": "narrator", "text": "つなぎ"}]}
        with self.assertRaises(A.ToolError) as cm:
            self.comb(ins, {"delete": ["s2-003"]})
        self.assertIn("s2-003", str(cm.exception))
        e, _r = self.comb(ins)
        self.assertEqual(self.texts(self.apply(e))["s2-g01"], "つなぎ")

    def test_voice_only_and_delete_follow_the_stage_order(self):
        e, _r = self.comb({"voiceOnly": ["s1-001"]}, {"delete": ["s1-001"]})
        self.assertNotIn("voiceOnly", e)
        self.assertEqual(e["delete"], ["s1-001"])
        e, _r = self.comb({"delete": ["s1-001"]}, {"voiceOnly": ["s1-001"]})
        self.assertEqual(e["voiceOnly"], ["s1-001"])
        self.assertNotIn("delete", e)

    def test_bad_stages(self):
        for stage in ({"nope": 1}, {"delete": ["zzz"]}, {"delete": ["s1-004..s1-002"]}, {"delete": "s1-002"},
                      {"deleteScenes": ["zzz"]}, {"unmerge": ["s1-002"]}, {"unrewrite": ["s1-002"]},
                      {"merge": [{"ids": ["s1-002"], "text": "x"}]}, {"merge": ["s1-002"]}, {"rewrite": {"zzz": "x"}},
                      {"rewrite": []}, {"insert": ["x"]}, {"voiceOnly": ["zzz"]}):
            with self.assertRaises(A.ToolError, msg=stage):
                self.comb(stage)
        with self.assertRaises(A.ToolError):
            A.combine(self.draft, [[]])
        # edits the adapter itself refuses (a recorded line cannot be rewritten) are caught before anything is written
        with self.assertRaises(A.ToolError) as cm:
            self.comb({"rewrite": {"s1-001": "x"}})
        self.assertIn("cannot be applied", str(cm.exception))

    def test_errors_name_the_stage_file(self):
        p1 = self.save("one.json", self.M3)
        p2 = self.save("two.json", {"delete": ["s1-002"]})
        out = os.path.join(self.tmp, "edits.json")
        rc, _o, err = self.run_main("combine", "--script", self.path, "--out", out, p1, p2)
        self.assertEqual(rc, 2)
        self.assertIn("two.json", err)
        self.assertFalse(os.path.exists(out))

    def test_cli_writes_a_file_adapt_can_apply(self):
        p1 = self.save("one.json", {"delete": ["s1-005"], **self.M3})
        p2 = self.save("two.json", {"delete": ["s2-004"]})
        out = os.path.join(self.tmp, "edits.json")
        rc, o, _e = self.run_main("combine", "--script", self.path, "--out", out, p1, p2)
        self.assertEqual(rc, 0, o)
        with open(out, encoding="utf-8") as f:
            edits = json.load(f)
        self.assertEqual(edits["delete"], ["s1-005", "s2-004"])
        self.assertEqual(len(self.apply(edits)["scenes"][0]["lines"]), 3)
        # inside the repository: refused
        rc, _o, err = self.run_main("combine", "--script", self.path, "--out", os.path.join(A.REPO, "target", "e.json"), p1)
        self.assertEqual(rc, 2)

    def test_hostile_stage_files(self):
        big = os.path.join(self.tmp, "big.json")
        with open(big, "w", encoding="utf-8") as f:
            f.write('{"note": "' + "x" * (A.MAX_STAGE_BYTES + 10) + '"}')
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("{not json")
        out = os.path.join(self.tmp, "e.json")
        for p in (big, bad, os.path.join(self.tmp, "missing.json")):
            rc, _o, _e = self.run_main("combine", "--script", self.path, "--out", out, p)
            self.assertEqual(rc, 2, p)


class Check(Base):
    def edited(self, edits):
        script = A.burst()["adapt"].apply_edits(self.draft, edits)
        return self.save("edited.fcscript.json", script)

    def test_table_counts_lines_recordings_and_generated(self):
        ed = self.edited({"delete": ["s1-005", "s2-005"], **Combine.M3, "rewrite": {"s2-001": "短く"}})
        code, text, data = A.check_report(self.path, ed, 0, 100)
        self.assertEqual(code, 0, text)
        self.assertEqual(data["draft"]["lines"], 11)
        self.assertEqual(data["edited"]["lines"], 7)
        self.assertEqual(data["edited"]["generated"], 2)
        self.assertEqual(data["check"]["recordedKept"], 2)
        for needle in ("lines", "recorded", "generated", "minutes", "result: ok", "below 550..700", "kept 2"):
            self.assertIn(needle, text)
        self.assertNotIn("disagree", text)

    def test_a_deleted_recording_and_a_length_outside_the_range_fail(self):
        ed = self.edited({"delete": ["s1-001"]})
        code, text, data = A.check_report(self.path, ed, 24, 30)
        self.assertEqual(code, 1)
        self.assertEqual(data["check"]["recordedDeleted"], 1)
        self.assertIn("NOT ok", text)
        self.assertIn("shorter than 24", text)

    def test_a_recorded_line_that_was_changed_is_reported(self):
        script = json.loads(json.dumps(self.draft))
        script["scenes"][0]["lines"][0]["text"] = "changed"
        ed = self.save("edited.fcscript.json", script)
        code, text, _d = A.check_report(self.path, ed, 0, 100)
        self.assertEqual(code, 1)
        self.assertIn("recorded, so its text must stay", text)

    def test_cli(self):
        ed = self.edited({"delete": ["s1-005"]})
        rc, out, _e = self.run_main("check", "--source", self.path, "--edited", ed, "--min", "0", "--max", "100")
        self.assertEqual(rc, 0)
        self.assertIn("result: ok", out)
        rc, _o, _e = self.run_main("check", "--source", self.path, "--edited", os.path.join(self.tmp, "missing.json"))
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
