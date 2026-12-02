"""Tests for tools/eve_ng/series_check.py.

Run:  python -m unittest discover -s tools/eve_ng/tests
Everything is invented: small scripts and short WAV files written into a temp directory. No line of the game,
and no name from it, is in this file.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.dont_write_bytecode = True
import series_check as S  # noqa: E402

TABLE = (
    "id\tname\tfull\treading\tsprite\tvoice\tn1\tn2\n"
    "1\tゼノ\tラモン・ゼノビア\tぜの\tbs001\tあり\t1\t1\n"
    "2\tミラ\t青波ミラ\tあおなみ みら\tbs002\tあり\t1\t1\n"
    "9\t男\t\tおとこ（一般名詞の読み）\t\tあり\t1\t1\n")


def write_wav(path, seconds=0.5):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))


def line(i, text, speaker="c001", voice=None, **kw):
    d = {"id": i, "speaker": speaker, "text": text}
    if voice:
        d["voiceFile"] = voice
    d.update(kw)
    return d


def narr(i, text, **kw):
    d = {"id": i, "kind": "narration", "speaker": "narrator", "text": text}
    d.update(kw)
    return d


def chars(**extra):
    d = {"c001": {"name": "ゼノ", "expressions": {"e1": {"image": "a.png"}}},
         "c002": {"name": "ミラ", "expressions": {"e2": {"image": "b.png"}}},
         "c009": {"name": "男"},
         "narrator": {"name": "語り"}}
    d.update(extra)
    return d


def script(scenes, ch=None):
    return {"version": 1, "title": "t", "characters": ch or chars(),
            "scenes": [{"id": sid, "pov": "c001", "lines": ls} for sid, ls in scenes],
            "route": [sid for sid, _ in scenes]}


def put(folder, n, data):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "eve_ng.ep%02d.fcscript.json" % n), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ad = os.path.join(self.tmp, "adapted")
        self.dr = os.path.join(self.tmp, "draft")
        self.table = os.path.join(self.tmp, "table.tsv")
        with open(self.table, "w", encoding="utf-8-sig") as f:
            f.write(TABLE)
        for k in range(1, 40):
            write_wav(os.path.join(self.dr, "v", "%05d.wav" % k))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def v(self, k):
        return "../draft/v/%05d.wav" % k

    def vd(self, k):
        return "v/%05d.wav" % k

    def run_all(self, expected=2, names=()):
        C, res = S.run_checks(self.ad, self.dr, self.table, list(names), None, expected)
        return C, {r["name"]: r for r in res}


class Helpers(unittest.TestCase):
    def test_lev_and_eps_text(self):
        self.assertEqual(S.lev("abc", "abd", 2), 1)
        self.assertEqual(S.lev("abc", "xyz", 1), 2)       # limit + 1 when over the limit
        self.assertEqual(S.lev("", "ab", 2), 2)
        self.assertEqual(S.eps_text([1, 2, 3, 7, 9, 10]), "1-3,7,9-10")
        self.assertEqual(S.eps_text([]), "")

    def test_diff_kind(self):
        self.assertEqual(S.diff_kind("ベクタ", "ベクター"), "norm")
        self.assertEqual(S.diff_kind("ヴォルク", "ボルク"), "norm")
        self.assertEqual(S.diff_kind("ッア", "ツア"), "norm")
        self.assertEqual(S.diff_kind("常磐島", "常盤島"), "kanji-known")
        self.assertEqual(S.diff_kind("青波川", "青浪川"), "kanji")
        self.assertIsNone(S.diff_kind("青波", "青浪"))     # a two-character word differing in one kanji is another word
        self.assertEqual(S.diff_kind("ミラノヴァ", "ミラノバ"), "norm")
        self.assertEqual(S.diff_kind("ザンクト", "ザンクス"), "edit1")
        self.assertIsNone(S.diff_kind("ザンクト", "ミラノヴァ"))

    def test_extract_candidates(self):
        c = S.extract_candidates("ザンクトの『青波ミラ』は北山川の近くで、田中様と会った。ＡＢＣ。")
        self.assertEqual(c["ザンクト"], "kata")
        self.assertEqual(c["青波ミラ"], "quote")
        self.assertEqual(c["北山川"], "place")
        self.assertEqual(c["田中"], "person")
        self.assertEqual(c["ＡＢＣ"], "latin")

    def test_speech_and_plain(self):
        self.assertEqual(S.plain("｜漢字《かんじ》と東京《とうきょう》"), "漢字と東京")
        self.assertEqual(S.speech_text({"text": "｜漢字《かんじ》"}), "かんじ")
        self.assertEqual(S.speech_text({"text": "x", "reading": "えっくす"}), "えっくす")

    def test_hostile_files(self):
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "eve_ng.ep01.fcscript.json"), "w") as f:
                f.write("{not json")
            with open(os.path.join(tmp, "eve_ng.ep02.fcscript.json"), "w") as f:
                json.dump({"scenes": "x", "characters": 5, "route": 7}, f)
            with open(os.path.join(tmp, "eve_ng.ep03.fcscript.json"), "w") as f:
                json.dump({"scenes": [{"id": "s", "lines": [1, None, {"id": 5, "text": 3}, {"text": "ok"}]}], "route": []}, f)
            errs = []
            eps = S.load_series(tmp, errs)
            self.assertEqual(len(errs), 1)
            self.assertEqual(sorted(eps), [2, 3])
            self.assertEqual(len(eps[3].recs), 2)
            self.assertEqual(S.load_series(os.path.join(tmp, "nope"), []), {})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Basics(Env):
    def test_clean_series_has_no_problems(self):
        sc = [("s1", [line("a1", "こんにちは。", voice=self.vd(1)), line("a2", "返事。", "c002"),
                      narr("a3", "夜だった。")])]
        for n in (1, 2):
            sfx = "e%d" % n
            put(self.dr, n, script([("s1", [line(sfx + "a1", "こんにちは。", voice=self.vd(n)), line(sfx + "a2", "返事。", "c002"),
                                            narr(sfx + "a3", "夜だった。")])]))
            put(self.ad, n, script([("s1", [line(sfx + "a1", "こんにちは。", voice="../draft/v/%05d.wav" % n),
                                            line(sfx + "a2", "返事。", "c002"), narr(sfx + "a3", "夜だった。")])]))
        C, r = self.run_all()
        self.assertEqual(r["basics"]["count"], 0, r["basics"]["rows"])
        self.assertEqual(r["basics"]["counts"]["rec_kept_identical"], 2)

    def test_problems(self):
        d = script([("s1", [line("a1", "第一。", voice=self.vd(1)), line("a2", "第二。", "c002", voice=self.vd(2)),
                            line("a3", "第三。"), line("a4", "第四。"), line("a5", "第五。")])])
        put(self.dr, 1, d)
        a = script([("s1", [line("a1", "変えた。", voice="../draft/v/00001.wav"),            # recorded line changed
                            line("a2", "第二。", "c002", voice="../draft/v/99999.wav"),      # another file, missing
                            line("a3", "書き換え。"),                                          # rewritten, not generated
                            line("a4", "第四。", generated=True),                              # generated for nothing
                            line("a5", "第五。"), line("a5", "同じ id。"),                     # duplicate id
                            line("n1", "新しい行。")])])                                        # new, not generated
        put(self.ad, 1, a)
        C, r = self.run_all(expected=2)
        kinds = {x[0] for x in r["basics"]["rows"]}
        for k in ("rec_changed", "voice_file_missing", "generated_missing", "dup_id_in_episode", "episode_missing",
                  "draft_missing"):
            self.assertIn(k, kinds)
        self.assertEqual(r["basics"]["counts"]["generated_needless"], 1)
        missing = [x[3] for x in r["basics"]["rows"] if x[0] == "generated_missing"]
        self.assertEqual(sorted(missing), ["a3", "a5", "n1"])      # the second a5 is a rewrite of the first

    def test_voice_only_and_moved(self):
        d = script([("s1", [line("a1", "第一。", voice=self.vd(1)), line("a2", "第二。", "c002", voice=self.vd(2))])])
        put(self.dr, 1, d)
        a = script([("s1", [{"id": "a1", "kind": "direction", "sfx": "../draft/v/00001.wav"}])])
        put(self.ad, 1, a)
        put(self.ad, 2, script([("s2", [line("a2", "第二。", "c002", voice="../draft/v/00002.wav")])]))
        C, r = self.run_all()
        self.assertEqual(r["basics"]["counts"]["rec_voice_only"], 1)
        kinds = [x[0] for x in r["basics"]["rows"]]
        self.assertIn("rec_moved_to_other_episode", kinds)
        self.assertEqual(C.adapted[1].recs[0].kind, "voiceonly")


class Reuse(Env):
    def mk(self, keep_original, keep_replay):
        orig = line("o1", "元。", voice=self.vd(1))
        replay = line("r1", "元。", voice=self.vd(1))
        put(self.dr, 1, script([("s1", [orig, line("x", "間。")])]))
        put(self.dr, 2, script([("s2", [replay])]))
        put(self.ad, 1, script([("s1", [dict(orig, voiceFile="../draft/v/00001.wav")] if keep_original else [line("x", "間。")])]))
        put(self.ad, 2, script([("s2", [dict(replay, voiceFile="../draft/v/00001.wav")] if keep_replay else [narr("n", "後。", generated=True)])]))

    def test_statuses(self):
        for keep_o, keep_r, want in ((True, True, "all_kept"), (False, True, "original_gone_replay_kept"),
                                     (True, False, "original_kept_replays_gone"), (False, False, "all_gone")):
            self.mk(keep_o, keep_r)
            _C, r = self.run_all()
            self.assertEqual(r["reuse"]["rows"][0][0], want)
        self.mk(False, True)
        _C, r = self.run_all()
        self.assertGreaterEqual(r["reuse"]["count"], 1)


class Spelling(Env):
    def test_pairs_and_table(self):
        d = [("s1", [narr("n1", "ザンクトの町。"), narr("n2", "ザンクスの町。"), narr("n3", "ベクタが来た。"),
                     narr("n4", "ベクターが来た。"), narr("n5", "ラモン・ゼノビアの話。"), narr("n6", "ゼノビヤの話。"),
                     narr("n7", "常磐島へ行く。"), narr("n8", "常盤島へ行く。")])]
        # the draft has the first of each pair only
        dr = script([("s1", [narr("n1", "ザンクトの町。"), narr("n3", "ベクタが来た。"), narr("n5", "ラモン・ゼノビアの話。"),
                             narr("n7", "常磐島へ行く。")])])
        put(self.dr, 1, dr)
        put(self.ad, 1, script(d))
        _C, r = self.run_all(expected=1)
        rows = {tuple(sorted((x[2], x[3]))): x for x in r["spelling"]["rows"]}
        self.assertIn(("ベクタ", "ベクター"), rows)
        self.assertEqual(rows[("ベクタ", "ベクター")][1], "norm")
        key = tuple(sorted(("常磐島", "常盤島")))
        self.assertIn(key, rows)
        self.assertEqual(rows[key][1], "kanji-known")
        self.assertEqual(rows[key][0], 0)
        self.assertIn("fixable", rows[key][15])      # neither is recorded
        # a form the draft never had, against the table's spelling
        self.assertTrue(any(x[0] == 0 and "ゼノビヤ" in (x[2] + x[3]) for x in r["spelling"]["rows"]))
        # two short words, one of them new in the adaptation: listed, below the others
        self.assertEqual(rows[("ザンクス", "ザンクト")][0], 1)

    def test_recorded_forms_cannot_be_fixed(self):
        put(self.dr, 1, script([("s1", [line("a", "ベクタが来た。", voice=self.vd(1)), line("b", "ベクターが来た。", voice=self.vd(2))])]))
        put(self.ad, 1, script([("s1", [line("a", "ベクタが来た。", voice="../draft/v/00001.wav"),
                                        line("b", "ベクターが来た。", voice="../draft/v/00002.wav"), narr("c", "ベクターだ。")])]))
        _C, r = self.run_all(expected=1)
        row = r["spelling"]["rows"][0]
        self.assertIn("both-recorded", row[15])


class First(Env):
    def test_introduction_cut(self):
        intro = narr("i1", "彼の名はザンクト。")
        later = line("l1", "ザンクトが来る。", "c002")
        more = [line("m%d" % k, "ザンクトだ。", "c002") for k in range(3)]
        put(self.dr, 1, script([("s1", [intro, later] + more)]))
        put(self.ad, 1, script([("s1", [later] + more)]))
        C, r = self.run_all(expected=1)
        # not a table name; kata words are not tracked, so use a quoted name
        put(self.dr, 1, script([("s1", [narr("i1", "彼の名は『青波川博』。"), narr("l1", "『青波川博』が来る。"),
                                        narr("l2", "『青波川博』だ。"), narr("l3", "『青波川博』だ。")])]))
        put(self.ad, 1, script([("s1", [narr("l1", "『青波川博』が来る。"), narr("l2", "『青波川博』だ。"),
                                        narr("l3", "『青波川博』だ。")])]))
        C, r = self.run_all(expected=1)
        rows = [x for x in r["first"]["rows"] if x[1] == "青波川博"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "later")
        self.assertEqual(rows[0][5], "1:i1")
        self.assertEqual(rows[0][9], "1:l1")
        self.assertEqual(rows[0][4], 1)           # one draft line cut before it
        self.assertEqual(rows[0][8], "line cut")

    def test_added_introduction_is_not_reported(self):
        put(self.dr, 1, script([("s1", [narr("l1", "『青波川博』が来る。"), narr("l2", "『青波川博』だ。"), narr("l3", "『青波川博』だ。")])]))
        put(self.ad, 1, script([("s1", [narr("g1", "『青波川博』という男。", generated=True), narr("l1", "『青波川博』が来る。"),
                                        narr("l2", "『青波川博』だ。"), narr("l3", "『青波川博』だ。")])]))
        _C, r = self.run_all(expected=1)
        self.assertEqual([x for x in r["first"]["rows"] if x[1] == "青波川博"], [])
        self.assertGreaterEqual(r["first"]["counts"].get("earlier", 0), 1)

    def test_table_name_gone(self):
        put(self.dr, 1, script([("s1", [narr("l1", "ラモン・ゼノビアが来る。")])]))
        put(self.ad, 1, script([("s1", [narr("l2", "誰かが来る。", generated=True)])]))
        _C, r = self.run_all(expected=1)
        self.assertTrue(any(x[0] == "name_gone" and x[1] == "ラモン・ゼノビア" for x in r["first"]["rows"]))
        # a name of a repeated-sound word is not a spelling pair of itself
        self.assertEqual([x for x in r["spelling"]["rows"] if x[2] == x[3]], [])


class Speakers(Env):
    def test_definitions_differ_between_episodes(self):
        put(self.dr, 1, script([("s1", [line("a", "あ。")])]))
        put(self.dr, 2, script([("s1", [line("a", "あ。")])]))
        put(self.ad, 1, script([("s1", [line("a", "あ。")])]))
        c2 = chars()
        c2["c002"] = {"name": "別名", "expressions": {"e2": {"image": "b.png"}}, "voice": {"speaker": "x"}}
        c2["c003"] = {"name": "ミラ"}
        put(self.ad, 2, script([("s1", [line("a", "あ。"), line("b", "い。", "c077")])], c2))
        _C, r = self.run_all()
        what = {(x[0], x[1]) for x in r["speakers"]["rows"] if len(x) == 3}
        self.assertIn(("c002", "name"), what)
        self.assertIn(("c002", "voice"), what)
        self.assertIn(("c077", "undefined-in-episode"), what)
        self.assertTrue(any(x[1] == "same-name-several-ids" for x in r["speakers"]["rows"] if len(x) == 3))
        ids = {x[0] for x in r["speakers"]["tables"]["05_speakers.tsv"][1]}
        self.assertIn("c001", ids)

    def test_handover_in_a_conversation(self):
        ls = []
        # c009 is generic (table). c002 talks to c001; the generic one hands over to c002 in the middle of it.
        seq = [("c001", 1), ("c009", 2), ("c001", 3), ("c009", 4), ("c001", 5), ("c002", 6), ("c001", 7), ("c002", 8)]
        for k, (sp, vn) in enumerate(seq):
            ls.append(line("l%d" % k, "言う%d。" % k, sp, voice=self.vd(vn)))
        put(self.dr, 1, script([("s1", ls)]))
        put(self.ad, 1, script([("s1", [dict(x, voiceFile="../draft/v/" + os.path.basename(x["voiceFile"])) for x in ls])]))
        _C, r = self.run_all(expected=1)
        hs = [x for x in r["speakers"]["infer"] if x[0].startswith("handover")]
        self.assertEqual(len(hs), 1)
        self.assertEqual(hs[0][0], "handover+serial+new")      # c002 had not spoken before
        self.assertEqual((hs[0][4], hs[0][5]), ("c009", "c002"))

    def test_sprite_of_another(self):
        put(self.dr, 1, script([("s1", [line("a", "あ。", "c002", expression="e1")])]))
        put(self.ad, 1, script([("s1", [line("a", "あ。", "c002", expression="e1")])]))
        _C, r = self.run_all(expected=1)
        self.assertEqual(r["speakers"]["infer"][0][0], "sprite-of-another")


class Readings(Env):
    def test_names_and_digits(self):
        ls = [narr("n1", "青波ミラは笑った。"), narr("n2", "青波ミラは歩く。", reading="あおなみみらはあるく。"),
              narr("n3", "５人が来た。"), narr("n4", "８月１０日だった。", reading="はちがつとおかだった。"),
              narr("n5", "千円だ。"), narr("n6", "３つ。")]
        put(self.dr, 1, script([("s1", ls)]))
        put(self.ad, 1, script([("s1", ls)]))
        _C, r = self.run_all(expected=1)
        rows = {x[1]: x for x in r["readings"]["rows"]}
        self.assertIn("reading-on-some-lines", rows["青波ミラ"][0])
        self.assertEqual(rows["青波ミラ"][4:7], [2, 1, 1])
        self.assertEqual(r["readings"]["counts"]["counted_digit_lines"], 3)
        self.assertEqual(r["readings"]["counts"]["synth_lines"], 6)
        tot = r["readings"]["tables"]["06_synth_per_episode.tsv"][1][-1]
        self.assertEqual(tot[0], "total")
        self.assertEqual(tot[1], 6)

    def test_unknown_reading_from_files(self):
        ls = [narr("n1", "北山川を渡る。"), narr("n2", "北山川は広い。")]
        put(self.dr, 1, script([("s1", ls)]))
        put(self.ad, 1, script([("s1", ls)]))
        _C, r = self.run_all(expected=1)
        self.assertIn("no-reading-known", {x[1]: x for x in r["readings"]["rows"]}["北山川"][0])
        nm = os.path.join(self.tmp, "names.json")
        with open(nm, "w", encoding="utf-8") as f:
            json.dump({"names": {"北山川": "きたやまがわ"}}, f, ensure_ascii=False)
        _C, r = self.run_all(expected=1, names=[nm])
        self.assertNotIn("no-reading-known", {x[1]: x for x in r["readings"]["rows"]}["北山川"][0])


class Budget(Env):
    def test_minutes_and_retention(self):
        d = [line("a1", "録音。", voice=self.vd(1)), line("a2", "録音二。", "c002", voice=self.vd(2)),
             narr("n1", "あ" * 14), {"id": "d1", "kind": "direction", "sfx": "../draft/v/00003.wav"}]
        dr = script([("s1", [dict(d[0]), dict(d[1], voiceFile=self.vd(2)), d[2]])])
        dr["scenes"][0]["lines"][0]["voiceFile"] = self.vd(1)
        put(self.dr, 1, dr)
        ad = script([("s1", [dict(d[0], voiceFile="../draft/v/00001.wav"), d[2], d[3]])])
        put(self.ad, 1, ad)
        _C, r = self.run_all(expected=1)
        row = r["budget"]["rows"][0]
        hdr = r["budget"]["header"]
        get = lambda k: row[hdr.index(k)]
        self.assertEqual(get("rec lines"), 1)
        self.assertEqual(get("synth lines"), 1)
        self.assertEqual(get("synth chars"), 14)
        self.assertEqual(get("direction lines"), 1)
        self.assertEqual(get("draft rec lines"), 2)
        self.assertEqual(get("kept rec lines"), 1)
        self.assertEqual(get("rec line kept %"), 50.0)
        # 0.5 s + 0.35 | 14/7 s + 0.35 | direction 0.5 s | scene gap 0.6 -> 4.3 s
        self.assertAlmostEqual(get("total min"), round((0.85 + 2.35 + 0.5 + 0.6) / 60, 2), places=2)
        self.assertEqual(r["budget"]["rows"][-1][0], "total")


class Order(Env):
    def test_character_described_before_appearing(self):
        s1 = [narr("n1", "ミラは窓の外を見ていた。"), line("l1", "やあ。", "c001")]
        s2 = [line("m1", "こんにちは。", "c002"), narr("n2", "ミラは笑った。")]
        for folder in (self.dr, self.ad):
            put(folder, 1, script([("s1", s1), ("s2", s2)]))
        _C, r = self.run_all(expected=1)
        rows = r["order"]["rows"]
        self.assertEqual([x[2] for x in rows], ["n1"])
        self.assertEqual(rows[0][5], "yes")        # the name is the subject
        self.assertEqual(rows[0][6], "no")

    def test_narrator_pov_and_generic_ignored(self):
        s1 = [narr("n1", "ゼノは歩いた。"), narr("n2", "男は歩いた。"), line("l1", "やあ。", "c001")]
        for folder in (self.dr, self.ad):
            put(folder, 1, script([("s1", s1)]))
        _C, r = self.run_all(expected=1)
        self.assertEqual(r["order"]["rows"], [])


class Output(Env):
    def test_cli_writes_files(self):
        put(self.dr, 1, script([("s1", [line("a", "あ。", voice=self.vd(1))])]))
        put(self.ad, 1, script([("s1", [line("a", "あ。", voice="../draft/v/00001.wav")])]))
        out = os.path.join(self.tmp, "out")
        work = os.path.join(self.tmp, "work")
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = S.main(["--adapted", self.ad, "--draft", self.dr, "--out", out, "--work", work, "--table", self.table,
                         "--names", "--episodes", "1"])
        self.assertEqual(rc, 0, err.getvalue())
        for f in ("report.md", "report.json", "01_basics.tsv", "07_budget.tsv", "03_spelling.tsv", "04_first_appearance.tsv"):
            self.assertTrue(os.path.isfile(os.path.join(out, f)), f)
        with open(os.path.join(out, "07_budget.tsv"), "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
            js = json.load(f)
        self.assertEqual(js["episodes"], 1)
        self.assertTrue(os.path.isfile(os.path.join(work, "media_cache.json")))
        with open(os.path.join(out, "report.md"), encoding="utf-8") as f:
            self.assertIn("件数", f.read())

    def test_missing_folder(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(S.main(["--adapted", os.path.join(self.tmp, "none"), "--out", self.tmp]), 2)

    def test_tsv_cells_are_flat(self):
        p = os.path.join(self.tmp, "x.tsv")
        S.write_tsv(p, ["a", "b"], [["x\ty", "z\nw"]])
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"\xef\xbb\xbfa\tb\r\nx y\tz w\r\n")


if __name__ == "__main__":
    unittest.main()
