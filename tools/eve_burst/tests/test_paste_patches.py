import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
import io

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import paste_patches as pp  # noqa: E402

W, H = 64, 160
SKIN = (250, 222, 200)
HAIR = (60, 50, 90)
DARK = (40, 20, 20)
RECTS = {"mouth": [24, 40, 40, 50], "eyes": [[18, 24, 46, 34]], "edited": True}


def sprite():
    """A small figure: transparent canvas, hair on top, a skin face with eyes, a mouth line, a body."""
    a = np.zeros((H, W, 4), np.uint8)
    a[8:60, 14:50] = SKIN + (255,)
    a[4:22, 12:52] = HAIR + (255,)
    a[14:30, 12:18] = HAIR + (255,)
    a[14:30, 46:52] = HAIR + (255,)
    a[26:31, 22:27] = DARK + (255,)  # eyes
    a[26:31, 37:42] = DARK + (255,)
    a[44, 27:37] = DARK + (255,)  # mouth
    a[33:38, 31:33] = (220, 170, 150, 255)  # nose
    a[60:H, 6:58] = (90, 90, 140, 255)  # body
    for y in range(60, H, 4):
        a[y, 6:58] = (30, 30, 60, 255)  # texture for the check
    a[50:58, 20:23] = (200, 120, 100, 255)  # a mark on the cheek, outside the rectangles
    return a


def make_work(tmp, a, rects=RECTS, kinds=("a", "blink")):
    """The folder `prepare` would write, without the scripts."""
    src = os.path.join(tmp, "dump", "tst00ad.png")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    Image.fromarray(a).save(src)
    d = os.path.join(tmp, "work", "tst00ad")
    os.makedirs(os.path.join(d, "out"), exist_ok=True)
    box = pp.crop_box(rects, W, H, 6)
    zoom = 3
    face = pp.make_face(a, box, zoom)
    Image.fromarray(face).save(os.path.join(d, "face.png"))
    with open(os.path.join(d, "rects.json"), "w", encoding="utf-8") as f:
        json.dump(rects, f)
    meta = {"name": "tst00ad", "source": src, "sourceSha256": pp.sha256(src), "size": [W, H], "box": box,
            "zoom": zoom, "kinds": list(kinds)}
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)
    return d, face, meta


def generated(face, meta, kind, scale=1.1, off=(13, 7), change=True):
    """What a generator might return: the face rescaled, moved on a larger white canvas, the part changed."""
    f = face.copy()
    box, z = meta["box"], meta["zoom"]
    if change:
        regs = [RECTS["mouth"]] if kind in pp.VOWELS else RECTS["eyes"]
        for r in regs:
            x0, y0, x1, y1 = ((r[0] - box[0]) * z, (r[1] - box[1]) * z, (r[2] - box[0]) * z, (r[3] - box[1]) * z)
            f[y0 + 3:y1 - 3, x0 + 6:x1 - 6] = (180, 40, 60)
    big = np.array(Image.fromarray(f).resize((int(f.shape[1] * scale), int(f.shape[0] * scale)), Image.LANCZOS))
    canvas = np.full((big.shape[0] + 30, big.shape[1] + 40, 3), 255, np.uint8)
    canvas[off[1]:off[1] + big.shape[0], off[0]:off[0] + big.shape[1]] = big
    return canvas


def run_paste(tmp, *extra):
    out = os.path.join(tmp, "sprites_gen")
    err = io.StringIO()
    with redirect_stderr(err):
        rc = pp.main(["paste", "--base", tmp, "--work", os.path.join(tmp, "work"), "--out", out,
                      "--root", os.path.join(tmp, "dump"), "--sprites", os.path.join(tmp, "eve_sprites"), *extra])
    with open(os.path.join(out, "paste_report.json"), encoding="utf-8") as f:
        rep = json.load(f)
    return rc, out, rep["pictures"].get("tst00ad", {}), err.getvalue()


