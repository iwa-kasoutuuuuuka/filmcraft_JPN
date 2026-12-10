"""Tests for tools/eve_ng/sprite_variants_ng.py.

Run:  python -m unittest discover -s tools/eve_ng/tests
A flat sprite folder (a few bytes per picture; the tool only checks that they exist) and a manifest
are made by hand in a temp directory; the names are invented.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import sprite_variants_ng as V  # noqa: E402

KINDS = ("closed", "open", "a", "i", "u", "e", "o")


def entry(base, order=(0, 1, 2), uncertain=False, status="ok"):
    return {"base": base, "status": status, "frame_order": list(order), "rank_uncertain": uncertain,
            "frame0_is_closed": order[0] == 0, "files": [f"{base}_{k}.png" for k in KINDS]}


class SpriteVariantsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sv_ng_")
        self.spr = os.path.join(self.tmp, "sprites")
        self.src = os.path.join(self.tmp, "in")
        self.out = os.path.join(self.tmp, "out")
        for d in (self.spr, self.src, os.path.join(self.src, "mouth"), os.path.join(self.src, "pics")):
            os.makedirs(d)
        manifest = [entry("bs00100"), entry("bs00200", (2, 1, 0)), entry("bs00300", uncertain=True),
                    entry("bs00400", status="failed"), entry("bs00500")]
        for e in manifest:
            for k in KINDS:
                if e["base"] == "bs00500" and k == "open":
                    continue  # its pictures are incomplete
                if e["base"] == "bs00100" and k == "u":
                    continue  # one vowel missing
                open(os.path.join(self.spr, f"{e['base']}_{k}.png"), "wb").close()
        with open(os.path.join(self.spr, V.MANIFEST), "w", encoding="utf-8") as f:
            json.dump({"sprites": manifest}, f)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def script(self):
        pic = "G:/dump/bust/"
        return {"version": 1, "characters": {
            "hero": {"name": "H", "expressions": {
                "bs00100": {"image": pic + "bs00100.png"},
                "bs00200": {"image": pic + "bs00200.png"},
                "set": {"image": pic + "bs00100.png", "openImage": "mine.png"}}},
            # a stand-in name: the same person's pictures under another speaker id
            "standin": {"name": "S", "expressions": {
                "bs00200": {"image": pic + "bs00200.png"},
                "bs00300": {"image": pic + "bs00300.png"},
                "bs00400": {"image": pic + "bs00400.png"},
                "bs00500": {"image": pic + "bs00500.png"},
                "bs00900": {"image": pic + "bs00900.png"},
                "other": {"image": "pics/face.png"}}}},
            "scenes": [{"id": "s1", "background": "pics/bg.png", "ambience": {"file": "pics/loop.wav", "gainDb": -14},
                        "lines": [{"id": "s1-001", "speaker": "hero", "text": "x", "voiceFile": "G:/v/a.wav",
                                   "mouth": "mouth/a.mouth.json", "ambience": "pics/loop2.wav"}]}]}

    def run_apply(self, **kw):
        s = self.script()
        rep = V.apply(s, V.Sprites(self.spr), self.out, **kw)
        return s, rep

    def test_fill_open_vowels_and_closed(self):
        s, rep = self.run_apply()
        hero = s["characters"]["hero"]["expressions"]
        e1 = hero["bs00100"]
        self.assertTrue(e1["openImage"].endswith("/bs00100_open.png"))
        self.assertEqual(sorted(e1["vowelImages"]), ["a", "e", "i", "o"])   # _u is missing
        self.assertTrue(e1["image"].endswith("bs00100.png"))               # frame 0 closed: the sprite stays
        e2 = hero["bs00200"]
        self.assertTrue(e2["image"].endswith("/bs00200_closed.png"))       # drawn open: replaced
        self.assertTrue(os.path.isabs(e2["image"]))
        self.assertEqual(hero["set"]["openImage"], "mine.png")             # kept without --overwrite
        c = rep["counts"]
        self.assertEqual(c["image replaced by _closed (sprite drawn with an open mouth)"], 2)  # hero and stand-in
        self.assertEqual(c["openImage already set (kept)"], 1)
        self.assertEqual(c["vowelImages incomplete"], 2)

    def test_standin_and_reasons(self):
        s, rep = self.run_apply()
        st = s["characters"]["standin"]["expressions"]
        self.assertTrue(st["bs00200"]["image"].endswith("bs00200_closed.png"))
        self.assertIn("openImage", st["bs00300"])                          # uncertain: filled as 0, 1, 2
        self.assertTrue(st["bs00300"]["image"].endswith("bs00300.png"))
        self.assertNotIn("openImage", st["bs00400"])                       # failed
        self.assertNotIn("openImage", st["bs00500"])                       # pictures missing
        self.assertNotIn("openImage", st["bs00900"])                       # not in the manifest
        self.assertNotIn("openImage", st["other"])
        n = rep["notFilled"]
        self.assertEqual(n["manifest status failed"], 1)
        self.assertEqual(n["mouth pictures missing"], 1)
        self.assertEqual(n["not in the manifest"], 1)
        self.assertEqual(n["not a bsNNNNN sprite"], 1)
        self.assertEqual(rep["counts"]["frame order uncertain (filled as 0, 1, 2)"], 1)

    def test_skip_uncertain_overwrite_relative(self):
        s, rep = self.run_apply(skip_uncertain=True, overwrite=True, paths="relative")
        self.assertNotIn("openImage", s["characters"]["standin"]["expressions"]["bs00300"])
        self.assertEqual(rep["notFilled"]["frame order uncertain (skipped)"], 1)
        oi = s["characters"]["hero"]["expressions"]["set"]["openImage"]
        self.assertEqual(oi, "../sprites/bs00100_open.png")

    def test_already_applied_is_stable(self):
        s, _ = self.run_apply()
        again = V.apply(s, V.Sprites(self.spr), self.out)
        self.assertNotIn("image replaced by _closed (sprite drawn with an open mouth)", again["counts"])
        self.assertNotIn("filled", again["counts"])

    def test_rebase_relative_paths(self):
        s = self.script()
        n = V.rebase_script(s, self.src, self.out)
        sc = s["scenes"][0]
        self.assertEqual(sc["background"], "../in/pics/bg.png")
        self.assertEqual(sc["ambience"]["file"], "../in/pics/loop.wav")
        ln = sc["lines"][0]
        self.assertEqual(ln["mouth"], "../in/mouth/a.mouth.json")
        self.assertEqual(ln["ambience"], "../in/pics/loop2.wav")
        self.assertEqual(ln["voiceFile"], "G:/v/a.wav")                    # absolute: as it is
        self.assertEqual(s["characters"]["standin"]["expressions"]["other"]["image"], "../in/pics/face.png")
        self.assertEqual(n, 6)                                              # with the relative openImage
        self.assertEqual(V.rebase_script(s, self.out, self.out), 0)

    def test_main_writes_another_folder_and_refuses_the_same(self):
        p = os.path.join(self.src, "ep.fcscript.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(self.script(), f)
        self.assertEqual(V.main(["--in", self.src, "--out", self.src, "--sprites", self.spr]), 2)
        self.assertEqual(V.main(["--in", self.src, "--out", self.out, "--sprites", self.spr]), 0)
        with open(os.path.join(self.out, "ep.fcscript.json"), encoding="utf-8") as f:
            s = json.load(f)
        self.assertIn("openImage", s["characters"]["hero"]["expressions"]["bs00100"])
        with open(p, encoding="utf-8") as f:
            self.assertNotIn("openImage", json.load(f)["characters"]["hero"]["expressions"]["bs00100"])  # input unchanged
        with open(os.path.join(self.out, "sprite_variants.report.json"), encoding="utf-8") as f:
            rep = json.load(f)
        self.assertEqual(rep["counts"]["filled"], 5)
        self.assertEqual(V.main(["--in", self.src, "--out", self.out, "--sprites", os.path.join(self.tmp, "none")]), 2)

    def test_hostile_inputs(self):
        self.assertIsNone(V.base_of(None))
        self.assertIsNone(V.base_of("x" * 5000))
        self.assertEqual(V.base_of("a\\b\\BS01234_closed.png"), "bs01234")
        rep = V.apply({"characters": {"a": None, "b": {"expressions": [1, 2]}, "c": {"expressions": {"x": 3}}}},
                      V.Sprites(self.spr), self.out)
        self.assertEqual(rep["counts"], {})
        self.assertEqual(V.apply({"characters": []}, V.Sprites(self.spr), self.out)["counts"], {})
        with open(os.path.join(self.spr, V.MANIFEST), "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertIsNotNone(V.Sprites(self.spr).problem)


if __name__ == "__main__":
    unittest.main()
