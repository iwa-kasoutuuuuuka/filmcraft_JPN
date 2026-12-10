"""Tests for tools/eve_lo/lo_route.py and lo_to_script.py.

Run:  python -m unittest discover -s tools/eve_lo/tests -p "test_lo_route*.py"
The scripts are tiny invented ones, written by a small assembler into a temp directory in the
disassembly format of the dump (`01_シナリオ/全命令/<SCENnnn_mmmm_name>.txt`); nothing of the game
is used. The run on the real dump is skipped when it is absent (EVE_LO_DATA overrides the place).
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import lo_route as R  # noqa: E402
import lo_to_script as S  # noqa: E402

REAL_ROOT = os.environ.get("EVE_LO_DATA", "G:/PS_EVE_LostOne解析データ")

OPS = {"TEXT": 0x00, "GOTO_SCENE": 0x02, "FLAG_SET": 0x03, "FLAG_CLR": 0x04, "FLAG_CLR_RANGE": 0x06,
       "IF_FLAG": 0x08, "CHOICE": 0x0a, "IMAGE": 0x0c, "END": 0x13, "GOTO": 0x14, "SE": 0x10}


def assemble(name: str, prog: list, member: str) -> str:
    """`prog`: label strings ("menu:") and tuples. Every instruction takes 4 bytes from 0x14."""
    addr, labels = 0x14, {}
    for it in prog:
        if isinstance(it, str):
            labels[it.rstrip(":")] = addr
        else:
            addr += 4

    def at(x):
        return x if isinstance(x, int) else labels[x]

    out = [f"; {name}  全命令（逆アセンブル）  元: {member}", ""]
    addr = 0x14
    for it in prog:
        if isinstance(it, str):
            out.append(f"L{labels[it.rstrip(':')]:04x}:")
            continue
        op = it[0]
        nargs = 0
        if op == "TEXT":
            voices = it[2] if len(it) > 2 else []
            nargs = len(voices)
            c = f'text=0000 "{it[1]}"' + "".join(f' voice=0000 "{v}"' for v in voices)
        elif op == "FLAG_SET" or op == "FLAG_CLR":
            c = f"flag={it[1]}"
        elif op == "FLAG_CLR_RANGE":
            c = f"from={it[1]} to={it[2]}"
        elif op == "IF_FLAG":
            c = f"target={at(it[1]):04x} flag={it[2]} value={it[3]} unused=0"
        elif op == "GOTO":
            c = f"target={at(it[1]):04x}"
        elif op == "GOTO_SCENE":
            c = f'scene="{it[1]}" offset={at(it[2]):04x}'
        elif op == "CHOICE":
            parts = [f"n={len(it[1])}"]
            for k, (label, flag, val, scene, target) in enumerate(it[1], 1):
                f = "none" if flag is None else str(flag)
                v = 65535 if flag is None else val
                off = target if isinstance(target, int) and scene != name.split("_", 2)[2] else at(target)
                parts.append(f'[{k}] flag={f} val={v} unused=0 label=0000 "{label}" scene="{scene}" offset={off:04x}')
            c = " | ".join(parts)
        elif op == "IMAGE":
            c = f' img="{it[1]}" idx=1({it[2]}) img="" idx=2'
        elif op == "SE":
            c = f'"{it[1]}"'
        elif op == "END":
            c = 'str="99"'
        else:
            raise ValueError(op)
        out.append(f"{addr:04x}  {OPS[op]:02x} {nargs:02x}  {op:<15} {'0000':<40} ; {c}")
        addr += 4
    out += ["", "; ---- 文字列領域（参照された範囲をすべて） ----", "0002-000b  name   \"x\""]
    return "\n".join(out) + "\n"


class Dumped(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lo_route_test_")
        os.makedirs(os.path.join(self.tmp, R.SCEN_DIR))
        self.n = 0

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, scene: str, prog: list, disc: int = 1) -> None:
        stem = f"SCEN{self.n:03d}_0000_{scene}"
        member = f"disc{disc}:SCEN{self.n:03d}/SCEN{self.n:03d}.BIN#0"
        self.n += 1
        with open(os.path.join(self.tmp, R.SCEN_DIR, stem + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(assemble(stem, prog, member))

    def dump(self) -> R.Dump:
        return R.Dump(self.tmp)

    def texts(self, res) -> list[str]:
        return [e["text"] for e in res["explorer"].events if e["type"] == "line"]

    def sna_stub(self):
        self.add("sna02j01", [("TEXT", "【SNAKE】始まり"), ("END",)], disc=2)


class TestParse(unittest.TestCase):
    def test_text_with_voices(self):
        ins = R.parse_instr('03cc  00 02  TEXT            0d7c 0d92 0d9a                           ; '
                            'text=0d7c "【ルカ】こっちこっち" voice=0d92 "RUK0010" voice=0d9a "RUK0010"')
        self.assertEqual(ins["op"], "TEXT")
        self.assertEqual(ins["text"], "【ルカ】こっちこっち")
        self.assertEqual(ins["voices"], ["RUK0010", "RUK0010"])

    def test_choice_items_and_cancel(self):
        ins = R.parse_instr('0116  0a 00  CHOICE          0002 (ffff ffff 0000 0150 0002 0196) ; n=2 | [1] flag=none '
                            'val=65535 unused=0 label=0150 "辺り" scene="kyo04j02" offset=0196 | [2] flag=3 val=1 '
                            'unused=0 label=0156 "＄" scene="kyo04j02" offset=004a')
        self.assertEqual(len(ins["items"]), 2)
        self.assertIsNone(ins["items"][0]["flag"])
        self.assertEqual((ins["items"][1]["flag"], ins["items"][1]["val"], ins["items"][1]["label"]), (3, 1, "＄"))
        self.assertEqual(ins["items"][1]["offset"], 0x4a)

    def test_clean_text(self):
        t = R.clean_text("【本部長】大違いだよ。{\\n}……あ、いや{\\s}こっちの話")
        self.assertEqual(t["speaker"], "本部長")
        self.assertEqual(t["parts"], ["大違いだよ。……あ、いや", "こっちの話"])
        self.assertTrue(t["content"])
        w = R.clean_text("{\\t 60}{\\m}")
        self.assertFalse(w["content"])
        self.assertEqual(w["wait"], 60)
        self.assertTrue(R.clean_text("\u3000{\\m}")["content"])  # a sound / voice with no text


class TestIfFlag(Dumped):
    def run_seg(self, set_first: bool) -> list[str]:
        prog = ([("FLAG_SET", 5)] if set_first else []) + [
            ("IF_FLAG", "other", 5, 1), ("TEXT", "【杏子】立っている"), ("END",),
            "other:", ("TEXT", "【杏子】立っていない"), ("END",)]
        self.add("kyo02j01", prog)
        self.sna_stub()
        d = self.dump()
        m = R.Machine(d)
        seg = m.run("kyo02j01", 0, 0, None)
        self.assertEqual(seg.kind, "end")
        return [R.clean_text(d.scripts[s].instrs[i]["text"])["text"] for _, s, i in seg.events
                if d.scripts[s].instrs[i]["op"] == "TEXT"]

    def test_jumps_when_flag_differs(self):
        self.assertEqual(self.run_seg(False), ["立っていない"])

    def test_falls_through_when_equal(self):
        self.assertEqual(self.run_seg(True), ["立っている"])


class TestChoices(Dumped):
    def test_every_new_option_before_leaving(self):
        self.add("kyo02j01", [
            ("FLAG_CLR_RANGE", 0, 100),
            "menu:",
            ("CHOICE", [("見る", None, 0, "kyo02j01", "look"), ("話す", None, 0, "kyo02j01", "talk"),
                        ("出る", 1, 1, "kyo02j01", "out")]),
            "look:", ("TEXT", "【杏子】机がある"), ("GOTO", "menu"),
            "talk:", ("IF_FLAG", "talk2", 1, 1), ("TEXT", "【杏子】もう話した"), ("GOTO", "menu"),
            "talk2:", ("TEXT", "【杏子】こんにちは"), ("FLAG_SET", 1), ("GOTO", "menu"),
            "out:", ("GOTO_SCENE", "kyo03j01", 0x14)])
        self.add("kyo03j01", [("TEXT", "【杏子】外だ"), "m:", ("CHOICE", [("＄", None, 0, "kyo03j01", "m")])])
        self.sna_stub()
        res = R.play(self.dump())
        t = self.texts(res)
        self.assertIn("机がある", t)
        self.assertIn("こんにちは", t)
        self.assertIn("もう話した", t)  # a new line too (shown once)
        self.assertEqual(t[-2:], ["外だ", "始まり"])  # left only when nothing new was left
        self.assertEqual(len(t), len(set(t)))  # nothing twice

    def test_refusal_text_repeated_at_another_address_is_not_written_twice(self):
        self.add("kyo02j01", [
            "menu:",
            ("CHOICE", [("A", None, 0, "kyo02j01", "a"), ("B", None, 0, "kyo02j01", "b"),
                        ("出る", 2, 1, "kyo02j01", "out")]),
            "a:", ("IF_FLAG", "a2", 1, 1), ("TEXT", "【杏子】まだ行けないみたいね"), ("GOTO", "menu"),
            "a2:", ("TEXT", "【杏子】Ａの話"), ("FLAG_SET", 2), ("GOTO", "menu"),
            "b:", ("TEXT", "【杏子】Ｂの話"), ("FLAG_SET", 1), ("IF_FLAG", "menu", 1, 0),
            ("TEXT", "【杏子】まだ行けないみたいね"), ("GOTO", "menu"),
            "out:", ("END",)])
        self.sna_stub()
        t = self.texts(R.play(self.dump()))
        self.assertEqual(t.count("まだ行けないみたいね"), 1)
        self.assertIn("Ａの話", t)
        self.assertIn("Ｂの話", t)

    def test_choice_that_closes_a_branch_waits(self):
        # "聞く" says three parts in turn while flag 2 is unset; "見る" sets flag 2 (as looking
        # around does in sna04j04), after which "聞く" says only the last part.
        self.add("kyo02j01", [
            ("FLAG_CLR_RANGE", 0, 100),
            "menu:",
            ("CHOICE", [("見る", None, 0, "kyo02j01", "look"), ("聞く", None, 0, "kyo02j01", "listen"),
                        ("出る", 9, 1, "kyo02j01", "out")]),
            "look:", ("TEXT", "【杏子】二人がいる"), ("FLAG_SET", 2), ("FLAG_SET", 9), ("GOTO", "menu"),
            "listen:", ("IF_FLAG", "l1", 2, 1), ("TEXT", "【工藤社長】最後の話"), ("GOTO", "menu"),
            "l1:", ("IF_FLAG", "l2", 0, 1), ("TEXT", "【工藤社長】二つ目の話"), ("FLAG_SET", 2), ("GOTO", "menu"),
            "l2:", ("TEXT", "【工藤社長】最初の話"), ("FLAG_SET", 0), ("GOTO", "menu"),
            "out:", ("END",)])
        self.sna_stub()
        t = self.texts(R.play(self.dump()))
        for s in ("最初の話", "二つ目の話", "最後の話", "二人がいる"):
            self.assertIn(s, t)


class TestLoops(Dumped):
    def test_loop_without_menu_ends_and_is_written_once(self):
        self.add("kyo02j01", [("TEXT", "【杏子】最後"), "loop:", ("TEXT", "【雄二の声】行こう"),
                              ("FLAG_SET", 3500), ("GOTO", "loop")])
        self.sna_stub()
        res = R.play(self.dump())
        t = self.texts(res)
        self.assertEqual(t.count("行こう"), 1)
        self.assertEqual(t[-1], "始まり")  # went on to the other disc

    def test_menu_that_only_returns_to_itself(self):
        self.add("kyo02j01", [("TEXT", "【杏子】部屋"), "menu:",
                              ("CHOICE", [("考える", None, 0, "kyo02j01", "menu"),
                                          ("＄", None, 0, "kyo02j01", "menu")])])
        self.sna_stub()
        res = R.play(self.dump())
        self.assertEqual(self.texts(res), ["部屋", "始まり"])

    def test_disc_hint_loop_lines_are_meta(self):
        self.add("kyo02j01", [("TEXT", "【杏子】水槽だわ"), "wait:", ("IF_FLAG", "hint", 3000, 1),
                              ("GOTO_SCENE", "kyo03j01", 0x14),
                              "hint:", ("TEXT", "これ以上は進めないわ"), ("GOTO", "wait")])
        self.add("kyo03j01", [("TEXT", "【杏子】爆発の後"), ("END",)])
        self.add("sna02j01", [("TEXT", "【SNAKE】燃えてしまえ"), ("FLAG_SET", 3000), ("TEXT", "【SNAKE】逃げる"),
                              "m:", ("CHOICE", [("＄", None, 0, "sna02j01", "m")])], disc=2)
        res = R.play(self.dump())
        lines = [e for e in res["explorer"].events if e["type"] == "line"]
        self.assertEqual([e["text"] for e in lines],
                         ["水槽だわ", "これ以上は進めないわ", "燃えてしまえ", "逃げる", "爆発の後"])
        self.assertTrue(lines[1].get("meta"))
        self.assertEqual(res["switches"][0]["waitsFor"], [3000])


class TestToScript(Dumped):
    def test_route_to_script(self):
        self.add("kyo02j01", [("IMAGE", "02", "disc1:SCEN000/SCEN000.BIN#1"), ("TEXT", "トゥルルル……"),
                              ("SE", "tel_08"), ("TEXT", "【杏子の声】もしもし"), ("TEXT", "【杏子】……"),
                              ("TEXT", "【男の声】おはよう", ["HON0001"]), ("TEXT", "【杏子】（誰？）"),
                              "m:", ("CHOICE", [("＄", None, 0, "kyo02j01", "m")])])
        self.sna_stub()
        res = R.play(self.dump())
        route = {"events": res["explorer"].events}
        script, runs = S.Converter(route, S.Assets(None), placeholders=True).convert()
        lines = [ln for sc in script["scenes"] for ln in sc["lines"]]
        by = {ln["text"]: ln for ln in lines}
        self.assertEqual(by["トゥルルル……"]["speaker"], "narrator")
        self.assertEqual(by["トゥルルル……"]["kind"], "narration")
        self.assertEqual(by["もしもし"]["speaker"], "kyoko")
        self.assertTrue(by["もしもし"]["offscreen"])
        self.assertEqual(by["もしもし"]["sfxName"], "tel_08")
        self.assertIs(by["……"]["spoken"], False)
        self.assertEqual(by["（誰？）"]["kind"], "monologue")
        self.assertEqual(by["もしもし"]["id"], "lo-kyo02j01-0020")
        first = script["scenes"][0]
        self.assertEqual(first["background"], "member:disc1:SCEN000/SCEN000.BIN#1")
        self.assertEqual(first["pov"], "kyoko")
        self.assertEqual(len({ln["id"] for ln in lines}), len(lines))
        self.assertEqual([r["scene"] for r in runs], ["kyo02j01", "sna02j01"])
        # the placeholder resolver
        a = S.Assets(None)
        a.index = {"images": {"disc1:SCEN000/SCEN000.BIN#1": {"kind": "scene", "variant": "scenes/x.png"}}}
        a.dir = "E:/out/assets"
        self.assertEqual(S.resolve_members(script, a), 1)
        self.assertEqual(script["scenes"][0]["background"], "E:/out/assets/scenes/x.png")


@unittest.skipUnless(os.path.isdir(os.path.join(REAL_ROOT, R.SCEN_DIR)), "the dump is not here")
class TestRealDump(unittest.TestCase):
    def test_counts(self):
        d = R.Dump(REAL_ROOT)
        self.assertEqual(R.verify(d), (R.EXPECT_INSTRS, R.EXPECT_TEXTS))


if __name__ == "__main__":
    unittest.main()