class PasteTest(unittest.TestCase):
    def test_outside_unchanged_and_offset_corrected(self):
        a = sprite()
        with tempfile.TemporaryDirectory() as tmp:
            d, face, meta = make_work(tmp, a)
            for k in ("a", "blink"):
                Image.fromarray(generated(face, meta, k)).save(os.path.join(d, "out", k + ".png"))
            rc, out, entry, err = run_paste(tmp)
            self.assertEqual(rc, 0, err)
            for k, rect in (("a", RECTS["mouth"]), ("blink", RECTS["eyes"][0])):
                info = entry["kinds"][k]
                self.assertEqual(info["status"], "ok")
                self.assertEqual(info["changedOutsideRects"], 0)
                self.assertAlmostEqual(info["scale"], 1 / 1.1, delta=0.012)
                res = np.array(Image.open(os.path.join(out, f"tst00ad_{k}.png")))
                self.assertEqual(res.shape, a.shape)
                x0, y0, x1, y1 = rect
                outside = np.ones((H, W), bool)
                outside[y0:y1, x0:x1] = False
                self.assertTrue(np.array_equal(res[outside], a[outside]))
                self.assertTrue(np.array_equal(res[..., 3], a[..., 3]))
                # the changed block lands where it was drawn (centre of the rectangle, red-ish)
                cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
                px = res[cy, cx, :3].astype(int)
                self.assertGreater(px[0] - px[1], 80, px)
                # the edge of the rectangle stays close to the original (alignment, not a shifted face)
                self.assertLess(np.abs(res[y0, x0:x1, :3].astype(int) - a[y0, x0:x1, :3]).max(), 60)
            self.assertTrue(os.path.isfile(os.path.join(out, "_check", "tst00ad.png")))

    def test_only_changed_pixels_are_pasted(self):
        """A generator that softens the skin must not show the rectangle as a box."""
        a = sprite()
        with tempfile.TemporaryDirectory() as tmp:
            d, face, meta = make_work(tmp, a, kinds=("a",))
            g = generated(face, meta, "a", scale=1.0, off=(0, 0), change=False)
            # the skin everywhere is a little darker (like a softened redraw); a small red mouth in the middle
            skin = np.all(np.abs(g.astype(int) - np.array(SKIN)) < 4, axis=2)
            g[skin] = (SKIN[0] - 9, SKIN[1] - 9, SKIN[2] - 9)
            bx, by, z = meta["box"][0], meta["box"][1], meta["zoom"]
            mx0, my0, mx1, my1 = RECTS["mouth"]
            cx3, cy3 = ((mx0 + mx1) // 2 - bx) * z, ((my0 + my1) // 2 - by) * z
            g[cy3 - 6:cy3 + 6, cx3 - 12:cx3 + 12] = (180, 40, 60)
            Image.fromarray(g).save(os.path.join(d, "out", "a.png"))
            rc, out, entry, err = run_paste(tmp)
            self.assertEqual(rc, 0, err)
            res = np.array(Image.open(os.path.join(out, "tst00ad_a.png")))
            x0, y0, x1, y1 = RECTS["mouth"]
            # a skin pixel in the corner of the rectangle is exactly the sprite's
            self.assertTrue(np.array_equal(res[y0 + 1, x0 + 1], a[y0 + 1, x0 + 1]))
            # the changed block is in
            cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
            self.assertGreater(int(res[cy, cx, 0]) - int(res[cy, cx, 1]), 80)
            # with the threshold off (the old behaviour) the corner takes the darker skin
            rc, out2, entry2, err2 = run_paste(tmp, "--overwrite", "--diff-threshold", "0")
            self.assertEqual(rc, 0, err2)
            res2 = np.array(Image.open(os.path.join(out2, "tst00ad_a.png")))
            self.assertFalse(np.array_equal(res2[y0 + 2, x0 + 2], a[y0 + 2, x0 + 2]))

    def test_report_keeps_other_runs_and_ok_records(self):
        a = sprite()
        with tempfile.TemporaryDirectory() as tmp:
            d, face, meta = make_work(tmp, a, kinds=("a",))
            Image.fromarray(generated(face, meta, "a")).save(os.path.join(d, "out", "a.png"))
            rc, out, entry, err = run_paste(tmp)
            self.assertEqual(entry["kinds"]["a"]["status"], "ok")
            # another run recorded a different picture meanwhile
            rp = os.path.join(out, "paste_report.json")
            with open(rp, encoding="utf-8") as f:
                rep = json.load(f)
            rep["pictures"]["other"] = {"kinds": {"a": {"status": "ok"}}}
            with open(rp, "w", encoding="utf-8") as f:
                json.dump(rep, f)
            # the same picture again without --overwrite: the output exists, but the ok record stays ok
            rc, out, entry, err = run_paste(tmp)
            self.assertEqual(entry["kinds"]["a"]["status"], "ok")
            with open(rp, encoding="utf-8") as f:
                rep = json.load(f)
            self.assertIn("other", rep["pictures"])
            self.assertEqual(pp.merge_report.__name__, "merge_report")

    def test_unrelated_picture_fails(self):
        a = sprite()
        with tempfile.TemporaryDirectory() as tmp:
            d, face, meta = make_work(tmp, a)
            rng = np.random.default_rng(1)
            noise = rng.integers(0, 255, (200, 180, 3), dtype=np.uint8)
            Image.fromarray(noise).save(os.path.join(d, "out", "a.png"))
            rc, out, entry, _ = run_paste(tmp)
            self.assertEqual(rc, 1)
            self.assertEqual(entry["kinds"]["a"]["status"], "failed")
            self.assertFalse(os.path.exists(os.path.join(out, "tst00ad_a.png")))

    def test_broken_file_and_cropped_result_fail(self):
        a = sprite()
        with tempfile.TemporaryDirectory() as tmp:
            d, face, meta = make_work(tmp, a)
            with open(os.path.join(d, "out", "a.png"), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\nbroken")
            g = generated(face, meta, "blink", scale=1.0, off=(0, 0))
            Image.fromarray(g[: g.shape[0] // 3]).save(os.path.join(d, "out", "blink.png"))  # eyes cut off
            rc, out, entry, _ = run_paste(tmp)
            self.assertEqual(rc, 1)
            self.assertEqual(entry["kinds"]["a"]["status"], "failed")
            self.assertEqual(entry["kinds"]["blink"]["status"], "failed")
            self.assertFalse(os.path.exists(os.path.join(out, "tst00ad_blink.png")))

    def test_changed_source_and_bad_rects_refused(self):
        a = sprite()
        with tempfile.TemporaryDirectory() as tmp:
            d, face, meta = make_work(tmp, a)
            Image.fromarray(generated(face, meta, "a")).save(os.path.join(d, "out", "a.png"))
            b = a.copy()
            b[0, 0] = (1, 2, 3, 255)
            Image.fromarray(b).save(meta["source"])
            rc, _, entry, _ = run_paste(tmp)
            self.assertEqual(rc, 1)
            self.assertIn("changed", entry["error"])
            d2, face2, meta2 = make_work(tmp, a)
            with open(os.path.join(d2, "rects.json"), "w", encoding="utf-8") as f:
                json.dump({"mouth": [10, 10, 9999, 12], "eyes": [[1, 1, 2, 2]]}, f)
            rc, _, entry, _ = run_paste(tmp)
            self.assertEqual(rc, 1)
            self.assertIn("rects.json", entry["error"])

    def test_refuses_protected_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "eve_sprites"))
            err = io.StringIO()
            with redirect_stderr(err):
                rc = pp.main(["paste", "--base", tmp, "--work", os.path.join(tmp, "work"),
                              "--out", os.path.join(tmp, "eve_sprites", "x"), "--sprites", os.path.join(tmp, "eve_sprites"),
                              "--root", os.path.join(tmp, "dump")])
            self.assertEqual(rc, 1)
            self.assertIn("refusing", err.getvalue())
            self.assertFalse(os.path.exists(os.path.join(tmp, "eve_sprites", "x")))

    def test_existing_output_kept(self):
        a = sprite()
        with tempfile.TemporaryDirectory() as tmp:
            d, face, meta = make_work(tmp, a)
            Image.fromarray(generated(face, meta, "a")).save(os.path.join(d, "out", "a.png"))
            out = os.path.join(tmp, "sprites_gen")
            os.makedirs(out)
            with open(os.path.join(out, "tst00ad_a.png"), "wb") as f:
                f.write(b"keep")
            rc, out, entry, _ = run_paste(tmp)
            self.assertEqual(rc, 0)
            self.assertIn("kept", entry["kinds"]["a"]["status"])
            with open(os.path.join(out, "tst00ad_a.png"), "rb") as f:
                self.assertEqual(f.read(), b"keep")


class RectTest(unittest.TestCase):
    def test_estimate_finds_the_face(self):
        r = pp.estimate_rects(sprite())
        mx0, my0, mx1, my1 = r["mouth"]
        self.assertTrue(mx0 <= 27 and mx1 >= 37 and my0 <= 44 < my1, r)
        ex0, ey0, ex1, ey1 = r["eyes"][0]
        self.assertTrue(ey0 <= 26 and ey1 >= 31 and ex0 <= 22 and ex1 >= 42, r)
        self.assertLessEqual(ey1, my0)

    def test_estimate_on_empty_and_odd_pictures(self):
        for a in (np.zeros((40, 30, 4), np.uint8), np.full((9, 9, 4), 255, np.uint8),
                  np.full((40, 30, 4), (250, 222, 200, 255), np.uint8)):
            r = pp.estimate_rects(a)
            pp.check_rects({"mouth": r["mouth"], "eyes": r["eyes"]}, a.shape[1], a.shape[0])
        with self.assertRaises(pp.PatchError):
            pp.estimate_rects(np.zeros((5, 5, 4), np.uint8))

    def test_check_rects_hostile(self):
        for bad in (None, [], {"mouth": [0, 0, 1]}, {"mouth": [5, 5, 2, 2], "eyes": [[0, 0, 1, 1]]},
                    {"mouth": [0, 0, 2, 2], "eyes": []}, {"mouth": [0, 0, 2, 2], "eyes": [[0, 0, 1.5, 1]]},
                    {"mouth": [True, 0, 2, 2], "eyes": [[0, 0, 1, 1]]}, {"mouth": [0, 0, 2, 2], "eyes": [[0, 0, 1, 1]] * 9}):
            with self.assertRaises(pp.PatchError):
                pp.check_rects(bad, 10, 10)

    def test_prompt_lists_only_needed_kinds(self):
        t = pp.prompt_text("tst00ad", ["blink"], (90, 60))
        self.assertIn("blink.png", t)
        self.assertNotIn("a.png", t)
        t = pp.prompt_text("tst00ad", list(pp.KINDS), (90, 60))
        for k in pp.KINDS:
            self.assertIn(f"({k}.png)", t)


if __name__ == "__main__":
    unittest.main()
