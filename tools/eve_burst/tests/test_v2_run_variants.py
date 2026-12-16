import io
import json
import os
import struct
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import v2_run_variants as rv  # noqa: E402
from episode_run import sha256_of  # noqa: E402


def write(p, v):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))


def read(p):
    with io.open(p, encoding="utf-8") as f:
        return json.load(f)


def make_png(p, w=640, h=448):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", w, h) + b"\x08\x06\0\0\0")


def script():
    return {"characters": {"koj": {"name": "小次郎", "defaultExpression": "00ad", "expressions": {
                "00ad": {"image": "../pics/koj00ad.png"}, "09ad": {"image": "../pics/koj09ad.png"}}},
            "aka": {"name": "茜", "expressions": {"01ad": {"image": "../pics/aka01ad_closed.png"}}}},
            "scenes": [{"id": "s1", "lines": [{"id": "a1", "speaker": "koj", "text": "あ"}, {"id": "a2", "speaker": "aka", "text": "あ"},
                                              {"id": "a3", "speaker": "zzz", "text": "あ"}, {"id": "a4", "speaker": 5, "text": "あ"}]}]}


def report(**status):
    return {"pictures": {"koj00ad": {"kinds": {k: {"status": status.get(k, "ok")} for k in ("a", "i", "blink")}}}}


class Env:
    def __init__(self, d, ep=3):
        self.d, self.ep = d, ep
        self.cut, self.gen = os.path.join(d, "sprites"), os.path.join(d, "v2", "sprites_gen")
        self.out = os.path.join(d, "v2").replace("\\", "/")
        self.p = rv.paths(self.out, ep)
        write(self.p["script"], script())
        make_png(os.path.join(self.cut, "aka", "aka01ad_a.png"))
        make_png(os.path.join(self.cut, "aka", "aka09ad_a.png"))              # a sprite the episode does not show
        for n in ("koj00ad_a", "koj00ad_i", "koj09ad_a"):
            make_png(os.path.join(self.gen, n + ".png"))
        make_png(os.path.join(self.gen, "_rejected", "koj00ad_blink.png"))
        write(os.path.join(self.gen, "paste_report.json"), report())

    def now(self, audio="fix"):
        return rv.fingerprint(read(self.p["script"]), sha256_of(self.p["script"]), self.cut, self.gen, read(os.path.join(self.gen, "paste_report.json")),
                              rv.audio_for(self.out, self.ep, audio))

    def retake(self, *ids, more=()):
        os.makedirs(self.p["wavs"] + "2", exist_ok=True)
        write(self.p["wavs"] + "2.synth.json", {"lines": [{"id": i, "take": 2} for i in ids] + [{"id": i} for i in more] + [5, {"take": 1}]})

    def finish(self):
        write(self.p["mp4"], "mp4")
        write(self.p["result"], {"ok": True, "mp4": self.p["mp4"], "seconds": 60.0,
                                 "variants": {"files": 3, "fromCutOutSet": 1, "fromExtra": 2, "stillWithoutMouth": {"aka05ad": 2},
                                              "mouthLinesBefore": {"voicedLinesOnScreen": 10, "mouthMoves": 4, "percent": 40.0},
                                              "mouthLinesAfter": {"voicedLinesOnScreen": 10, "mouthMoves": 9, "percent": 90.0}}})
        write(self.p["made"], self.now())


