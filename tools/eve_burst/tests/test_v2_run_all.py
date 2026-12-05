import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import v2_run_all as ra  # noqa: E402
from episode_run import sha256_of  # noqa: E402


def write(p, v):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))


def make_ready(out, ep):
    p = ra.fix_paths(out, ep)
    write(p["script"], {"scenes": []})
    os.makedirs(p["wavs"], exist_ok=True)
    write(p["synth"], {"lines": []})
    write(p["review"], "# review")
    write(p["report3"], {"lines": {}, "flagged": 0})
    return p


def make_finished(out, ep, source=None, ok=True, **more):
    p = ra.fix_paths(out, ep)
    src = source or p["script"]
    write(p["mp4"], "mp4")
    write(p["result"], dict({"ok": ok, "mp4": p["mp4"], "source": src, "sourceSha256": sha256_of(src), "seconds": 100.0,
                             "screen": {"videos": 1, "fades": 2, "hidden": 0, "insets": 0, "slots": 0}}, **more))
    return p


class Pure(unittest.TestCase):
    def test_ready_needs_every_part(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(ra.ready(d, 3))
            p = make_ready(d, 3)
            self.assertTrue(ra.ready(d, 3))
            for part in ("review", "report3", "script", "synth"):
                with open(p[part], "rb") as f:
                    keep = f.read()
                os.remove(p[part])
                self.assertFalse(ra.ready(d, 3), part)
                with open(p[part], "wb") as f:
                    f.write(keep)
            write(p["report3"], "{broken")
            self.assertFalse(ra.ready(d, 3))

    def test_finished_only_from_the_same_copy(self):
        with tempfile.TemporaryDirectory() as d:
            p = make_ready(d, 3)
            self.assertFalse(ra.finished(d, 3))
            make_finished(d, 3)
            self.assertTrue(ra.finished(d, 3))
            write(p["script"], {"scenes": [], "changed": 1})        # the copy was corrected again
            self.assertFalse(ra.finished(d, 3))
            make_finished(d, 3, ok=False)
            self.assertFalse(ra.finished(d, 3))
            make_finished(d, 3)
            os.remove(p["mp4"])
            self.assertFalse(ra.finished(d, 3))
            for junk in ("[]", "{", '{"ok": true, "mp4": "x", "source": 5}'):
                write(p["result"], junk)
                self.assertFalse(ra.finished(d, 3))

    def test_old_mp4_is_kept_once_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            p = make_ready(d, 1)
            first = os.path.join(d, "read", "eve2.ep01.fcscript.json")
            write(first, {"scenes": []})
            make_finished(d, 1, source=first)
            kept = ra.keep_old_mp4(d, 1)
            self.assertEqual(os.path.basename(kept), "ep01.before_fix.mp4")
            self.assertFalse(os.path.exists(p["mp4"]))
            self.assertTrue(os.path.isfile(kept[:-4] + ".result.json"))
            self.assertIsNone(ra.keep_old_mp4(d, 1))                # nothing left to keep
            make_finished(d, 1, source=first)
            self.assertEqual(os.path.basename(ra.keep_old_mp4(d, 1)), "ep01.before_fix.1.mp4")
            make_ready(d, 7)
            make_finished(d, 7, source=first)
            self.assertEqual(os.path.basename(ra.keep_old_mp4(d, 7)), "ep07.unfixed.mp4")
            make_finished(d, 1)                                       # made from the copy: written over by the next export
            self.assertIsNone(ra.keep_old_mp4(d, 1))
            self.assertTrue(os.path.isfile(p["mp4"]))

    def test_totals_and_rows(self):
        eps = {"03": {"ok": True, "seconds": 100.0, "screen": {"videos": 1, "fades": 2, "slots": True}},
               "04": {"ok": True, "seconds": "x", "screen": {"videos": 2, "insets": 3}},
               "05": {"ok": False, "screen": {"slots": 50}}, "06": 7}
        t = ra.totals(eps)
        self.assertEqual((t["finished"], t["seconds"]), (2, 100.0))
        self.assertEqual(t["screenTotals"], {"videos": 3, "fades": 2, "hidden": 0, "insets": 3, "slots": 0})
        self.assertEqual(t["featuresNeverUsed"], ["hidden", "slots"])
        self.assertEqual(ra.totals({})["featuresNeverUsed"], [])
        row = ra.row_of({"ok": True, "problems": [{"kind": "silence", "seconds": 3, "message": "m", "x": 1}, 5], "voices": {"bound": 2, "missing": ["a"], "byVoice": {}}})
        self.assertEqual(row["warnings"], [{"kind": "silence", "seconds": 3, "message": "m"}])
        self.assertEqual(row["voices"], {"bound": 2, "missing": 1})
        self.assertFalse(ra.row_of(None)["ok"])


class Passes(unittest.TestCase):
    def test_made_from_and_the_two_passes(self):
        with tempfile.TemporaryDirectory() as d:
            for ep in (3, 4, 5):
                write(ra.fix_paths(d, ep)["rawScript"], {"scenes": []})
            make_ready(d, 3)
            make_finished(d, 3)                                       # 3: from its copy
            make_finished(d, 4, source=ra.fix_paths(d, 4)["rawScript"])   # 4: first mp4, no copy
            self.assertEqual([ra.made_from(d, e) for e in (3, 4, 5)], ["fixed", "unfixed", None])
            a = type("A", (), {"out": d, "episodes": [3, 4, 5], "episode_args": []})()
            run = ra.All(a)
            self.assertEqual(run.pending(), ([5], [4, 5]))
            self.assertEqual((run.kind_now(3), run.kind_now(5)), ("fixed", "unfixed"))
            make_ready(d, 5)
            self.assertEqual(run.kind_now(5), "fixed")
            run.failed[(5, "fixed")] = "x"
            self.assertEqual(run.pending(), ([], [4]))
            write(ra.fix_paths(d, 4)["rawScript"], {"scenes": [], "changed": 1})   # the script changed: that mp4 counts no more
            self.assertIsNone(ra.made_from(d, 4))

    def test_lock_held(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v2_episode.lock")
            self.assertFalse(ra.lock_held(p))
            write(p, "1")
            self.assertTrue(ra.lock_held(p))
            self.assertFalse(ra.lock_held(p, now=os.path.getmtime(p) + ra.ve.LOCK_STALE_SECONDS + 5))


class Runs(unittest.TestCase):
    def test_once_skips_finished_and_not_ready_and_writes_the_summary(self):
        with tempfile.TemporaryDirectory() as d:
            make_ready(d, 3)
            make_finished(d, 3)
            raw = ra.fix_paths(d, 4)["rawScript"]                     # 4 has its first mp4 and no copy yet
            write(raw, {"scenes": []})
            make_finished(d, 4, source=raw)
            code = ra.main(["--out", d, "--episodes", "3", "4", "--once"])
            self.assertEqual(code, 1)                                 # 4 is not made from a copy
            with io.open(os.path.join(d, "export_summary.json"), encoding="utf-8") as f:
                s = json.load(f)
            self.assertEqual((s["waiting"], s["pass2Waiting"], s["finished"], s["bySource"]), ([], ["04"], 2, {"fixed": 1, "unfixed": 1}))
            self.assertEqual((s["episodes"]["03"]["source"], s["episodes"]["04"]["source"]), ("fixed", "unfixed"))
            self.assertIn("hidden", s["featuresNeverUsed"])
            self.assertFalse(os.path.exists(os.path.join(d, "v2_run_all.lock")))
            self.assertEqual(ra.main(["--out", d, "--episodes", "3", "--once"]), 0)
            self.assertEqual(ra.main(["--out", d, "--episodes", "0"]), 2)
            self.assertEqual(ra.main(["--out", os.path.join(d, "none")]), 1)

    def test_a_failing_episode_is_written_down_and_the_rest_go_on(self):
        with tempfile.TemporaryDirectory() as d:
            make_ready(d, 3)                                          # v2_episode fails on it: the script has no lines
            make_ready(d, 4)
            make_finished(d, 4)
            code = ra.main(["--out", d, "--episodes", "3", "4", "--once"])
            self.assertEqual(code, 1)
            with io.open(os.path.join(d, "export_summary.json"), encoding="utf-8") as f:
                s = json.load(f)
            self.assertEqual(s["failed"], ["03 (fixed)"])
            self.assertIn("no lines", s["episodes"]["03"]["errors"]["fixed"])
            self.assertEqual((s["waiting"], s["pass2Waiting"]), (["03"], ["03"]))
            self.assertTrue(s["episodes"]["04"]["ok"])


if __name__ == "__main__":
    unittest.main()
