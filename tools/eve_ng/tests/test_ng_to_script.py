"""Tests for tools/eve_ng/ng_to_script.py.

Run:  python -m unittest discover -s tools/eve_ng/tests
A small dump is made by hand in a temp directory (names, lines and files are all invented; the
pictures, sounds and movies are a few bytes, since the tool only checks that they exist). The test on
the real dump is skipped when it is absent (EVE_NG_DATA overrides the location); it only reads it.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import ng_to_script as N  # noqa: E402

TOOL = os.path.join(HERE, "..", "ng_to_script.py")
REAL_ROOT = os.environ.get("EVE_NG_DATA", "G:/PS2_EVE_NG解析データ")

HERO, HEROINE, FRIEND = 0, 4, 7          # rows of the invented name table
HERO_OBJ, FRIEND_OBJ, NARR_OBJ, OTHER_OBJ = 100, 200, 300, 400


def say(row, speaker=-1, voice=None, obj=None, kj="K0_000"):
    o = obj if obj is not None else {-1: NARR_OBJ, HERO: HERO_OBJ, FRIEND: FRIEND_OBJ}.get(speaker, OTHER_OBJ)
    return {"api": "say_line", "args": [o, 1, -1, -1, row, 1, -1, -1], "type": "say", "serial": 1,
            "voice": voice, "speaker_id": speaker, "text_idx": row, "kj": kj}


def call(api, *args, assets=None, **kw):
    e = {"api": api, "args": list(args) + [0] * (8 - len(args))}
    if assets:
        e["assets"] = assets
    e.update(kw)
    return e


def bg(n):
    return call("bg_change", 1, n, 9, 16, 500, assets=[["bg", f"{n:04d}.fcb"]] if n >= 0 else None)


def movie(name):
    return call("movie_play", 1, 2, 452, assets=[["movie", name + ".sfd"]], movie=name)


def bust(obj, name, pos, mode=9):
    return call("bust_show", obj, 0, 0, pos, mode, -1, 0, 0, assets=[["bust", name + ".fcb"], ["bust_mouth", name + "f.fcb"]])


def inp(kind="p", choice=18):
    return {"type": "input", "kind": kind, "choice": choice, "desc": "x"}


class Dump:
    """A hand-made dump in a temp directory."""

    def __init__(self, root):
        self.root = root
        self.runs = []

    def touch(self, *parts):
        p = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b"x")
        return p

    def text(self, folder, kj, body):
        names = [f"名前{i}" for i in range(N.NAME_ROWS)]
        names[HERO], names[HEROINE], names[FRIEND] = "甲太", "乙子", "丙吉"
        rows = names + body
        p = os.path.join(self.root, "01_シナリオ", "テキスト", folder, kj + ".txt")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8-sig") as fh:
            fh.write(f"{kj}.kj header\n# rows\n")
            for i, r in enumerate(rows):
                fh.write(f"{i}\t{r}\n")

    def scene(self, folder, sc, protagonist, runs, label="テスト 000", chapter="序章"):
        d = {"scene": sc, "label": label, "protagonist": protagonist, "chapter": chapter,
             "runs": [{"source": N.PLAY, "run": n, "visit": 1, "next": "", "exit_flag": 3 if site else 0, "events": ev}
                      for n, ev, site in runs] + [{"source": "寄り道", "run": None, "events": [say(105)]}]}
        p = os.path.join(self.root, "01_シナリオ", "全命令", folder, sc + ".json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)


BODY = ["こんにちは、試験の行です。", "二行目《ルビ》の文。", "（心の中の声。）", "地の文の行。", "四番目。", "五番目。", "六番目。"]
R = {k: N.NAME_ROWS + k for k in range(len(BODY))}  # body row numbers


def standard_assets(d):
    d.touch("02_画像", "背景", "0300.png")
    d.touch("02_画像", "背景", "0301.png")
    d.touch("02_画像", "イベントCG", "0500.png")
    d.touch("02_画像", "立ち絵", "007_丙吉", "bs00700.png")
    d.touch("02_画像", "立ち絵", "007_丙吉", "bs00701.png")
    d.touch("02_画像", "立ち絵", "003_甲太", "bs00300.png")
    d.touch("02_画像", "重ね物", "o10.png")
    d.touch("03_音声", "ボイス", "小次郎編", "K0_000", "00001.wav")
    d.touch("03_音声", "BGM", "m02.wav")
    d.touch("03_音声", "BGM", "m03.wav")
    d.touch("03_音声", "効果音", "se300.wav")
    d.touch("03_音声", "効果音", "se301.wav")
    d.touch("03_音声", "効果音", "lse087.wav")
    d.touch("03_音声", "環境音", "env266.wav")
    d.touch("04_動画", "章扉", "k0809d.mp4")
    d.touch("04_動画", "章扉", "k0810d.mp4")
    d.touch("04_動画", "章扉", "m0809d.mp4")
    d.touch("04_動画", "イベントムービー", "k000_1.mp4")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ngconv-")
        self.root = os.path.join(self.tmp, "dump")
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)
        self.d = Dump(self.root)
        standard_assets(self.d)
        self.d.text("小次郎編", "K0_000", BODY)
        self.d.text("まりな編", "M0_000", BODY)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def convert(self, k_runs, m_runs=None, m_chapter="序章", **kw):
        self.d.scene("小次郎編", "K0_000", "甲太", k_runs)
        if m_runs:
            self.d.scene("まりな編", "M0_000", "乙子", m_runs, chapter=m_chapter)
        a = N.Assets(self.root)
        c = N.Converter(a, self.out, **kw)
        s = c.convert(N.load_runs(self.root))
        return s, c

    @staticmethod
    def lines(script):
        return [ln for sc in script["scenes"] for ln in sc["lines"]]


class Lines(Base):
    def test_speakers_text_voice_and_kinds(self):
        s, c = self.convert([(1, [bg(300), say(R[0], HERO), say(R[1], FRIEND, voice="00001"), say(R[2], FRIEND),
                                  say(R[3])], False)])
        ls = self.lines(s)
        self.assertEqual([ln["text"] for ln in ls], [BODY[0], "二行目〈ルビ〉の文。", BODY[2], BODY[3]])
        self.assertEqual(ls[0]["speaker"], "c000")
        self.assertEqual(s["characters"]["c000"]["name"], "甲太")
        self.assertTrue(ls[1]["voiceFile"].endswith("ボイス/小次郎編/K0_000/00001.wav"))
        self.assertTrue(os.path.isabs(ls[1]["voiceFile"]))
        self.assertEqual(ls[2]["kind"], "monologue")
        self.assertEqual((ls[3]["kind"], ls[3]["speaker"]), ("narration", N.NARRATOR))
        self.assertEqual(s["scenes"][0]["pov"], "c000")
        self.assertEqual(c.stats["recordedBySpeaker"]["丙吉"], 1)
        self.assertEqual(c.stats["unrecordedBySpeaker"]["丙吉"], 1)
        self.assertEqual(sum(c.stats["unresolved"].values()), 0)
        self.assertEqual(s["route"], [sc["id"] for sc in s["scenes"]])

    def test_only_play_runs_in_their_order(self):
        s, c = self.convert([(3, [bg(300), say(R[4])], False)], [(2, [bg(301), say(R[5], kj="M0_000")], False)])
        self.assertEqual([ln["text"] for ln in self.lines(s)], [BODY[5], BODY[4]])
        self.assertEqual(c.stats["runs"], 2)
        self.assertEqual(s["scenes"][0]["pov"], "c004")

    def test_hostile_events(self):
        s, c = self.convert([(1, [bg(300), "junk", None, {"api": "bg_change", "args": ["a", None]},
                                  say(10 ** 9), say(R[0], 10 ** 9), {"type": "say", "text_idx": "x"},
                                  call("wait", 1, -5), call("no_such_api")], False)])
        ls = self.lines(s)
        self.assertEqual(len(ls), 1)
        self.assertEqual(ls[0]["kind"], "narration")  # speaker row out of range
        self.assertEqual(c.stats["unresolved"]["text"], 2)
        self.assertEqual(c.stats["ignoredApis"]["no_such_api"], 1)

    def test_missing_files_are_counted(self):
        s, c = self.convert([(1, [bg(399), say(R[0], FRIEND, voice="09999"), bust(FRIEND_OBJ, "bs09900", 4),
                                  call("se_play", 1, 0, 777, assets=[["se", "se777.adx"]]), say(R[1])], False)])
        self.assertEqual(c.stats["unresolved"]["background"], 1)
        self.assertEqual(c.stats["unresolved"]["voice"], 1)
        self.assertEqual(c.stats["unresolved"]["sprite"], 1)
        self.assertEqual(c.stats["unresolved"]["sfx"], 1)
        self.assertNotIn("voiceFile", self.lines(s)[0])


class Scenes(Base):
    def test_split_at_background_and_music_black_first(self):
        s, c = self.convert([(1, [say(R[0]), bg(300), say(R[1]), bg(300), say(R[2]),
                                  call("bgm_play", 1, 2, assets=[["bgm", "m02.adx"]]), say(R[3]),
                                  call("bgm_stop", 1, 800), say(R[4]), bg(-2147483648), say(R[5])], False)])
        sc = s["scenes"]
        self.assertEqual(len(sc), 5)
        self.assertEqual(sc[0]["background"], "solid_000000.png")
        self.assertTrue(sc[1]["background"].endswith("背景/0300.png"))
        self.assertEqual(len(sc[1]["lines"]), 2)
        self.assertTrue(sc[2]["bgm"].endswith("BGM/m02.wav"))
        self.assertNotIn("bgm", sc[3])
        self.assertEqual(sc[4]["background"], "solid_000000.png")
        self.assertEqual(c.solid, {0: "solid_000000.png"})

    def test_solid_png_is_a_png(self):
        b = N.solid_png(0xFF8000)
        self.assertTrue(b.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(N.struct.unpack(">II", b[16:24]), (640, 448))

    def test_fades_event_pictures_and_side_change(self):
        s, c = self.convert([(1, [bg(300), say(R[0]), call("fade_out_to_color", 1, 1200), bg(500), say(R[1])], False)],
                            [(2, [bg(301), say(R[2], kj="M0_000")], False)])
        sc = s["scenes"]
        self.assertEqual(sc[0].get("transition"), "fade")           # the start
        self.assertEqual(sc[1].get("transition"), "fade")
        self.assertTrue(sc[1].get("hideCharacters"))
        self.assertEqual(sc[2].get("transition"), "fade")           # the other side
        self.assertEqual(sc[2]["pov"], "c004")

    def test_waits_become_pause(self):
        s, c = self.convert([(1, [bg(300), say(R[0]), call("wait", 1, 1000, 1), call("wait", 1, 30, 0), say(R[1])], False)])
        self.assertAlmostEqual(self.lines(s)[0]["pauseAfter"], 0.35 + 1.0 + 0.5)
        self.assertNotIn("pauseAfter", self.lines(s)[1])


class Days(Base):
    def runs(self):
        return ([(1, [movie("k0809d"), bg(300), say(R[0])], False), (2, [movie("k0810d"), bg(301), say(R[1])], True)],
                [(3, [movie("m0809d"), bg(300), say(R[2], kj="M0_000")], False)])

    def test_chapter_movies_move_the_day_never_back(self):
        s, c = self.convert(*self.runs(), m_chapter="第1章")
        whens = [sc["when"] for sc in s["scenes"]]
        self.assertEqual(whens, ["D09-0001", "D09-0002", "D10-0001", "D10-0002", "D10-0003", "D10-0004"])
        self.assertEqual(self.lines(s)[0]["video"].rsplit("/", 1)[1], "k0809d.mp4")
        self.assertTrue(s["scenes"][0]["_meta"]["chapter"])
        self.assertEqual(s["scenes"][4]["_meta"]["sideDay"], 9)
        self.assertEqual(c.stats["whenBehindSide"], 2)
        self.assertEqual(dict(c.stats["days"]), {"D09": 1, "D10": 2})
        # both sides in a chapter of the same name share one calendar (the finale)
        s2, c2 = self.convert(*self.runs())
        self.assertEqual(s2["scenes"][4]["_meta"]["sideDay"], 10)

    def test_side_days(self):
        s, c = self.convert(*self.runs(), when="side")
        self.assertEqual([sc["when"][:3] for sc in s["scenes"]], ["D09", "D09", "D10", "D10", "D09", "D09"])

    def test_event_movie_does_not_move_the_day(self):
        s, c = self.convert([(1, [bg(300), say(R[0]), movie("k000_1"), say(R[1])], False)])
        self.assertEqual({sc["when"][:3] for sc in s["scenes"]}, {"D00"})
        self.assertEqual([ln["id"][-3:] for ln in self.lines(s)], ["001", "v01", "002"])
        self.assertEqual(self.lines(s)[1]["kind"], "direction")


class Screen(Base):
    def test_sprites_slots_and_expressions(self):
        s, c = self.convert([(1, [bg(300), bust(FRIEND_OBJ, "bs00700", 6), say(R[0], FRIEND),
                                  bust(FRIEND_OBJ, "bs00701", N.POS_KEEP), say(R[1], FRIEND),
                                  call("chr_move_wait", FRIEND_OBJ, 4, 600), say(R[2], FRIEND),
                                  call("chr_remove", FRIEND_OBJ), say(R[3], FRIEND), say(R[4], HERO)], False)])
        ls = self.lines(s)
        self.assertEqual((ls[0]["expression"], ls[0]["slot"]), ("bs00700", 3))
        self.assertEqual((ls[1]["expression"], ls[1]["slot"]), ("bs00701", 3))
        self.assertEqual(ls[2]["slot"], 2)          # back to the centre from a side
        self.assertNotIn("expression", ls[3])
        self.assertNotIn("hideCharacters", s["scenes"][0])
        ch = s["characters"]["c007"]
        self.assertEqual(sorted(ch["expressions"]), ["bs00700", "bs00701"])
        self.assertIn(ch["defaultExpression"], ch["expressions"])
        self.assertEqual(c.stats["offscreenLines"], 1)  # the hero has no picture: not counted

    def test_hidden_mode_and_scene_without_sprites(self):
        s, c = self.convert([(1, [bg(300), bust(FRIEND_OBJ, "bs00700", 4, mode=255), say(R[0], FRIEND)], False)])
        self.assertNotIn("expression", self.lines(s)[0])
        self.assertTrue(s["scenes"][0]["hideCharacters"])

    def test_two_busts_and_offscreen_alias(self):
        ev = [call("bg_and_two_busts_crossfade", 1, 500, 300, FRIEND_OBJ, 0, 0, 2, 1,
                   assets=[["bg", "0300.fcb"], ["bust", "bs00700.fcb"], ["bust", "bs00300.fcb"]],
                   stack=[HERO_OBJ, 0, 0, 6]),
              say(R[0], FRIEND), say(R[1], HERO), call("chr_remove", HERO_OBJ), say(R[2], HERO)]
        s, c = self.convert([(1, ev, False)], offscreen="alias")
        ls = self.lines(s)
        self.assertEqual((ls[0]["slot"], ls[1]["slot"]), (1, 3))
        self.assertEqual(ls[2]["speaker"], "c000_off")
        self.assertEqual(s["characters"]["c000_off"], {"name": "甲太", "aliasOf": "c000"})

    def test_subcg_and_its_end(self):
        s, c = self.convert([(1, [bg(300), call("overlay_show", 1, 10, 300, assets=[["overlay", "o10.fcb"]]), say(R[0]),
                                  say(R[1]), call("overlay_hide", 1, 0, 1), say(R[2])], False)])
        ls = self.lines(s)
        self.assertTrue(ls[0]["subCg"].endswith("重ね物/o10.png"))
        self.assertNotIn("subCg", ls[1])
        self.assertEqual(ls[2]["subCg"], "")

    def test_sounds(self):
        se = call("se_play", 1, 0, 300, assets=[["se", "se300.adx"]])
        se2 = call("se_play", 1, 0, 301, assets=[["se", "se301.adx"]])
        env = call("env_play", 1, 3, assets=[["env", "env266.adx"]])
        s, c = self.convert([(1, [bg(300), se, say(R[0]), se, se2, say(R[1]), env, se, say(R[2]), se2], False)])
        ls = self.lines(s)
        self.assertTrue(ls[0]["sfx"].endswith("se300.wav"))
        self.assertEqual(ls[1]["kind"], "direction")          # the first of two sounds before one line
        self.assertTrue(ls[2]["sfx"].endswith("se301.wav"))
        self.assertEqual(ls[3]["kind"], "direction")          # the ambience, pushed out by the effect
        self.assertTrue(ls[3]["sfx"].endswith("env266.wav"))
        self.assertTrue(ls[4]["sfx"].endswith("se300.wav"))
        self.assertTrue(ls[5]["sfx"].endswith("se301.wav"))  # a sound at the end of the run
        s2, c2 = self.convert([(1, [bg(300), env, say(R[0])], False)], env="drop")
        self.assertNotIn("sfx", self.lines(s2)[0])
        self.assertEqual(c2.stats["dropped"]["ambience"], 1)


class Dropped(Base):
    def test_interactive_parts_are_counted(self):
        s, c = self.convert([(1, [bg(300), inp("p", 18), say(R[0]), inp("p", 1), inp("m", 1), call("move_scene_select", 1),
                                  inp("c", 2), call("choice_menu", 1), call("buzzer", 1), inp("p", 32)], False)])
        self.assertEqual(dict(c.stats["dropped"]), {"investigate": 1, "moveMenu": 2, "menu": 2, "choice": 1,
                                                    "buzzer": 1, "siteChange": 1})

    def test_repeated_stretches_are_left_out(self):
        ev = [bg(300), say(R[0]), inp(), say(R[1]), say(R[2]), inp(), bg(301), say(R[1]), say(R[2]), inp(), say(R[3])]
        s, c = self.convert([(1, ev, False), (2, [say(R[1]), say(R[2])], False)])
        self.assertEqual([ln["text"] for ln in self.lines(s)], [BODY[0], "二行目〈ルビ〉の文。", BODY[2], BODY[3]])
        self.assertEqual(c.stats["repeats"], {"segments": 2, "lines": 4})
        # the picture of a left-out stretch still counts
        self.assertTrue(s["scenes"][-1]["background"].endswith("0301.png"))
        s2, c2 = self.convert([(1, ev, False)], keep_repeats=True)
        self.assertEqual(len(self.lines(s2)), 6)


class Episodes(unittest.TestCase):
    @staticmethod
    def sc(i, n, side="a", chapter=False):
        return {"id": f"s{i}", "lines": [{"id": f"s{i}-{k}"} for k in range(n)], "_meta": {"side": side, "chapter": chapter}}

    def test_cut_at_chapters_and_sides(self):
        script = {"scenes": [self.sc(1, 5, chapter=True), self.sc(2, 5), self.sc(3, 5, "b"), self.sc(4, 5, "b", True)]}
        self.assertEqual([[s["id"] for s in g] for g in N.split_episodes(script)], [["s1", "s2"], ["s3"], ["s4"]])

    def test_join_small_sides_and_cut_long(self):
        scs = [self.sc(1, 3, chapter=True), self.sc(2, 3, "b"), self.sc(3, 3, "a"), self.sc(4, 9, "b", True)]
        self.assertEqual([[s["id"] for s in g] for g in N.split_episodes({"scenes": scs}, 10)], [["s1", "s2", "s3"], ["s4"]])

    def test_balanced_cut_avoids_tiny_parts(self):
        scs = [self.sc(i, n) for i, n in enumerate([300, 300, 10, 290, 40, 200])]
        parts = N.balanced_cut(scs, 600)
        sizes = [sum(len(s["lines"]) for s in p) for p in parts]
        self.assertEqual(sum(sizes), 1140)
        self.assertTrue(all(x <= 600 for x in sizes))
        self.assertGreater(min(sizes), 200)
        big = N.balanced_cut([self.sc(1, 900), self.sc(2, 10)], 600)
        self.assertEqual([len(p) for p in big], [1, 1])

    def test_titles(self):
        sc = {"_meta": {"protagonist": "甲", "chapterName": "第1章", "month": 8, "sideDay": 10}}
        self.assertEqual(N.episode_title(3, [sc], 2), "第3話 甲編 第1章 8月10日（2）")


class CommandLine(Base):
    def test_files_stats_and_verify(self):
        self.d.scene("小次郎編", "K0_000", "甲太", [(1, [movie("k0809d"), bg(300), say(R[0], FRIEND, voice="00001")], False),
                                               (2, [bg(-1), say(R[1])], True)])
        self.d.scene("まりな編", "M0_000", "乙子", [(3, [movie("m0809d"), bg(301), say(R[2], kj="M0_000")], False)])
        r = subprocess.run([sys.executable, "-B", TOOL, "--root", self.root, "--out-dir", self.out, "--episodes"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        names = sorted(os.listdir(self.out))
        self.assertIn("eve_ng.fcscript.json", names)
        self.assertIn("eve_ng.ep002.fcscript.json", names)
        self.assertIn("solid_ffffff.png", names)
        with open(os.path.join(self.out, "eve_ng.stats.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        self.assertEqual((st["sceneRuns"], st["lines"], st["recorded"], st["unresolved"]), (3, 3, 1, 0))
        self.assertEqual(st["verify"]["missing"], 0)
        self.assertEqual(st["linesByFolder"], {"小次郎編": 2, "まりな編": 1})
        with open(os.path.join(self.out, "eve_ng.ep001.fcscript.json"), encoding="utf-8") as fh:
            ep = json.load(fh)
        self.assertNotIn("_meta", ep["scenes"][0])
        self.assertEqual(set(ep["characters"]), {"c000", "c007", N.NARRATOR})
        self.assertEqual(ep["route"], [s["id"] for s in ep["scenes"]])

    def test_missing_file_is_reported_by_verify(self):
        self.d.scene("小次郎編", "K0_000", "甲太", [(1, [bg(300), say(R[0])], False)])
        script = os.path.join(self.out, "x.fcscript.json")
        with open(script, "w", encoding="utf-8") as fh:
            json.dump({"scenes": [{"background": "nope.png", "lines": [{"voiceFile": "/no/such.wav"}]}]}, fh)
        v = N.verify_files([script])
        self.assertEqual(v["missing"], 2)

    def test_bad_root(self):
        r = subprocess.run([sys.executable, "-B", TOOL, "--root", os.path.join(self.tmp, "nothing"), "--out-dir", self.out],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 2)


class Ranges(Base):
    """Cutting the conversion by scene-run numbers, and the trace that episode_plan.py reads."""

    def test_parse_ranges(self):
        self.assertEqual(N.parse_ranges("1-8, 9-16,20"), [(1, 8), (9, 16), (20, 20)])
        for bad in ("", " , ", "3-1", "a", "1-", "-4", "1;2", "9999999", "1-2-3"):
            with self.assertRaises(ValueError, msg=bad):
                N.parse_ranges(bad)
        with self.assertRaises(ValueError):
            N.parse_ranges(",".join(["1"] * (N.MAX_RANGES + 1)))

    def test_scenes_in_runs_and_episode(self):
        s, _c = self.convert([(1, [bg(300), say(R[0], FRIEND, voice="00001")], False), (2, [bg(301), say(R[1])], False),
                              (3, [bg(300), say(R[2])], False)])
        self.assertEqual(N.scene_run(s["scenes"][0]), 1)
        self.assertEqual(N.scene_run({"id": "r012-03"}), 12)
        self.assertIsNone(N.scene_run({"id": "x"}))
        got = N.scenes_in_runs(s["scenes"], 2, 3)
        self.assertEqual({N.scene_run(sc) for sc in got}, {2, 3})
        self.assertEqual(N.scenes_in_runs(s["scenes"], 7, 9), [])
        ep = N.episode_for_runs(s, got, 2, "t")
        self.assertEqual((ep["title"], ep["route"]), ("t", [sc["id"] for sc in got]))
        self.assertNotIn("_meta", ep["scenes"][0])
        self.assertNotIn("c007", ep["characters"])  # the friend speaks only in run 1
        empty = N.episode_for_runs(s, [], 5)
        self.assertEqual((empty["scenes"], empty["route"]), ([], []))

    def test_trace_of_dropped_repeats_and_commands(self):
        ev = [bg(300), say(R[0], HERO), inp("p", 18), say(R[1]), inp("p", 18), say(R[1]), inp("p", 32), say(R[2])]
        s, c = self.convert([(1, ev, False)], trace=True)
        tr = c.trace
        self.assertEqual([(d["run"], d["scene"], len(d["keys"])) for d in tr["dropped"]], [(1, "K0_000", 1)])
        self.assertEqual([x["command"] for x in tr["segments"]], [False, True, False])  # the repeat is not a segment
        shown = c.shown[("K0_000", R[1], None)]
        self.assertEqual(tr["segments"][1]["lines"], [shown])
        self.assertEqual(c.shown[tuple(tr["dropped"][0]["keys"][0])], shown)
        self.assertEqual(sum(len(sc["lines"]) for sc in s["scenes"]), 3)
        # without trace nothing is recorded
        _s2, c2 = self.convert([(1, ev, False)])
        self.assertIsNone(c2.trace)
        self.assertEqual(c2.shown, {})
        self.assertFalse(N.is_command_segment([inp("p", 1)]) or N.is_command_segment([inp("m", 18)]) or N.is_command_segment([]))

    def test_cli_ranges(self):
        self.d.scene("小次郎編", "K0_000", "甲太", [(1, [bg(300), say(R[0])], False), (2, [bg(301), say(R[1])], False)])
        r = subprocess.run([sys.executable, "-B", TOOL, "--root", self.root, "--out-dir", self.out, "--ranges", "1-1,2-2"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.out, "eve_ng.ep02.fcscript.json"), encoding="utf-8") as fh:
            ep = json.load(fh)
        self.assertEqual([sc["id"] for sc in ep["scenes"]], ["r002-01"])
        for args in (["--ranges", "1-1", "--episodes"], ["--ranges", "5-2"]):
            r = subprocess.run([sys.executable, "-B", TOOL, "--root", self.root, "--out-dir", self.out, *args],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 2, args)


def env_play(name="env266"):
    return call("env_play", 1888904, 3, 1200, -1, -1, 1, -1, -1, assets=[["env", name + ".adx"]])


def lse_play(name="lse087", vol=256):
    return call("lse_play", 1888904, 87, 0, vol, vol, 1, -1, -1, assets=[["lse", name + ".adx"]])


class Loops(Base):
    """`--env ambience`: the game's loops as the script's ambience, with the ids of the sfx mode."""

    def test_scene_line_and_stop(self):
        s, c = self.convert([(1, [bg(300), env_play(), say(R[0]), say(R[1]), call("env_stop", 1888904, 1200),
                                  say(R[2]), env_play(), say(R[3]), bg(301), say(R[4])], False)], env="ambience")
        sc = s["scenes"]
        self.assertTrue(sc[0]["ambience"].endswith("環境音/env266.wav"))
        ls = self.lines(s)
        self.assertNotIn("sfx", ls[0])                 # not a one-shot any more
        self.assertNotIn("ambience", ls[0])            # the scene's ambience already plays
        self.assertEqual(ls[2]["ambience"], "")        # stopped
        self.assertTrue(ls[3]["ambience"].endswith("env266.wav"))
        self.assertTrue(sc[1]["ambience"].endswith("env266.wav"))  # goes on into the next scene of the run
        self.assertNotIn("ambience", ls[4])
        st = c.stats["ambience"]
        self.assertEqual((st["envPlays"], st["envStops"], st["scenes"], st["lineStarts"], st["lineStops"]), (2, 1, 2, 1, 1))

    def test_loop_effect_over_ambience_and_back(self):
        s, c = self.convert([(1, [bg(300), env_play(), say(R[0]), lse_play(vol=128), say(R[1]),
                                  call("lse_stop", 1888904, 0), say(R[2])], False)], env="ambience")
        ls = self.lines(s)
        self.assertEqual(ls[1]["ambience"]["gainDb"], round(N.LOOP_GAIN_DB - 6.0, 1))
        self.assertTrue(ls[1]["ambience"]["file"].endswith("効果音/lse087.wav"))
        self.assertTrue(ls[2]["ambience"].endswith("env266.wav"))   # the ambience comes back
        self.assertEqual(c.stats["ambience"]["lseOverEnv"], 1)
        self.assertEqual(N.loop_gain(256, 256), N.LOOP_GAIN_DB)
        self.assertEqual(N.loop_gain(0, 99999), N.LOOP_GAIN_DB)       # hostile volumes: full

    def test_ids_are_those_of_the_sfx_mode(self):
        se = call("se_play", 1, 0, 300, assets=[["se", "se300.adx"]])
        ev = [bg(300), env_play(), se, say(R[0]), lse_play(), se, say(R[1]), env_play(), say(R[2]), lse_play(),
              call("fade_out", 1, 500), bg(301), say(R[3]), env_play()]
        s1, _ = self.convert([(1, ev, False)], env="sfx")
        s2, c2 = self.convert([(1, ev, False)], env="ambience")
        self.assertEqual([sc["id"] for sc in s1["scenes"]], [sc["id"] for sc in s2["scenes"]])
        self.assertEqual([ln["id"] for ln in self.lines(s1)], [ln["id"] for ln in self.lines(s2)])
        loops = [ln for ln in self.lines(s2) if ln.get("kind") == "direction"]
        self.assertTrue(loops and all("sfx" not in ln for ln in loops))
        self.assertGreaterEqual(c2.stats["ambience"]["loopDirections"], 1)
        self.assertTrue(all(ln.get("sfx", "").endswith("se300.wav") for ln in self.lines(s2) if "sfx" in ln))

    def test_new_run_starts_silent_and_repeats_keep_the_state(self):
        ev1 = [bg(300), say(R[0]), inp(), env_play(), say(R[1]), inp(), env_play(), say(R[1]), inp(), say(R[2])]
        s, c = self.convert([(1, ev1, False), (2, [bg(301), say(R[3])], False)], env="ambience")
        ls = self.lines(s)
        self.assertTrue(ls[1]["ambience"].endswith("env266.wav"))
        self.assertNotIn("ambience", ls[2])  # the repeated stretch is left out; nothing changed
        self.assertNotIn("ambience", s["scenes"][-1])
        # the sfx mode and drop mode are unchanged
        s2, c2 = self.convert([(1, ev1, False)], env="drop")
        self.assertFalse(any("ambience" in ln or "sfx" in ln for ln in self.lines(s2)))


class Offscreen(Base):
    def two_shot(self):
        return [call("bg_and_two_busts_crossfade", 1, 500, 300, FRIEND_OBJ, 0, 0, 2, 1,
                     assets=[["bg", "0300.fcb"], ["bust", "bs00700.fcb"], ["bust", "bs00300.fcb"]],
                     stack=[HERO_OBJ, 0, 0, 6]),
                say(R[0], FRIEND), say(R[1], HERO), call("chr_remove", HERO_OBJ), say(R[2], HERO), say(R[3], HEROINE)]

    def test_line_mode(self):
        s, c = self.convert([(1, self.two_shot(), False), (2, [bg(500), say(R[4], HERO)], False)], offscreen="line")
        ls = self.lines(s)
        self.assertNotIn("offscreen", ls[1])                 # drawn: placed as usual
        self.assertTrue(ls[2]["offscreen"])
        self.assertNotIn("slot", ls[2])
        self.assertEqual(ls[2]["speaker"], "c000")           # the speaker is kept
        self.assertTrue(ls[3]["offscreen"])                  # a speaker with no picture at all
        self.assertTrue(s["scenes"][-1]["hideCharacters"])
        self.assertNotIn("offscreen", ls[4])                 # nothing is shown in that scene anyway
        self.assertEqual((c.stats["offscreenLines"], c.stats["offscreenNoPicture"]), (1, 1))
        self.assertNotIn("c000_off", s["characters"])

    def test_keep_mode_writes_nothing(self):
        s, c = self.convert([(1, self.two_shot(), False)], offscreen="keep")
        self.assertFalse(any("offscreen" in ln for ln in self.lines(s)))
        self.assertEqual(c.stats["offscreenLines"], 1)


def write_mouth_tsv(root, rows):
    p = os.path.join(root, N.MOUTH_TSV)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8-sig") as fh:
        fh.write("ボイス名\tコマ数\t秒\t値\n")
        for r in rows:
            fh.write(r + "\n")


class Mouth(Base):
    def setUp(self):
        super().setUp()
        self.d.touch("03_音声", "ボイス", "小次郎編", "K0_000", "00002.wav")
        self.d.touch("03_音声", "ボイス", "小次郎編", "K0_000", "00003.wav")
        write_mouth_tsv(self.root, ["00001\t4\t0.133\t0 60 200 0", "00002\t3\t0.1\t0 0 0", "00003\t2\t0.067\t0 300",
                                    "garbage", "00009\t2\t0.067\t1 x"])

    def ev(self):
        return [bg(300), say(R[0], FRIEND, voice="00001"), say(R[1], FRIEND, voice="00002"),
                say(R[2], FRIEND, voice="00003"), say(R[3], FRIEND)]

    def test_table_is_read_carefully(self):
        t = N.read_mouth_table(os.path.join(self.root, N.MOUTH_TSV))
        self.assertEqual(t, {"00001": [0, 60, 200, 0], "00002": [0, 0, 0]})  # out of range and junk left out
        self.assertEqual(N.read_mouth_table(os.path.join(self.tmp, "none.tsv")), {})
        self.assertEqual(N.mouth_file_name("00001", [0, 1]), "00001.mouth.json")
        self.assertEqual(N.mouth_file_name("00002", [0, 0]), "silent_2.mouth.json")
        self.assertTrue(N.mouth_file_name("../x", [5]).startswith("v"))

    def test_sidecar_and_inline(self):
        s, c = self.convert([(1, self.ev(), False)], mouth="sidecar")
        ls = self.lines(s)
        self.assertTrue(ls[0]["mouth"].endswith("mouth/00001.mouth.json"))
        self.assertTrue(ls[1]["mouth"].endswith("mouth/silent_3.mouth.json"))
        self.assertNotIn("mouth", ls[2])   # no usable data
        self.assertNotIn("mouth", ls[3])   # no recording
        self.assertEqual(set(c.mouth_files), {"00001.mouth.json", "silent_3.mouth.json"})
        self.assertEqual(c.stats["mouth"], {"lines": 2, "files": 2, "silentShared": 1, "noData": 1})
        self.assertEqual(N.write_mouth_files(self.out, c.mouth_files), 2)
        self.assertEqual(N.write_mouth_files(self.out, c.mouth_files), 0)  # unchanged files are not rewritten
        with open(os.path.join(self.out, "mouth", "00001.mouth.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"fps": 30, "levels": [0, 60, 200, 0]})
        s2, _ = self.convert([(1, self.ev(), False)], mouth="inline")
        self.assertEqual(self.lines(s2)[0]["mouth"], {"fps": 30, "levels": [0, 60, 200, 0]})
        s3, _ = self.convert([(1, self.ev(), False)])
        self.assertFalse(any("mouth" in ln for ln in self.lines(s3)))

    def test_cli_defaults(self):
        self.d.scene("小次郎編", "K0_000", "甲太", [(1, [bg(300), env_play(), bust(FRIEND_OBJ, "bs00700", 4),
                                                   say(R[0], FRIEND, voice="00001"), say(R[1], HERO)], False)])
        r = subprocess.run([sys.executable, "-B", TOOL, "--root", self.root, "--out-dir", self.out, "--mouth", "sidecar"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.out, "eve_ng.fcscript.json"), encoding="utf-8") as fh:
            s = json.load(fh)
        ls = self.lines(s)
        self.assertTrue(s["scenes"][0]["ambience"].endswith("env266.wav"))
        self.assertTrue(ls[1]["offscreen"])
        self.assertTrue(os.path.isfile(ls[0]["mouth"]))
        with open(os.path.join(self.out, "eve_ng.stats.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        self.assertEqual(st["verify"]["missing"], 0)
        self.assertEqual(st["screen"]["offscreenWritten"], 1)
        self.assertEqual((st["ambience"]["scenes"], st["mouth"]["filesWritten"]), (1, 1))


@unittest.skipUnless(os.path.isdir(os.path.join(REAL_ROOT, "01_シナリオ", "全命令")), "the dump is not here")
class RealDump(unittest.TestCase):
    def test_whole_play_through(self):
        a = N.Assets(REAL_ROOT)
        runs = N.load_runs(REAL_ROOT)
        self.assertEqual([r["run"] for r in runs], list(range(1, len(runs) + 1)))
        with tempfile.TemporaryDirectory() as out:
            c = N.Converter(a, out)
            s = c.convert(runs)
        self.assertEqual(sum(c.stats["unresolved"].values()), 0, c.stats["unresolvedList"][:5])
        whens = [sc["when"] for sc in s["scenes"]]
        self.assertEqual(whens, sorted(whens))
        ids = [ln["id"] for sc in s["scenes"] for ln in sc["lines"]]
        self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
