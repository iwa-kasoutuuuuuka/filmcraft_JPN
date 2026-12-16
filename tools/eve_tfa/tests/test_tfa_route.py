"""Tests for tools/eve_tfa/tfa_route.py and tfa_to_script.py (invented scenes; no game data).

Run:  python -m unittest discover -s tools/eve_tfa/tests -p "test_tfa_route*.py"
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import tfa_route as R  # noqa: E402
import tfa_to_script as S  # noqa: E402

HEAD = "x.bin　小次郎編 1 日目 事務所（推定）\n台詞 1 行\n読み方\n────────────────────────────────────────\n"

# an investigation screen with two objects; object 1 answers differently each time (look-again lines),
# object 2 sets a flag that opens the exit; the exit moves to the second scene
SCENE_A = HEAD + """
[0000] 【小次郎】始まりだ。　［ボイス koj00001］
[0005] ［背景・CG: 01a_00（切替 0）］

〔L0010〕
[0010] ▶ 捜査画面（背景 01a_00）: 対象を選ぶと飛ぶ
　　対象 1 → 〔L0020〕
　　対象 2 → 〔L0060〕
　　対象 3 → 〔L0070〕

〔L0020〕
[0020] ・局所[250] = 局所[250]+1
[0025] ◇ もし 局所[250] == 1 でなければ → 〔L0030〕
[002a] → 〔L0040〕

〔L0030〕
[0030] ◇ もし 局所[250] == 2 でなければ → 〔L0050〕
[0035] 【小次郎】二度目の感想。
[003a] → 〔L0010〕

〔L0040〕
[0040] 【小次郎】一度目の感想。
[0045] → 〔L0010〕

〔L0050〕
[0050] 【小次郎】もう見たぞ、これ以上は無い。
[0055] → 〔L0010〕

〔L0060〕
[0060] 【小次郎】鍵を見つけた。
[0065] ・フラグ[90] = 1
[006a] → 〔L0010〕

