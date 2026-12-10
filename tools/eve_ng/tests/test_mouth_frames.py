import json
import os
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import mouth_frames as mf  # noqa: E402

SKIN = (250, 220, 200)
LINE = (120, 70, 60)
RED = (200, 40, 70)


def sprite(w=60, h=80, seed=3):
    """Noisy skin-coloured figure on a transparent canvas (noise so that a match is unique)."""
    rng = np.random.default_rng(seed)
    a = np.zeros((h, w, 4), np.uint8)
    a[8:, 6:-6, :3] = np.array(SKIN) + rng.integers(-6, 7, (h - 8, w - 12, 3))
    a[8:, 6:-6, 3] = 255
    return a


def mouth(kind, fw=16, fh=12):
    """A mouth frame: skin with a line (closed), a small (half) or big (wide) red hole."""
    f = np.zeros((fh, fw, 4), np.uint8)
    f[..., :3] = SKIN
    f[..., 3] = 255
    if kind == "closed":
        f[6, 3:13, :3] = LINE
    elif kind == "half":
        f[5:8, 4:12, :3] = RED
    else:
        f[3:10, 3:13, :3] = RED
    return f


def with_mouth(sp, frame, x, y):
    out = sp.copy()
    h, w = frame.shape[:2]
    out[y:y + h, x:x + w, :3] = frame[..., :3]
    return out


class Frames(unittest.TestCase):
    def test_split_strip(self):
        strip = np.concatenate([mouth("closed"), mouth("half"), mouth("wide")], axis=1)
        fr = mf.split_strip(strip)
        self.assertEqual(len(fr), 3)
        self.assertEqual(fr[2].shape, (12, 16, 4))
        self.assertTrue((fr[1] == mouth("half")).all())

    def test_split_strip_rejects_bad_shapes(self):
        self.assertIsNone(mf.split_strip(np.zeros((12, 50, 4), np.uint8)))  # 50 % 3 != 0
        self.assertIsNone(mf.split_strip(np.zeros((12, 48, 3), np.uint8)))  # no alpha
        self.assertIsNone(mf.split_strip(np.zeros((0, 48, 4), np.uint8)))
        self.assertIsNone(mf.split_strip(None))

    def test_find_place_exact(self):
        sp = with_mouth(sprite(), mouth("closed"), 21, 33)
        x, y, mad, exact, ties = mf.find_place(sp, mouth("closed"))
        self.assertEqual((x, y), (21, 33))
        self.assertEqual(mad, 0.0)
        self.assertEqual(exact, 1.0)
        self.assertEqual(ties, 1)

    def test_find_place_ignores_transparent_template_pixels(self):
        fr = mouth("closed")
        fr[:, :3, 3] = 0  # a transparent left edge, with colours that do not match anything
        fr[:, :3, :3] = (0, 255, 0)
        sp = with_mouth(sprite(), mouth("closed"), 10, 40)
        x, y, mad, exact, _ = mf.find_place(sp, fr)
        self.assertEqual((x, y), (10, 40))
        self.assertEqual(mad, 0.0)

    def test_find_place_frame_larger_than_sprite(self):
        self.assertIsNone(mf.find_place(np.zeros((10, 10, 4), np.uint8), mouth("closed")))

    def test_find_place_empty_template(self):
        fr = mouth("closed")
        fr[..., 3] = 0
        self.assertIsNone(mf.find_place(sprite(), fr))

    def test_find_place_reports_a_poor_match(self):
        sp = sprite()
        fr = mouth("wide")  # not in the sprite at all
        x, y, mad, exact, _ = mf.find_place(sp, fr)
        self.assertGreater(mad, 1.0)
        self.assertLess(exact, 0.9)

    def test_paste_keeps_alpha_and_outside(self):
        sp = sprite()
        sp[40, 30, 3] = 0  # a hole in the silhouette under the mouth
        fr = mouth("wide")
        out = mf.paste_frame(sp, fr, 20, 36)
        self.assertEqual(int(out[40, 30, 3]), 0)
        self.assertTrue((out[..., 3] == sp[..., 3]).all())
        self.assertTrue((out[:36] == sp[:36]).all())
        self.assertTrue((out[36:48, 20:36, :3] == fr[..., :3]).all() or out[40, 30, 3] == 0)
        self.assertTrue((out[:, :20] == sp[:, :20]).all())

    def test_paste_blends_by_frame_alpha(self):
        sp = sprite()
        fr = mouth("wide")
        fr[0, 0] = (0, 0, 0, 0)  # transparent: the sprite stays
        out = mf.paste_frame(sp, fr, 20, 36)
        self.assertTrue((out[36, 20] == sp[36, 20]).all())

    def test_paste_outside_canvas_is_a_copy(self):
        sp = sprite()
        out = mf.paste_frame(sp, mouth("wide"), 55, 75)
        self.assertTrue((out == sp).all())

    def test_rank_closed_half_wide(self):
        fr = [mouth("closed"), mouth("half"), mouth("wide")]
        order, _, unc = mf.rank_frames(fr)
        self.assertEqual(order, [0, 1, 2])
        self.assertFalse(unc)

    def test_rank_reversed_strip(self):
        # a sprite drawn with an open mouth: frame 0 is the widest, frame 2 the closed one
        fr = [mouth("wide"), mouth("half"), mouth("closed")]
        order, _, unc = mf.rank_frames(fr)
        self.assertEqual(order, [2, 1, 0])
        self.assertFalse(unc)

    def test_rank_middle_frame_first(self):
        fr = [mouth("half"), mouth("closed"), mouth("wide")]
        order, _, _ = mf.rank_frames(fr)
        self.assertEqual(order, [1, 0, 2])

    def test_rank_identical_frames_is_uncertain_and_keeps_order(self):
        fr = [mouth("closed")] * 3
        order, _, unc = mf.rank_frames(fr)
        self.assertEqual(order, [0, 1, 2])
        self.assertTrue(unc)

    def test_rank_wrong_frame_count(self):
        order, _, unc = mf.rank_frames([mouth("closed")])
        self.assertEqual(order, [0])
        self.assertTrue(unc)

    def test_kinds(self):
        self.assertEqual(set(mf.kinds_for(True)), {"closed", "open", "a", "o", "i", "u", "e"})
        self.assertEqual(set(mf.kinds_for(False)), {"closed", "open", "a"})

    def test_safe_base(self):
        self.assertEqual(mf.safe_base("x/bs00300.png"), "bs00300")
        self.assertIsNone(mf.safe_base("../.."))
        self.assertIsNone(mf.safe_base("a b.png"))
        self.assertIsNone(mf.safe_base(".png"))


