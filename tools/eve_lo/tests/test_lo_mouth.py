"""Tests for tools/eve_lo/lo_mouth.py (invented script and assets index; no game data).

Run:  python -m unittest discover -s tools/eve_lo/tests -p "test_lo_mouth*.py"
"""
import copy
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import lo_mouth as M  # noqa: E402
import lo_to_script as S  # noqa: E402


def mouth(part, primary, cx, stem):
    sfx = "" if primary else f"_m{part}"
    return {"part": part, "primary": primary, "cx": cx, "side": "left" if cx < 128 else "right",
            "files": {**{v: f"scenes/{stem}{sfx}_{v}.png" for v in "aiueo"}, "open": f"scenes/{stem}{sfx}_o.png"}}


def assets():
    a = S.Assets(None)
    a.dir = "E:/out/assets"
    a.index = {"images": {
        "d:ONE#1": {"kind": "tose", "script_names": ["KJ01"], "variants": {
            "image": "scenes/P1.png", "blink": "scenes/P1_blink.png", "mouth_sets": [mouth(1, True, 100, "P1")]}},
        "d:TWO#2": {"kind": "tose", "script_names": ["10__S_K_"], "variants": {
            "image": "scenes/P2.png", "blink": None,
            "mouth_sets": [mouth(1, False, 60, "P2"), mouth(3, True, 190, "P2")]}},
        "d:BG#3": {"kind": "scene", "variant": "scenes/P3.png"}}}
    return a


def scene(sid, member, kind, lines):
    return {"id": sid, "pov": "kyoko", "hideCharacters": True, "background": "x.png",
            "sourceImage": {"member": member, "kind": kind}, "lines": lines}


def script():
    return {"version": 1, "characters": {"narrator": {"name": "語り"}, "kyoko": {"name": "杏子"},
                                         "yuji": {"name": "雄二"}, "kenjo": {"name": "見城"},
                                         "honbucho": {"name": "本部長"}},
            "scenes": [
                scene("s1", "d:ONE#1", "tose", [
                    {"id": "a", "speaker": "yuji", "text": "よう", "voiceFile": "y.wav"},
                    {"id": "b", "speaker": "kyoko", "text": "ええ"},
                    {"id": "c", "kind": "narration", "speaker": "narrator", "text": "ガチャ"},
                    {"id": "d", "speaker": "yuji", "text": "電話だ", "offscreen": True}]),
                scene("s2", "d:TWO#2", "tose", [
                    {"id": "e", "speaker": "honbucho", "text": "うん"},
                    {"id": "f", "speaker": "honbucho", "text": "そうか"},
                    {"id": "g", "speaker": "kenjo", "text": "いや"}]),
                scene("s3", "d:BG#3", "scene", [{"id": "h", "speaker": "yuji", "text": "外だ"}])],
            "route": ["s1", "s2", "s3"]}


class TestBind(unittest.TestCase):
    def test_single_mouth(self):
        s = script()
        rep = M.bind(s, assets())
        s1 = s["scenes"][0]
        self.assertFalse(s1["hideCharacters"])
        a, b, c, d = s1["lines"]
        self.assertEqual(a["expression"], "t_P1_p1")
        ex = s["characters"]["yuji"]["expressions"]["t_P1_p1"]
        self.assertEqual(ex["image"], "E:/out/assets/scenes/P1.png")
        self.assertEqual(ex["openImage"], "E:/out/assets/scenes/P1_o.png")
        self.assertEqual(ex["vowelImages"]["a"], "E:/out/assets/scenes/P1_a.png")
        self.assertEqual(ex["blink"], "E:/out/assets/scenes/P1_blink.png")
        self.assertTrue(b["offscreen"])  # 杏子 is not in the picture
        self.assertEqual(b["offscreenReason"], "notInPicture")
        self.assertNotIn("expression", c)  # narration
        self.assertNotIn("expression", d)  # heard, not seen
        self.assertNotIn("offscreenReason", d)
        self.assertTrue(s["scenes"][2]["hideCharacters"])  # not a tose picture
        self.assertEqual(rep["pictures"]["d:ONE#1"]["owners"]["yuji"]["part"], 1)

    def test_two_mouths_by_picture_name(self):
        s = script()
        M.bind(s, assets())
        e, f, g = s["scenes"][1]["lines"]
        # 10__S_K_: 見城 left (cx 60, part 1), 本部長 right (cx 190, part 3)
        self.assertEqual(e["expression"], "t_P2_p3")
        self.assertEqual(g["expression"], "t_P2_p1")
        self.assertNotIn("blink", s["characters"]["kenjo"]["expressions"]["t_P2_p1"])

    def test_idempotent_and_reference(self):
        s = script()
        M.bind(s, assets())
        again = copy.deepcopy(s)
        M.bind(again, assets())
        self.assertEqual(s, again)
        # an episode with one scene, bound from the whole script as the reference
        ep = copy.deepcopy(script())
        ep["scenes"] = [ep["scenes"][1]]
        ep["scenes"][0]["lines"] = [{"id": "g", "speaker": "kenjo", "text": "いや"}]
        M.bind(ep, assets(), reference=script())
        self.assertEqual(ep["scenes"][0]["lines"][0]["expression"], "t_P2_p1")

    def test_build_options_scale(self):
        o = M.build_options(assets())
        self.assertEqual((o["width"], o["height"], o["kenBurns"]), (1280, 720, False))
        self.assertAlmostEqual(o["spriteScale"], 125.0)


if __name__ == "__main__":
    unittest.main()