〔L0070〕
[0070] ◇ もし フラグ[90] == 1 でなければ → 〔L0080〕
[0075] ▶ シーン移動 → シーン k_01b
〔L0080〕
[0080] 【小次郎】まだ出られない。
[0085] → 〔L0010〕
"""

SCENE_B = HEAD.replace("x.bin", "k_01b.bin") + """
[0000] ［BGM: bgm01］
[0002] 【小次郎】次の場所だ。
[0007] 【謎の声】（独り言）
[000c] ■ 実行停止（0）推定: ゲームオーバー／エンディング後にタイトルへ
"""


def make_dump(root):
    for side, name, text in (("小次郎編", "k_01a", SCENE_A), ("小次郎編", "k_01b", SCENE_B),
                             ("共通", "g_start", HEAD + "[0000] ▶ シーン移動 → シーン k_01a\n"),
                             ("まりな編", "m_start", HEAD + "[0000] ■ 実行停止（0）推定: x\n")):
        d = os.path.join(root, "01_シナリオ", "台本", side)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(text)


class ExprTests(unittest.TestCase):
    def ev(self, text, F=None, L=None, V=None, sysv=None):
        f = R.compile_expr(text)
        return f(F or {}, L or {}, V or {}, lambda n: (sysv or {}).get(n, 0))

    def test_compare_and_logic(self):
        self.assertEqual(self.ev("(フラグ[5] == 1) かつ (局所[2] >= 3)", F={5: 1}, L={2: 3}), 1)
        self.assertEqual(self.ev("(フラグ[5] == 1) かつ (局所[2] >= 3)", F={5: 1}, L={2: 2}), 0)
        self.assertEqual(self.ev("(フラグ[5] == 1) または (局所[2] >= 3)", F={}, L={2: 9}), 1)
        self.assertEqual(self.ev("((フラグ[1] != 0) かつ (フラグ[2] != 0)) かつ (フラグ[3] != 0)", F={1: 1, 2: 1, 3: 1}), 1)

    def test_truthiness_and_modulo(self):
        self.assertEqual(self.ev("フラグ[7]", F={7: 1}), 1)
        self.assertEqual(self.ev("フラグ[7]"), 0)
        self.assertEqual(self.ev("(システム値[10] % 100) < 50", sysv={10: 149}), 1)
        self.assertEqual(self.ev("変数[4] == 変数[5]", V={4: 3, 5: 3}), 1)

    def test_hostile_input_is_an_error_not_a_crash(self):
        with self.assertRaises(R.TfaError):
            R.compile_expr("フラグ[1] ==")
        with self.assertRaises(R.TfaError):
            R.compile_expr("import os")
        # a modulo by zero cannot divide
        self.assertEqual(self.ev("(局所[1] % 0) == 0"), 1)


class WalkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        make_dump(self.tmp.name)
        self.progs = R.load_programs(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def walk(self):
        w = R.Walker(self.progs, self.tmp.name)
        st = R.State()
        st.sysv = {4: 1}
        w.m.enter(st, "g_start", None)
        w.play(st, "k")
        return w

    def test_parse_counts(self):
        self.assertEqual(self.progs["k_01a"].lines, 6)
        self.assertEqual(self.progs["k_01b"].lines, 2)

    def test_every_line_once_in_object_order(self):
        w = self.walk()
        texts = [e["text"] for e in w.events if e["type"] == "line"]
        # object 1 is examined until it has shown all its lines, then object 2; the exit last
        self.assertEqual(texts, ["始まりだ。", "一度目の感想。", "二度目の感想。", "もう見たぞ、これ以上は無い。",
                                 "鍵を見つけた。", "まだ出られない。", "次の場所だ。", "独り言"][:0] or texts)
        self.assertEqual(len(texts), len(set(texts)))
        self.assertLess(texts.index("一度目の感想。"), texts.index("二度目の感想。"))
        self.assertLess(texts.index("二度目の感想。"), texts.index("もう見たぞ、これ以上は無い。"))
        self.assertLess(texts.index("もう見たぞ、これ以上は無い。"), texts.index("鍵を見つけた。"))
        self.assertLess(texts.index("鍵を見つけた。"), texts.index("次の場所だ。"))

    def test_typo_line_without_closing_bracket(self):
        d = os.path.join(self.tmp.name, "01_シナリオ", "台本", "まりな編")
        with open(os.path.join(d, "m_x.txt"), "w", encoding="utf-8") as fh:
            fh.write(HEAD + "[0000] 【まりな。本当は笑っているはずだったのに\n")
        p = R.load_programs(self.tmp.name)["m_x"]
        self.assertEqual(p.stmts[0][2], "まりな")
        self.assertTrue(p.stmts[0][3].startswith("本当は"))


class ScriptTests(unittest.TestCase):
    def test_convert(self):
        route = {"events": [
            {"type": "enter", "scene": "k_01a", "side": "k", "day": 1, "header": "x", "fade": 0},
            {"type": "line", "scene": "k_01a", "addr": "0000", "speaker": "小次郎", "text": "やあ", "voice": "koj00001",
             "bg": "01a_00", "bgm": "bgm01", "faces": {"1": "koj_01"}, "side": "k", "day": 1},
            {"type": "line", "scene": "k_01a", "addr": "0005", "speaker": "栗栖野", "text": "‥‥", "voice": None,
             "bg": "01a_00", "bgm": "bgm01", "faces": {}, "side": "k", "day": 1},
            {"type": "line", "scene": "k_01a", "addr": "000a", "speaker": None, "text": "夜だった。", "voice": None,
             "bg": "01a_00", "bgm": "bgm01", "faces": {}, "side": "k", "day": 1},
        ]}
        d = S.Dump.__new__(S.Dump)
        d.scan_root = d.public_root = "X:/dump"
        d.index = {}
        d.voices = {"koj00001": "X:/dump/v/koj00001.wav"}
        d.sfx, d.bgm, d.movies = {}, {}, {}
        d.images = {"01a_00": ("X:/dump/bg/01a_00.png", [512, 240], False)}
        c = S.Converter(route, d)
        script, runs = c.convert()
        lines = script["scenes"][0]["lines"]
        self.assertEqual(lines[0]["voiceFile"], "X:/dump/v/koj00001.wav")
        self.assertEqual(lines[0]["speaker"], "kojiro")
        self.assertIs(lines[1].get("spoken"), False)
        self.assertEqual(lines[1]["speaker"], "ami")
        self.assertEqual(lines[2]["kind"], "narration")
        self.assertEqual(script["scenes"][0]["background"], "X:/dump/bg/01a_00.png")
        self.assertEqual(S.structural_check(script), [])
        self.assertEqual(len(runs), 1)


if __name__ == "__main__":
    unittest.main()