class Pure(unittest.TestCase):
    def test_shown_bases(self):
        self.assertEqual(rv.shown_bases(script()), ["aka01ad", "koj00ad"])       # koj09ad is never shown
        for bad in (None, 3, {"characters": 5, "scenes": [{"lines": [{"speaker": "x"}]}]}, {"characters": {"x": 3}, "scenes": [{"lines": [{"speaker": "x"}]}]}):
            self.assertEqual(rv.shown_bases(bad), [])

    def test_fingerprint_follows_only_what_the_episode_shows(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d)
            a = e.now()
            self.assertEqual(sorted(a["pictures"]), ["aka01ad", "koj00ad"])
            self.assertEqual(sorted(a["pictures"]["koj00ad"]["extra"]), ["koj00ad_a.png", "koj00ad_i.png"])     # nothing of _rejected/
            self.assertEqual(sorted(a["pictures"]["aka01ad"]["cut"]), ["aka01ad_a.png"])
            self.assertEqual(e.now()["digest"], a["digest"])
            make_png(os.path.join(e.gen, "koj09ad_i.png"))                         # a sprite that is not shown
            make_png(os.path.join(e.gen, "_rejected", "koj00ad_u.png"))
            self.assertEqual(e.now()["digest"], a["digest"])
            make_png(os.path.join(e.gen, "koj00ad_blink.png"))                     # a new ok picture of a shown sprite
            b = e.now()
            self.assertNotEqual(b["digest"], a["digest"])
            write(os.path.join(e.gen, "paste_report.json"), report(i="failed"))    # one thrown out
            c = e.now()
            self.assertNotEqual(c["digest"], b["digest"])
            self.assertNotIn("koj00ad_i.png", c["pictures"]["koj00ad"]["extra"])
            make_png(os.path.join(e.cut, "aka", "aka01ad_blink.png"))              # the cut-out set grew
            self.assertNotEqual(e.now()["digest"], c["digest"])
            x = e.now()["digest"]
            write(e.p["script"], dict(script(), title="x"))                        # the copy was corrected
            self.assertNotEqual(e.now()["digest"], x)
            self.assertTrue(rv.fingerprint(None, None, os.path.join(d, "no"), os.path.join(d, "no"), None)["digest"])

    def test_state_and_keep_old(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d)
            self.assertEqual(rv.state(e.out, 3, e.now()), "new")
            e.finish()
            self.assertEqual(rv.state(e.out, 3, e.now()), "done")
            make_png(os.path.join(e.gen, "koj00ad_blink.png"))
            self.assertEqual(rv.state(e.out, 3, e.now()), "changed")
            kept = rv.keep_old(e.out, 3)
            self.assertEqual(os.path.basename(kept), "ep03.withvariants_v1.mp4")
            self.assertTrue(read(kept[:-4] + ".result.json")["ok"])
            self.assertEqual(rv.state(e.out, 3, e.now()), "new")                   # and a half-written file would not be kept as _v2
            write(e.p["mp4"], "half")
            self.assertEqual(rv.state(e.out, 3, e.now()), "new")
            e.finish()
            make_png(os.path.join(e.gen, "koj00ad_i.png"), 641, 448)
            time.sleep(0.01)
            self.assertEqual(os.path.basename(rv.keep_old(e.out, 3)), "ep03.withvariants_v2.mp4")
            self.assertIsNone(rv.keep_old(e.out, 3))
            os.remove(e.p["made"])                                                 # made before this tool kept a record
            e2 = Env(d, 1)
            write(e2.p["mp4"], "mp4")
            write(e2.p["result"], {"ok": True, "mp4": e2.p["mp4"]})
            self.assertEqual(rv.state(e2.out, 1, e2.now()), "changed")

    def test_audio_fix2_only_where_a_line_was_spoken_again(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d)
            self.assertEqual(rv.audio_for(e.out, 3, "fix2")["kind"], "fix")       # no fix2 at all
            e.retake(more=("a1", "a2"))
            self.assertEqual(rv.audio_for(e.out, 3, "fix2")["kind"], "fix")       # a fix2 without a take
            e.finish()
            self.assertEqual(rv.state(e.out, 3, e.now("fix2")), "done")           # so nothing to make again
            e.retake("a2", "a1")
            au = rv.audio_for(e.out, 3, "fix2")
            self.assertEqual((au["kind"], au["takes"], au["wavs"].endswith("eve2.ep03.fix2"), au["synth"].endswith("eve2.ep03.fix2.synth.json")),
                             ("fix2", ["a1", "a2"], True, True))
            self.assertEqual(rv.audio_for(e.out, 3, "fix")["kind"], "fix")
            self.assertEqual(rv.state(e.out, 3, e.now("fix")), "done")            # the records made with fix still count
            self.assertEqual(rv.state(e.out, 3, e.now("fix2")), "changed")        # fix -> fix2 is a change
            write(e.p["made"], e.now("fix2"))
            self.assertEqual(rv.state(e.out, 3, e.now("fix2")), "done")
            self.assertEqual(rv.state(e.out, 3, e.now("fix")), "changed")
            e.retake("a2", "a1", "a3")                                            # one more line spoken again
            self.assertEqual(rv.state(e.out, 3, e.now("fix2")), "changed")
            write(e.p["wavs"] + "2.synth.json", "{broken")
            self.assertEqual(rv.audio_for(e.out, 3, "fix2")["kind"], "fix")

    def test_rows_and_totals(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d)
            e.finish()
            row = rv.row_of(read(e.p["result"]))
            self.assertEqual((row["fromExtra"], row["mouthLinesWithout"]["percent"], row["mouthLinesWith"]["percent"]), (2, 40.0, 90.0))
            t = rv.totals({"03": row, "04": row, "05": {"ok": False}, "06": 5, "07": {"ok": True, "mouthLinesWith": {"mouthMoves": "x"}}})
            self.assertEqual((t["finished"], t["voicedLinesOnScreen"], t["percentWithout"], t["percentWith"], t["stillWithoutMouth"]), (3, 20, 40.0, 90.0, {"aka05ad": 4}))
            self.assertIsNone(rv.totals({})["percentWith"])
            self.assertFalse(rv.row_of(None)["ok"])