def save(a, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.fromarray(a, "RGBA").save(path)


class EndToEnd(unittest.TestCase):
    def make_dump(self, root):
        sp_dir = os.path.join(root, "02_画像", "立ち絵", "003_test")
        mo_dir = os.path.join(root, "02_画像", "口パク", "003_test")
        base = sprite()
        # bs00300: mouth closed in the sprite; bs00301: drawn open (frame 0 is the widest)
        s0 = with_mouth(base, mouth("closed"), 21, 33)
        s1 = with_mouth(base, mouth("wide"), 21, 33)
        save(s0, os.path.join(sp_dir, "bs00300.png"))
        save(s1, os.path.join(sp_dir, "bs00301.png"))
        save(np.concatenate([mouth("closed"), mouth("half"), mouth("wide")], axis=1), os.path.join(mo_dir, "bs00300f.png"))
        save(np.concatenate([mouth("wide"), mouth("half"), mouth("closed")], axis=1), os.path.join(mo_dir, "bs00301f.png"))
        # a strip whose frames match nothing, one that does not split, one that is not a PNG
        save(base, os.path.join(sp_dir, "bs00302.png"))
        save(np.concatenate([mouth("wide")] * 3, axis=1), os.path.join(mo_dir, "bs00302f.png"))
        save(base, os.path.join(sp_dir, "bs00303.png"))
        save(np.zeros((12, 50, 4), np.uint8), os.path.join(mo_dir, "bs00303f.png"))
        save(base, os.path.join(sp_dir, "bs00304.png"))
        with open(os.path.join(mo_dir, "bs00304f.png"), "wb") as f:
            f.write(b"not a png")
        save(base, os.path.join(sp_dir, "bs00305.png"))  # no strip at all
        return s0, s1

    def test_run(self):
        with tempfile.TemporaryDirectory() as t:
            root, out, work = (os.path.join(t, n) for n in ("dump", "out", "work"))
            s0, s1 = self.make_dump(root)
            manifest, copied = mf.run(root, out, work, jobs=1)
            by = {e["base"]: e for e in manifest["sprites"]}
            self.assertEqual(set(by), {"bs00300", "bs00301", "bs00302", "bs00303", "bs00304"})
            self.assertEqual(by["bs00300"]["status"], "ok")
            self.assertEqual((by["bs00300"]["x"], by["bs00300"]["y"]), (21, 33))
            self.assertEqual(by["bs00300"]["frame_order"], [0, 1, 2])
            self.assertEqual(by["bs00301"]["frame_order"], [2, 1, 0])
            self.assertEqual(by["bs00302"]["status"], "failed")
            self.assertEqual(by["bs00303"]["status"], "failed")
            self.assertEqual(by["bs00304"]["status"], "failed")
            self.assertEqual(copied, 14)
            self.assertTrue(any("bs00305" in w for w in manifest["warnings"]))
            names = sorted(f for f in os.listdir(out) if f.endswith(".png"))
            self.assertEqual(len(names), 14)
            for failed in ("bs00302", "bs00303", "bs00304", "bs00305"):
                self.assertFalse(any(n.startswith(failed) for n in names))

            def img(n):
                return np.asarray(Image.open(os.path.join(out, n)).convert("RGBA"))

            self.assertEqual(img("bs00300_a.png").shape, s0.shape)
            self.assertTrue((img("bs00300_closed.png") == s0).all())  # the sprite's own closed mouth
            self.assertTrue((img("bs00300_a.png")[33:45, 21:37, :3] == mouth("wide")[..., :3]).all())
            self.assertTrue((img("bs00300_i.png")[33:45, 21:37, :3] == mouth("half")[..., :3]).all())
            self.assertTrue((img("bs00300_open.png") == img("bs00300_u.png")).all())
            # drawn open: its resting face is the closed frame, so `_closed` differs from the sprite
            self.assertTrue((img("bs00301_closed.png")[33:45, 21:37, :3] == mouth("closed")[..., :3]).all())
            self.assertTrue((img("bs00301_a.png") == s1).all())
            # nothing outside the rectangle ever changes
            for n in names:
                a = img(n)
                b = s0 if n.startswith("bs00300") else s1
                d = (a != b).any(axis=2)
                d[33:45, 21:37] = False
                self.assertFalse(d.any(), n)
            with open(os.path.join(out, "mouth_frames.json"), encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)["sprites"]), 5)

    def test_no_vowels_and_only(self):
        with tempfile.TemporaryDirectory() as t:
            root, out, work = (os.path.join(t, n) for n in ("dump", "out", "work"))
            self.make_dump(root)
            manifest, copied = mf.run(root, out, work, jobs=1, vowels=False, only=["bs00300"])
            self.assertEqual(copied, 3)
            self.assertEqual(sorted(f for f in os.listdir(out) if f.endswith(".png")), ["bs00300_a.png", "bs00300_closed.png", "bs00300_open.png"])

    def test_parallel_matches_serial(self):
        with tempfile.TemporaryDirectory() as t:
            root = os.path.join(t, "dump")
            self.make_dump(root)
            m1, _ = mf.run(root, os.path.join(t, "o1"), os.path.join(t, "w1"), jobs=1)
            m2, _ = mf.run(root, os.path.join(t, "o2"), os.path.join(t, "w2"), jobs=2)
            self.assertEqual(m1["sprites"], m2["sprites"])

    def test_missing_dump(self):
        with tempfile.TemporaryDirectory() as t:
            manifest, copied = mf.run(os.path.join(t, "none"), os.path.join(t, "o"), os.path.join(t, "w"), jobs=1)
            self.assertEqual(copied, 0)
            self.assertEqual(manifest["sprites"], [])
            self.assertTrue(manifest["warnings"])


if __name__ == "__main__":
    unittest.main()
