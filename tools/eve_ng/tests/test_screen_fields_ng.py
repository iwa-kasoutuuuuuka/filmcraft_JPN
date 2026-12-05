"""Tests for tools/eve_ng/screen_fields_ng.py.

Run:  python -m unittest discover -s tools/eve_ng/tests
A donor (a fresh conversion) and an adapted episode are made by hand; the ids follow the converter's
(`r001-01-003`, an added line `…-g01`), the texts and names are invented.
"""
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import screen_fields_ng as F  # noqa: E402

AMB = "G:/dump/環境音/env001.wav"
LSE = {"file": "G:/dump/効果音/lse002.wav", "gainDb": -14.0}


def ln(i, sp="hero", **kw):
    d = {"id": i, "speaker": sp, "text": "t"}
    if sp == "narrator":
        d["kind"] = "narration"
    d.update(kw)
    return d


def donor():
    m = {"fps": 30, "levels": [0, 60, 200, 0]}
    return {"version": 1, "characters": {"hero": {"name": "H"}, "amy": {"name": "A", "expressions": {"bs1": {"image": "a.png"}}},
                                         "bob": {"name": "B", "expressions": {"bs2": {"image": "b.png"}}}},
            "scenes": [
                {"id": "r001-01", "ambience": AMB, "transition": "fade", "lines": [
                    ln("r001-01-001", "amy", expression="bs1", slot=3, voiceFile="G:/v/A0001.wav", mouth=m),
                    ln("r001-01-002", offscreen=True),
                    ln("r001-01-003", ambience=LSE, offscreen=True),          # a loop effect starts (cut below)
                    ln("r001-01-004", "amy", expression="bs1", slot=3, voiceFile="G:/v/A0002.wav", mouth="mouth/a0002.mouth.json"),
                    ln("r001-01-005", ambience="", offscreen=True),           # stops
                    ln("r001-01-006", "amy", expression="bs1", voiceFile="G:/v/A0003.wav", mouth={"fps": 30, "levels": [0, 0]}),
                    ln("r001-01-007", ambience=AMB, offscreen=True),          # after the last line kept
                ]},
                {"id": "r001-02", "hideCharacters": True, "lines": [
                    ln("r001-02-001", "amy", voiceFile="G:/v/A0004.wav", mouth=m),
                    ln("r001-02-002"),
                ]},
                {"id": "r001-03", "lines": [
                    ln("r001-03-001", "bob", expression="bs2", slot=1),
                    ln("r001-03-002", "amy", offscreen=True, voiceFile="G:/v/A0005.wav"),   # no mouth data
                    ln("r001-03-003", sfx="G:/dump/効果音/se001.wav", offscreen=True),
                ]},
            ]}


def adapted():
    """The donor's ids, cut and rewritten as an adaptation would, from an older conversion."""
    return {"version": 1, "title": "ep", "characters": {"hero": {"name": "H"}, "amy": {"name": "A", "expressions": {"bs1": {"image": "a.png"}}},
                                                        "bob": {"name": "B", "expressions": {"bs2": {"image": "b.png"}}}},
            "scenes": [
                {"id": "r001-01", "transition": "cut", "lines": [
                    ln("r001-01-001", "amy", expression="bs1", slot=3, voiceFile="G:/v/A0001.wav"),
                    ln("r001-01-002", slot=2),                                # an old slot: dropped when off screen
                    # r001-01-003 cut: its loop start moves to the next line kept
                    ln("r001-01-004", "amy", expression="bs1", slot=3, voiceFile="G:/v/A0002.wav"),
                    ln("r001-01-g01", generated=True),                        # added: as the hero's line before
                    ln("r001-01-005", sfx="G:/dump/環境音/env001.wav"),       # the old one-shot of a loop
                    ln("r001-01-006", "amy", expression="bs1", voiceFile="G:/v/A0003.wav", text="rewritten"),
                    ln("r001-01-g02", "narrator", generated=True),
                ]},
                {"id": "r001-02", "lines": [
                    ln("r001-02-001", "amy", voiceFile="G:/v/A0004.wav"),
                    ln("r001-02-g01", generated=True),
                ]},
                {"id": "r001-03", "lines": [
                    ln("r001-03-g01", "amy", generated=True),                 # amy's later line is off screen
                    ln("r001-03-g02", "bob", generated=True),                 # shown: bob's picture (from the donor; his line is cut)
                    ln("r001-03-002", "amy", voiceFile="G:/v/A0005.wav"),
                    ln("r001-03-g03", "carl", generated=True),                # nobody the scene shows
                    ln("r001-03-003", sfx="G:/dump/効果音/se001.wav"),
                ]},
                {"id": "r999-01", "lines": [ln("r999-01-001", "amy", voiceFile="G:/v/A0001.wav")]},
            ]}


class ScreenFieldsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sf_ng_")
        self.dd = os.path.join(self.tmp, "donor")
        os.makedirs(os.path.join(self.dd, "mouth"))
        with open(os.path.join(self.dd, "mouth", "a0002.mouth.json"), "w", encoding="utf-8") as f:
            json.dump({"fps": 30, "levels": [0, 255, 0]}, f)
        self.donor = F.Donor(donor(), self.dd)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def copy(self, mode="sidecar"):
        s = adapted()
        cp = F.Copier(self.donor, os.path.join(self.tmp, "out"), mode)
        r = cp.episode(s)
        lines = {x["id"]: x for sc in s["scenes"] for x in sc["lines"]}
        return s, lines, r, cp

    def test_offscreen(self):
        s, L, r, _ = self.copy()
        self.assertTrue(L["r001-01-002"]["offscreen"])
        self.assertNotIn("slot", L["r001-01-002"])                   # a slot on an off screen line is dropped
        self.assertNotIn("offscreen", L["r001-01-001"])
        self.assertTrue(L["r001-01-g01"]["offscreen"])               # the hero's line before is off screen
        self.assertNotIn("offscreen", L["r001-01-g02"])              # narration
        self.assertNotIn("offscreen", L["r001-02-g01"])              # a hideCharacters scene
        self.assertTrue(s["scenes"][1]["hideCharacters"])            # filled from the donor
        self.assertTrue(L["r001-03-g01"]["offscreen"])               # amy's line after is off screen
        self.assertNotIn("offscreen", L["r001-03-g02"])
        self.assertEqual((L["r001-03-g02"]["expression"], L["r001-03-g02"]["slot"]), ("bs2", 1))
        self.assertTrue(L["r001-03-g03"]["offscreen"])               # not shown in the scene at all
        w = r["written"]
        self.assertEqual(w["line.offscreen (decided: the speaker's line before)"], 1)
        self.assertEqual(w["line.offscreen (decided: the speaker's line after)"], 1)
        self.assertEqual(w["line.offscreen (decided: the speaker is not shown in the scene)"], 1)

    def test_the_adaptation_showing_the_speaker_wins(self):
        s = adapted()
        s["scenes"][0]["lines"][1]["expression"] = "x"
        cp = F.Copier(self.donor, self.tmp, "none")
        r = cp.episode(s)
        self.assertNotIn("offscreen", s["scenes"][0]["lines"][1])
        self.assertEqual(r["notWritten"]["offscreen: the adaptation shows the speaker (expression)"], 1)

    def test_ambience(self):
        s, L, r, _ = self.copy()
        self.assertEqual(s["scenes"][0]["ambience"], AMB)
        self.assertEqual(L["r001-01-004"]["ambience"], LSE)          # moved from the line cut
        self.assertEqual(L["r001-01-005"]["ambience"], "")
        self.assertNotIn("sfx", L["r001-01-005"])                    # the old one-shot of a loop
        self.assertEqual(L["r001-03-003"]["sfx"], "G:/dump/効果音/se001.wav")  # a real effect stays
        self.assertFalse(any("ambience" in x for x in s["scenes"][2]["lines"]))
        self.assertNotIn("ambience", s["scenes"][2])
        w, n = r["written"], r["notWritten"]
        self.assertEqual(w["line.ambience moved from a line cut"], 1)
        self.assertEqual((w["line.ambience start"], w["line.ambience stop"], w["line.sfx loop removed"]), (1, 1, 1))
        self.assertEqual(n["ambience: change after the last line kept in the scene (dropped)"], 1)
        self.assertEqual(s["scenes"][0]["transition"], "cut")       # the episode's own value
        self.assertEqual(n["scene.transition: the episode's own value kept"], 1)

    def test_mouth_sidecar_and_scene_unknown(self):
        s, L, r, cp = self.copy()
        self.assertEqual(L["r001-01-001"]["mouth"], "mouth/a0001.mouth.json")
        self.assertEqual(L["r001-01-004"]["mouth"], "mouth/a0002.mouth.json")   # read from the donor's file
        self.assertEqual(L["r001-01-006"]["mouth"], "mouth/silent_2.mouth.json")
        self.assertNotIn("mouth", L["r001-03-002"])
        self.assertEqual(L["r999-01-001"]["mouth"], "mouth/a0001.mouth.json")   # a scene the donor lacks
        self.assertEqual(r["notWritten"]["mouth: no data for the recording"], 1)
        self.assertEqual(r["notWritten"]["scene not in the donor"], 1)
        self.assertEqual(cp.write_mouths(), 4)
        with open(os.path.join(self.tmp, "out", "mouth", "a0002.mouth.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"fps": 30, "levels": [0, 255, 0]})
        self.assertEqual(cp.write_mouths(), 0)                       # unchanged files are not rewritten

    def test_mouth_inline_and_none(self):
        _, L, _, _ = self.copy("inline")
        self.assertEqual(L["r001-01-001"]["mouth"], {"fps": 30, "levels": [0, 60, 200, 0]})
        _, L, r, _ = self.copy("none")
        self.assertFalse(any("mouth" in x for x in L.values()))

    def test_mouth_file_names_are_safe(self):
        self.assertEqual(F.mouth_file_name("a01", [0, 0]), "silent_2.mouth.json")
        self.assertEqual(F.mouth_file_name("A01", [1]), "A01.mouth.json")
        self.assertRegex(F.mouth_file_name("../x", [1]), r"^v[0-9a-f]{8}\.mouth\.json$")

    def test_main(self):
        din, dout = os.path.join(self.tmp, "in"), os.path.join(self.tmp, "out")
        os.makedirs(din)
        dp = os.path.join(self.dd, "eve_ng.fcscript.json")
        with open(dp, "w", encoding="utf-8") as f:
            json.dump(donor(), f, ensure_ascii=False)
        with open(os.path.join(din, "eve_ng.ep01.fcscript.json"), "w", encoding="utf-8") as f:
            json.dump(adapted(), f, ensure_ascii=False)
        self.assertEqual(F.main(["--donor", dp, "--in", din, "--out", din]), 2)
        self.assertEqual(F.main(["--donor", dp, "--in", din, "--out", dout]), 0)
        with open(os.path.join(dout, "screen_fields.report.json"), encoding="utf-8") as f:
            rep = json.load(f)
        self.assertEqual(rep["written"]["line.mouth"], 5)
        self.assertEqual(rep["mouthFiles"], 4)
        self.assertTrue(os.path.isfile(os.path.join(dout, "mouth", "a0001.mouth.json")))
        with open(os.path.join(din, "eve_ng.ep01.fcscript.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), adapted())                # the adapted episode is only read
        # an episode that shares no line with the donor: nothing but the report
        bad = {"version": 1, "scenes": [{"id": "x", "lines": [ln("x-001")]}]}
        with open(os.path.join(din, "eve_ng.ep02.fcscript.json"), "w", encoding="utf-8") as f:
            json.dump(bad, f)
        self.assertEqual(F.main(["--donor", dp, "--in", din, "--out", os.path.join(self.tmp, "out2")]), 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "out2", "eve_ng.ep01.fcscript.json")))

    def test_hostile(self):
        d = F.Donor({"scenes": [None, {"id": 3}, {"id": "s", "lines": [None, {"id": 5}, {"id": "s-1", "mouth": "../../nope.json",
                                                                                      "voiceFile": "v.wav"}]}]}, self.tmp)
        self.assertIsNone(d.mouth_levels("../../nope.json"))
        self.assertIsNone(d.mouth_levels(7))
        cp = F.Copier(d, self.tmp)
        r = cp.episode({"scenes": [{"id": "s", "lines": [{"id": "s-1", "voiceFile": "v.wav", "speaker": "a"}, "junk"]}, 4]})
        self.assertEqual(r["notWritten"]["mouth: the donor's file is unreadable"], 1)
        self.assertEqual(cp.episode({"scenes": "no"})["known"], 0)
        self.assertIsNone(F.amb_key({"file": 3}))
        self.assertEqual(F.amb_value(F.amb_key({"file": "a", "gainDb": True})), "a")


if __name__ == "__main__":
    unittest.main()