class Runs(unittest.TestCase):
    def test_done_is_left_alone_and_a_failure_is_written_down(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d)
            e.finish()
            Env(d, 4)                                                              # 4: its copy is not ready
            args = ["--out", e.out, "--sprites", e.cut, "--episodes", "3", "4"]
            self.assertEqual(rv.main(args + ["--dry-run"]), 0)
            self.assertFalse(os.path.exists(os.path.join(e.out, "export_variants_summary.json")))
            self.assertEqual(rv.main(args), 1)
            s = read(os.path.join(e.out, "export_variants_summary.json"))
            self.assertEqual((s["notDone"], s["failed"], s["finished"], s["percentWith"]), (["04"], ["04"], 1, 90.0))
            self.assertEqual((s["episodes"]["03"]["state"], s["episodes"]["04"]["state"]), ("done", "new"))
            self.assertEqual((s["episodes"]["03"]["audio"], s["episodes"]["03"]["retakenLines"], s["byAudio"], s["audioAsked"]), ("fix", 0, {"fix": 1, "fix2": 0}, "fix"))
            e.retake("a1")
            write(e.p["made"], e.now("fix2"))
            self.assertEqual(rv.main(args + ["--audio", "fix2"]), 1)
            s = read(os.path.join(e.out, "export_variants_summary.json"))
            self.assertEqual((s["episodes"]["03"]["state"], s["episodes"]["03"]["audio"], s["episodes"]["03"]["retakenLines"], s["byAudio"], s["retakenLines"]),
                             ("done", "fix2", 1, {"fix": 0, "fix2": 1}, 1))
            write(e.p["made"], e.now())
            self.assertIn("not ready", s["episodes"]["04"]["error"])
            self.assertEqual(open(e.p["mp4"]).read(), "mp4")
            self.assertFalse(os.path.exists(os.path.join(e.out, "v2_run_variants.lock")))
            self.assertEqual(rv.main(["--out", e.out, "--episodes", "0"]), 2)
            self.assertEqual(rv.main(["--out", os.path.join(d, "none")]), 1)


if __name__ == "__main__":
    unittest.main()
