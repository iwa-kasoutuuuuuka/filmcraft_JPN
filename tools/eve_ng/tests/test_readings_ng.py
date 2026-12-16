"""Tests for tools/eve_ng/readings_ng.py.

Run:  python -m unittest discover -s tools/eve_ng/tests
Everything is invented: a small series of scripts, a character table, a seed and short WAV files are written into a
temp directory. No line of the game, and no name from it, is in this file. The recogniser (asr_cpu.py) is not run:
its results are written by hand.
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
import readings_ng as R  # noqa: E402

TABLE = (
    "id\tname\tfull\treading\tsprite\tvoice\tn1\tn2\n"
    "1\tゼノ\tラモン・ゼノビア\tぜの\tbs001\tあり\t1\t1\n"
    "2\t青波\t青波ミラ\tあおなみ みら\tbs002\tあり\t1\t1\n"
    "3\t北村\t北村隼人（推定）\tきたむら はやと\tbs003\tあり\t1\t1\n")


def write_wav(path, seconds=1.0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))


def line(i, text, speaker="c001", **kw):
    d = {"id": i, "speaker": speaker, "text": text}
    d.update(kw)
    return d


def script(lines):
    return {"version": 1, "title": "t",
            "characters": {"c001": {"name": "ゼノ"}, "c002": {"name": "青波"}, "narrator": {"name": "語り"}},
            "scenes": [{"id": "s1", "pov": "c001", "lines": lines}], "route": ["s1"]}


def entry(kind="person", **kw):
    e = R.new_entry(kind)
    e.update(kw)
    return e


def clip(heard, quality=0.0, ok=True, line_id="l", long_vowel=False):
    return {"ok": ok, "heard": heard, "heard_ph": R.kana_to_phonemes(heard) or [], "quality": quality, "line": line_id,
            "ep": 1, "long_vowel": long_vowel}


class Kana(unittest.TestCase):
    def test_clean_reading(self):
        self.assertEqual(R.clean_reading("カタカナ"), "かたかな")
        self.assertEqual(R.clean_reading(" か な・"), "かな")
        self.assertEqual(R.clean_reading("漢字"), "")
        self.assertEqual(R.clean_reading(None), "")
        self.assertEqual(R.clean_reading("あ" * 100), "")

    def test_phonemes_round_trip(self):
        self.assertEqual(R.kana_to_phonemes("きょうこ"), ["ky", "o", "u", "k", "o"])
        self.assertEqual(R.kana_to_phonemes("しゃちょう"), ["sh", "a", "ch", "o", "u"])
        self.assertEqual(R.kana_to_phonemes("かっこ"), ["k", "a", "cl", "k", "o"])
        self.assertEqual(R.kana_to_phonemes("らーめん"), ["r", "a", "a", "m", "e", "N"])
        self.assertIsNone(R.kana_to_phonemes("a"))
        self.assertIsNone(R.kana_to_phonemes("ー"))
        kana, amb = R.phonemes_to_kana(["ky", "o", "o", "k", "o"])
        self.assertEqual(kana, "きょうこ")
        self.assertTrue(amb)                      # おお / おう cannot be told apart by ear
        kana, amb = R.phonemes_to_kana(["k", "a", "N", "pau", "t", "e"])
        self.assertEqual((kana, amb), ("かんて", False))

    def test_long_vowels_are_one_sound(self):
        a = R.kana_to_phonemes("ほうじょう")
        b = R.kana_to_phonemes("ほーじょー")
        self.assertEqual(R.sound_key("ほうじょう"), R.sound_key("ほーじょー"))
        self.assertEqual(R.phoneme_distance(a, b), 0)
        self.assertGreater(R.phoneme_distance(R.kana_to_phonemes("かとり"), R.kana_to_phonemes("かとう")), 0.1)

    def test_locate_cuts_the_word_out(self):
        pre, post = list("ab"), list("yz")
        i, j, q, heard = R.locate(pre, post, list("abXXyz"), 2)
        self.assertEqual((i, j, q), (2, 4, 0.0))
        self.assertEqual(heard[i:j], ["X", "X"])
        i, j, q, heard = R.locate(pre, post, list("abXXyz"))
        self.assertEqual(heard[i:j], ["X", "X"])
        self.assertIsNone(R.locate(pre, post, []))
        self.assertIsNone(R.locate(pre, post, ["a"] * 700))
        # a context that is not there gives a bad quality
        _, _, q, _ = R.locate(list("pqrs"), list("tuvw"), list("abXXyz"), 2)
        self.assertGreater(q, 0.5)

    def test_edit_distance_is_capped(self):
        self.assertEqual(R.edit_distance(list("kitten"), list("sitting")), 3)
        big = ["a"] * 3000
        self.assertIsInstance(R.edit_distance(big, big[:2500]), int)        # a huge table is cut short, not computed


class Numbers(unittest.TestCase):
    def test_int_kana(self):
        self.assertEqual(R.int_kana(300), "さんびゃく")
        self.assertEqual(R.int_kana(600), "ろっぴゃく")
        self.assertEqual(R.int_kana(800), "はっぴゃく")
        self.assertEqual(R.int_kana(3000), "さんぜん")
        self.assertEqual(R.int_kana(8000), "はっせん")
        self.assertEqual(R.int_kana(1200), "せんにひゃく")
        self.assertEqual(R.int_kana(30000000), "さんぜんまん")
        self.assertEqual(R.int_kana(0), "")
        self.assertEqual(R.int_kana(-5), "")
        self.assertEqual(R.int_kana(10 ** 15), "")

    def test_counters(self):
        c = R.counter_reading
        self.assertEqual(c(1, "階"), "いっかい")
        self.assertEqual(c(3, "階"), "さんがい")
        self.assertEqual(c(6, "本"), "ろっぽん")
        self.assertEqual(c(3, "本"), "さんぼん")
        self.assertEqual(c(10, "分"), "じゅっぷん")
        self.assertEqual(c(14, "分"), "じゅうよんぷん")
        self.assertEqual(c(4, "年"), "よねん")
        self.assertEqual(c(20, "歳"), "はたち")
        self.assertEqual(c(8, "匹"), "はっぴき")
        self.assertEqual(c(21, "回"), "にじゅういっかい")
        self.assertEqual(c(2, "回"), "")              # the plain number is left to the synthesizer
        self.assertEqual(c(0, "階"), "")
        self.assertEqual(c(150, "階"), "")
        self.assertEqual(c(5, "未知"), "")

    def test_counted_ruby(self):
        self.assertEqual(R.counted_ruby("３階に行く"), "｜３階《さんがい》に行く")
        self.assertEqual(R.counted_ruby("５月３日"), "｜５月《ごがつ》｜３日《みっか》")
        self.assertEqual(R.counted_ruby("２０分"), "｜２０分《にじゅっぷん》")
        self.assertEqual(R.counted_ruby("１２００円"), "｜１２００《せんにひゃく》円")
        self.assertEqual(R.counted_ruby("３００万"), "｜３００万《さんびゃくまん》")
        self.assertEqual(R.counted_ruby("２人"), "｜２人《ふたり》")
        self.assertEqual(R.counted_ruby("何も無い"), "何も無い")
        # a number already inside ruby is not touched again
        self.assertEqual(R.counted_ruby("｜３階《さんがい》"), "｜３階《さんがい》")
        # a decimal point is not a counter
        self.assertEqual(R.counted_ruby("３.５階"), "３.５階")

    def test_letters(self):
        self.assertEqual(R.letters_reading("ＭＲＩ"), "えむあーるあい")
        self.assertEqual(R.letters_reading("ABC"), "えーびーしー")
        self.assertEqual(R.letters_reading("ＭＲ１"), "")
        self.assertEqual(R.letters_reading(""), "")


class Dictionary(unittest.TestCase):
    def test_priority_decision_and_recording(self):
        e = entry()
        R.add_candidate(e, "かたかな", R.SRC_GUESS)
        R.add_candidate(e, "ひらがな", R.SRC_TABLE)
        R.add_candidate(e, "あ", R.SRC_TABLE)          # a duplicate source with another reading is kept as a candidate
        R.resolve(e)
        self.assertEqual((e["reading"], e["source"], e["confidence"]), ("ひらがな", R.SRC_TABLE, R.HIGH))
        self.assertIn("two-ways", e["reasons"])
        e["decision"] = "かたかな"
        R.resolve(e)
        self.assertEqual((e["reading"], e["source"], e["status"]), ("かたかな", R.SRC_USER, "decided"))
        self.assertNotIn("two-ways", e["reasons"])
        e["decision"] = "-"
        R.resolve(e)
        self.assertEqual((e["reading"], e["status"]), ("", "decided-skip"))

    def test_no_reading_and_low_confidence(self):
        e = R.resolve(entry())
        self.assertEqual(e["confidence"], R.NONE)
        self.assertIn("no-reading", e["reasons"])
        e = entry()
        R.add_candidate(e, "ぐあ", R.SRC_GUESS)
        R.resolve(e)
        self.assertEqual(e["confidence"], R.LOW)
        self.assertIn("low-confidence", e["reasons"])

    def test_recording_agrees_with_a_candidate(self):
        e = entry()
        R.add_candidate(e, "ぐあ", R.SRC_GUESS)
        e["evidence"] = [clip("ぐあ")]
        R.resolve(e)
        self.assertEqual((e["reading"], e["source"], e["confidence"], e["status"]), ("ぐあ", R.SRC_REC, R.HIGH, "ok-recording"))

    def test_recording_replaces_a_guess_but_not_a_table_reading(self):
        guess = entry()
        R.add_candidate(guess, "ぐあ", R.SRC_GUESS)
        guess["evidence"] = [clip("ぐい", 0.05, line_id="a"), clip("ぐい", 0.1, line_id="b")]
        R.resolve(guess)
        self.assertEqual((guess["reading"], guess["source"], guess["confidence"]), ("ぐい", R.SRC_REC, R.HIGH))
        self.assertIn("recording-differs", guess["reasons"])
        table = entry()
        R.add_candidate(table, "ぐあ", R.SRC_TABLE)
        table["evidence"] = [clip("ぐい", 0.05)]
        R.resolve(table)
        self.assertEqual((table["reading"], table["status"]), ("ぐあ", "conflict"))
        self.assertIn("recording-differs", table["reasons"])

    def test_nothing_located_is_unverified(self):
        e = entry()
        R.add_candidate(e, "ぐあ", R.SRC_GUESS)
        e["evidence"] = [clip("", 1.0, ok=False)]
        R.resolve(e)
        self.assertEqual(e["status"], "unverified")
        self.assertIn("not-verified", e["reasons"])
        self.assertEqual(e["reading"], "ぐあ")          # the old reading stays; a person is asked

    def test_two_ways_without_candidate(self):
        e = entry()
        e["evidence"] = [clip("ぐあ", 0.05, line_id="a"), clip("ぐい", 0.05, line_id="b")]
        R.resolve(e)
        self.assertEqual(e["status"], "two-ways")
        self.assertEqual(e["reading"], "")

    def test_build_from_scripts(self):
        tmp = tempfile.mkdtemp()
        try:
            ad = os.path.join(tmp, "ad")
            os.makedirs(ad)
            wav = os.path.join(tmp, "v.wav")
            write_wav(wav)
            s = script([line("a1", "青波は３階にいた。"), line("a2", "青波は言った。", voiceFile=wav),
                        line("a3", "ＵＳＢを渡した。", speaker="narrator"), line("a4", "夕暮れの空。")])
            with open(os.path.join(ad, "eve_ng.ep01.fcscript.json"), "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False)
            table = os.path.join(tmp, "t.tsv")
            with open(table, "w", encoding="utf-8-sig") as f:
                f.write(TABLE)
            seed = os.path.join(tmp, "seed.json")
            with open(seed, "w", encoding="utf-8") as f:
                json.dump({"include": {"夕暮れ": {"kind": "hard", "reading": "ゆうぐれ", "sure": True},
                                       "月": {"kind": "hard", "reading": "つき"}, "不在語": {"kind": "hard", "reading": "ふざいご"}},
                           "exclude": ["月"]}, f, ensure_ascii=False)
            d = R.build_dictionary(ad, table, [], None, seed)
            w = d["words"]
            self.assertEqual(w["青波"]["reading"], "あおなみ")
            self.assertEqual((w["青波"]["lines"], w["青波"]["recorded"]), (1, 1))
            self.assertEqual(w["夕暮れ"]["confidence"], R.MID)
            self.assertEqual(w["ＵＳＢ"]["reading"], "ゆーえすびー")
            self.assertNotIn("不在語", w)            # a word no synthesized line has is dropped
            self.assertNotIn("月", w)
            self.assertNotIn("ゼノ", w)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Applying(unittest.TestCase):
    def words(self):
        w = {"青波": entry(reading="あおなみ", source=R.SRC_TABLE, confidence=R.HIGH),
             "夕暮れ": entry("hard", reading="ゆうぐれ", source=R.SRC_SURE, confidence=R.MID),
             "ＵＳＢ": entry("acronym", reading="ゆーえすびー", source=R.SRC_RULE, confidence=R.MID),
             "仮": entry(reading="かり", source=R.SRC_GUESS, confidence=R.LOW),
             "雨": entry("term", reading="あめ", source=R.SRC_SURE, confidence=R.MID),
             "名無": entry()}
        return w

    def test_ruby_words(self):
        pats = R.make_patterns(self.words(), R.MID)
        out = R.ruby_words("青波と夕暮れ、ＵＳＢ。仮の雨。", pats)
        self.assertEqual(out, "｜青波《あおなみ》と｜夕暮れ《ゆうぐれ》、｜ＵＳＢ《ゆーえすびー》。仮の雨。")

    def test_low_confidence_is_not_written(self):
        pats = R.make_patterns(self.words(), R.MID)
        self.assertEqual(R.ruby_words("『仮』", pats), "『仮』")
        pats = R.make_patterns(self.words(), R.LOW)
        self.assertEqual(R.ruby_words("『仮』", pats), "『｜仮《かり》』")

    def test_hard_words_respect_boundaries(self):
        w = {"夕暮": entry("hard", reading="ゆうぐれ", source=R.SRC_SURE, confidence=R.MID)}
        pats = R.make_patterns(w, R.MID)
        self.assertEqual(R.ruby_words("初夕暮", pats), "初夕暮")        # inside a longer kanji run: left alone
        self.assertEqual(R.ruby_words("夕暮", pats), "｜夕暮《ゆうぐれ》")

    def test_single_kanji_only_in_quotes(self):
        w = {"雨": entry("term", reading="あめ", source=R.SRC_SURE, confidence=R.MID)}
        pats = R.make_patterns(w, R.MID)
        self.assertEqual(R.ruby_words("雨が降る", pats), "雨が降る")
        self.assertEqual(R.ruby_words("『雨』とは", pats), "『｜雨《あめ》』とは")

    def test_existing_ruby_is_not_nested(self):
        pats = R.make_patterns(self.words(), R.MID)
        self.assertEqual(R.ruby_words("｜青波《あお》です", pats), "｜青波《あお》です")

    def run_apply(self, lines, words=None):
        s = script(lines)
        report = []
        st = R.apply_script(s, R.make_patterns(words or self.words(), R.MID), words or self.words(), R.MID, 1, report)
        return s["scenes"][0]["lines"], st, report

    def test_recorded_and_direction_lines_are_left(self):
        lines, st, _ = self.run_apply([
            line("a", "青波が来た。", voiceFile="x.wav"),
            line("b", "青波が来た。", kind="direction"),
            line("c", "青波が来た。", spoken=False),
            line("d", "青波が来た。")])
        self.assertNotIn("reading", lines[0])
        self.assertNotIn("reading", lines[1])
        self.assertNotIn("reading", lines[2])
        self.assertEqual(lines[3]["reading"], "｜青波《あおなみ》が来た。")
        self.assertEqual(lines[3]["text"], "青波が来た。")
        self.assertEqual(st["synth"], 1)
        self.assertEqual(st["names"], 1)

    def test_kinds_are_counted(self):
        lines, st, _ = self.run_apply([line("a", "青波は３階。"), line("b", "夕暮れ。"), line("c", "ただの文。")])
        self.assertEqual((st["names"], st["counters"], st["other"], st["changed"]), (1, 1, 1, 2))
        self.assertNotIn("reading", lines[2])

    def test_text_is_never_changed(self):
        text = "青波は３階の夕暮れにＵＳＢを見た。"
        lines, _, _ = self.run_apply([line("a", text)])
        self.assertEqual(lines[0]["text"], text)
        self.assertIn("｜３階《さんがい》", lines[0]["reading"])

    def test_digits_left_over_are_counted(self):
        _, st, _ = self.run_apply([line("a", "７が出た。")])
        self.assertEqual(st["digit_lines_left"], 1)

    def test_own_reading_disagrees_with_a_guess_stays(self):
        w = self.words()
        lines, st, report = self.run_apply([line("a", "青波が来た。", reading="｜青波《あおは》が来た。")], w)
        self.assertEqual(lines[0]["reading"], "｜青波《あおは》が来た。")
        self.assertEqual(report[0]["action"], "kept")
        self.assertEqual(report[0]["dictionary"], "あおなみ")

    def test_own_reading_disagrees_with_a_recording(self):
        w = self.words()
        w["青波"]["source"] = R.SRC_REC
        lines, _, report = self.run_apply([line("a", "青波が来た。", reading="｜青波《あおは》が来た。")], w)
        self.assertEqual(lines[0]["reading"], "｜青波《あおなみ》が来た。")
        self.assertEqual(report[0]["action"], "dictionary")

    def test_own_reading_that_agrees_is_kept(self):
        lines, _, report = self.run_apply([line("a", "青波が来た。", reading="｜青波《あおなみ》が来た。")])
        self.assertEqual(report, [])
        self.assertEqual(lines[0]["reading"], "｜青波《あおなみ》が来た。")

    def test_hostile_lines(self):
        s = {"scenes": [{"lines": [None, 5, {"text": 7}, {"id": "x", "text": "青波" * 5000}, {"text": ""}]}, "x", {"lines": "no"}]}
        R.apply_script(s, R.make_patterns(self.words(), R.MID), self.words(), R.MID, 1, [])
        self.assertEqual(R.apply_script({}, [], {}, R.MID, 1, []).get("synth", 0), 0)

    def test_command_writes_a_copy_and_leaves_the_input(self):
        tmp = tempfile.mkdtemp()
        try:
            ind, out = os.path.join(tmp, "in"), os.path.join(tmp, "out")
            os.makedirs(ind)
            s = script([line("a", "青波は２０分待った。"), line("b", "ただの文。", voiceFile="x.wav")])
            p = os.path.join(ind, "eve_ng.ep03.fcscript.json")
            raw = json.dumps(s, ensure_ascii=False, indent=1).replace("\n", "\r\n")
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(raw)
            dpath = os.path.join(tmp, "d.json")
            with open(dpath, "w", encoding="utf-8") as f:
                json.dump({"words": {"青波": entry(reading="あおなみ", source=R.SRC_TABLE, confidence=R.HIGH)}}, f, ensure_ascii=False)
            rep = os.path.join(tmp, "rep.json")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = R.main(["apply", "--dict", dpath, "--in", ind, "--out", out, "--report", rep])
            self.assertEqual(rc, 0)
            with open(p, encoding="utf-8", newline="") as f:
                self.assertEqual(f.read(), raw)                 # the input is untouched
            name = "eve_ng.ep03.fcscript.json"
            with open(os.path.join(out, name), encoding="utf-8", newline="") as f:
                text = f.read()
            self.assertIn("\r\n", text)                          # the line ending of the input is kept
            new = json.loads(text)
            ln = new["scenes"][0]["lines"]
            self.assertEqual(ln[0]["reading"], "｜青波《あおなみ》は｜２０分《にじゅっぷん》待った。")
            self.assertNotIn("reading", ln[1])
            self.assertEqual(json.loads(buf.getvalue())["total"]["names"], 1)
            # the same folder as the input is refused
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(R.main(["apply", "--dict", dpath, "--in", ind, "--out", ind]), 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_refuses_to_write_into_the_repository(self):
        inside = os.path.join(R._REPO, "tools", "eve_ng", "should_not_exist.json")
        with self.assertRaises(ValueError):
            R.write_private(inside, "{}")
        self.assertFalse(os.path.exists(inside))


class Listening(unittest.TestCase):
    def test_pick_clips_uses_context_and_distinct_episodes(self):
        tmp = tempfile.mkdtemp()
        try:
            ad = os.path.join(tmp, "ad")
            os.makedirs(ad)
            for ep in (1, 2):
                wav = os.path.join(tmp, f"v{ep}.wav")
                write_wav(wav, 1.0)
                lines = [line(f"r{ep}", "そこへ青波が来た。", voiceFile=wav), line(f"s{ep}", "青波が笑う。")]
                with open(os.path.join(ad, f"eve_ng.ep{ep:02d}.fcscript.json"), "w", encoding="utf-8") as f:
                    json.dump(script(lines), f, ensure_ascii=False)
            eps = R.collect_lines(ad)
            clips = R.pick_clips(R.SC.flat(eps), "青波", 3)
            self.assertEqual(len(clips), 2)
            self.assertEqual({c["ep"] for c in clips}, {1, 2})
            self.assertEqual(clips[0]["pre"], "そこへ")
            self.assertEqual(clips[0]["post"], "が来た。")
            self.assertEqual(R.pick_clips(R.SC.flat(eps), "存在しない", 3), [])
            self.assertEqual(R.pick_clips(R.SC.flat(eps), "青", 3), [])           # a single kanji only counts when quoted
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_judge_clip(self):
        job = {"ep": 1, "line": "l", "wav": "x", "text": "t"}
        word = R.kana_to_phonemes("ぐあい")
        pre, post = R.kana_to_phonemes("そこで"), R.kana_to_phonemes("がでた")
        res = {"ph": pre + word + post, "pre_ph": pre, "post_ph": post, "word_ph": word, "whisper": "そこでぐあいがでた"}
        c = R.judge_clip(job, res, "具合")
        self.assertTrue(c["ok"])
        self.assertEqual(c["heard"], "ぐあい")
        self.assertEqual(c["quality"], 0)
        bad = R.judge_clip(job, {"error": "boom"}, "具合")
        self.assertFalse(bad["ok"])
        self.assertEqual(R.judge_clip(job, None, "具合")["ok"], False)
        noise = R.judge_clip(job, {**res, "ph": list("qxzjw") * 6}, "具合")
        self.assertFalse(noise["ok"])               # the context is not in what was heard

    def test_read_results_skips_bad_lines(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "r.jsonl")
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"id": "a", "ph": []}\nnot json\n[1]\n{"id": 5}\n{"id": "b"}\n')
            self.assertEqual(sorted(R.read_results(p)), ["a", "b"])
            self.assertEqual(R.read_results(os.path.join(tmp, "none")), {})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_plan_clips_budget_and_selection(self):
        tmp = tempfile.mkdtemp()
        try:
            ad = os.path.join(tmp, "ad")
            os.makedirs(ad)
            lines = []
            for k in range(6):
                wav = os.path.join(tmp, f"v{k}.wav")
                write_wav(wav)
                lines.append(line(f"r{k}", "そこへ青波が来た。", voiceFile=wav))
                lines.append(line(f"q{k}", "そこへ具合が来た。", voiceFile=wav))
            lines.append(line("s", "青波と具合と既知。"))
            with open(os.path.join(ad, "eve_ng.ep01.fcscript.json"), "w", encoding="utf-8") as f:
                json.dump(script(lines), f, ensure_ascii=False)
            d = {"words": {"青波": R.resolve(entry(recorded=6, lines=1)), "具合": R.resolve(entry("hard", recorded=6, lines=1)),
                           "既知": R.resolve(entry(recorded=0, lines=1))}}
            R.add_candidate(d["words"]["具合"], "ぐあい", R.SRC_SURE)
            R.resolve(d["words"]["具合"])
            jobs, per = R.plan_clips(d, R.collect_lines(ad), 4, 3, 0)
            self.assertEqual(len(jobs), 4)
            self.assertEqual({j["word"] for j in jobs}, {"青波", "具合"})
            self.assertNotIn("既知", per)            # nobody says it: nothing to listen to
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Decisions(unittest.TestCase):
    def test_load_and_apply(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "dec.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"decisions": {"青波": "あおなみ", "空": "-", "悪": "漢字", "数": 5, "": "あ"}}, f, ensure_ascii=False)
            dec = R.load_decisions(p)
            self.assertEqual(dec, {"青波": "あおなみ", "空": "-"})
            d = {"words": {"青波": R.resolve(entry(reading="")), "空": R.resolve(entry())}}
            self.assertEqual(R.apply_decisions(d, {**dec, "未知": "あ"}), 2)
            self.assertEqual(d["words"]["青波"]["reading"], "あおなみ")
            self.assertEqual(d["words"]["青波"]["source"], R.SRC_USER)
            self.assertEqual(d["words"]["空"]["status"], "decided-skip")
            with open(p, "w", encoding="utf-8") as f:
                f.write("[1]")
            with self.assertRaises(ValueError):
                R.load_decisions(p)
            with self.assertRaises(ValueError):
                R.load_decisions(os.path.join(tmp, "missing.json"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_decide_command_and_apply_with_decisions(self):
        tmp = tempfile.mkdtemp()
        try:
            dpath = os.path.join(tmp, "d.json")
            with open(dpath, "w", encoding="utf-8") as f:
                json.dump({"words": {"青波": R.resolve(entry())}}, f, ensure_ascii=False)
            dec = os.path.join(tmp, "dec.json")
            with open(dec, "w", encoding="utf-8") as f:
                json.dump({"decisions": {"青波": "あおなみ"}}, f, ensure_ascii=False)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(R.main(["decide", "--dict", dpath, "--decisions", dec]), 0)
            with open(dpath, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["words"]["青波"]["reading"], "あおなみ")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Confirm(unittest.TestCase):
    def test_items_are_the_uncertain_words(self):
        sure = R.resolve(entry(lines=9))
        R.add_candidate(sure, "あ", R.SRC_TABLE)
        R.resolve(sure)
        guess = entry(lines=5)
        R.add_candidate(guess, "ぐあ", R.SRC_GUESS)
        R.resolve(guess)
        none = R.resolve(entry(lines=3))
        two = entry(lines=2)
        R.add_candidate(two, "ぐあ", R.SRC_TABLE)
        R.add_candidate(two, "ぐい", R.SRC_DRAFT)
        R.resolve(two)
        self.assertIsNone(R.confirm_item("青", sure))
        self.assertIn("low-confidence", R.confirm_item("青", guess))
        self.assertIn("no-reading", R.confirm_item("青", none))
        self.assertIn("two-ways", R.confirm_item("青", two))
        self.assertIsNone(R.confirm_item("あお", none))            # no kanji: nothing to read wrongly
        decided = entry()
        decided["decision"] = "あ"
        R.resolve(decided)
        self.assertIsNone(R.confirm_item("青", decided))

    def test_page_is_written_with_audio_and_no_network(self):
        tmp = tempfile.mkdtemp()
        try:
            wav = os.path.join(tmp, "src", "a.wav")
            write_wav(wav)
            e = entry(lines=4, recorded=1, episodes=[1, 2])
            R.add_candidate(e, "ぐあ", R.SRC_GUESS)
            e["evidence"] = [{"wav": wav, "ep": 1, "line": "r1", "text": "そこへ</script>青波が来た", "heard": "ぐい", "ok": False}]
            R.resolve(e)
            dpath = os.path.join(tmp, "d.json")
            with open(dpath, "w", encoding="utf-8") as f:
                json.dump({"words": {"青波": e}}, f, ensure_ascii=False)
            out = os.path.join(tmp, "out")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(R.main(["confirm", "--dict", dpath, "--out-dir", out]), 0)
            info = json.loads(buf.getvalue())
            self.assertEqual((info["items"], info["wavs"]), (1, 1))
            with open(os.path.join(out, "confirm.html"), encoding="utf-8") as f:
                page = f.read()
            self.assertIn('src":"wav/1_r1.wav"', page.replace(" ", ""))
            self.assertTrue(os.path.isfile(os.path.join(out, "wav", "1_r1.wav")))
            self.assertNotIn("http://", page.replace("http://www.w3.org", ""))
            self.assertNotIn("https://", page)
            self.assertEqual(page.count("</script>"), 1)            # a line cannot close the page's script
            self.assertIn("decisions.json", page)
            # decisions given to the command are applied before the list is made
            dec = os.path.join(tmp, "dec.json")
            with open(dec, "w", encoding="utf-8") as f:
                json.dump({"decisions": {"青波": "ぐあい"}}, f, ensure_ascii=False)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(R.main(["confirm", "--dict", dpath, "--out-dir", out, "--decisions", dec]), 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class General(unittest.TestCase):
    def test_kanji_lists(self):
        self.assertTrue(R.jis1_kanji("日"))
        self.assertFalse(R.jis1_kanji("a"))
        self.assertFalse(R.jis1_kanji("嘲"))
        self.assertTrue(R.rare_kanji("嘲笑"))
        self.assertFalse(R.rare_kanji("日本"))
        self.assertFalse(R.rare_kanji("ひらがな"))

    def test_trial_material_reads_checks_and_rounds(self):
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "readings.check.json"), "w", encoding="utf-8") as f:
                json.dump({"lines": {"a": {"words": {"蜜柑": "みかん", "壱": "いち", "": "x", "悪": "漢字"}}, "b": 5, "c": {"words": 3}}}, f,
                          ensure_ascii=False)
            with open(os.path.join(tmp, "fix.r1.json"), "w", encoding="utf-8") as f:
                json.dump({"changed": [{"id": "a", "added": [["蜜柑", "みかん"], ["x"], [1, 2]]}, 7, {"added": "no"}]}, f,
                          ensure_ascii=False)
            with open(os.path.join(tmp, "other.json"), "w", encoding="utf-8") as f:
                f.write("{")
            flagged, rounds = R.trial_material(tmp)
            self.assertEqual(flagged, {"蜜柑": "みかん", "壱": "いち"})
            self.assertEqual(rounds, {"蜜柑": "みかん"})
            self.assertEqual(R.trial_material(os.path.join(tmp, "none")), ({}, {}))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def make(self, n_lines, extra=None):
        """Records for an invented series: a word of rare kanji, a word read two ways, a flagged one, a name."""
        class Rec:
            def __init__(self, ep, i, kind="synth"):
                self.ep, self.id, self.kind, self.text = ep, f"l{i}", kind, f"{ep}-{i}｜嘲笑｜蜜柑青波"
        return [Rec(1, i) for i in range(n_lines)]

    def test_general_words(self):
        recs = self.make(3)
        recs[0].text = "嘲笑 蜜柑 青波 方 方 入れ"
        recs[1].text = "嘲笑 蜜柑 方"
        recs[2].text = "蜜柑 入れ"
        tok = {"1:l0": [["嘲笑", "チョウショウ", "名詞/一般"], ["蜜柑", "ミカン", "名詞/一般"], ["青波", "アオナミ", "名詞/固有名詞"],
                       ["方", "ホウ", "名詞/一般"], ["方", "カタ", "名詞/一般"], ["入れ", "イレ", "動詞/自立"]],
               "1:l1": [["嘲笑", "チョウショウ", "名詞/一般"], ["蜜柑", "ミカン", "名詞/一般"], ["方", "ホウ", "名詞/一般"]],
               "1:l2": [["蜜柑", "ミカン", "名詞/一般"], ["入れ", "イレ", "動詞/自立"], ["、", "、", "記号/読点"], 7, ["x"]]}
        d = {"words": {"青波": R.resolve(entry(reading="")), "蜜柑": R.resolve(entry("hard"))}}
        d["words"]["青波"]["kind"] = "person"
        found = R.general_words(d, recs, tok, {"蜜柑": "みかん", "入れ": "いれ", "方": "ほう"}, {"嘲笑": "ちょうしょう"})
        w = d["words"]
        self.assertEqual(w["嘲笑"]["reading"], "ちょうしょう")
        self.assertEqual(w["嘲笑"]["origin"], "ojt")
        self.assertEqual(w["嘲笑"]["cls"], "general")
        self.assertIn("表外字", w["嘲笑"]["tags"])
        self.assertNotIn("方", w)                                 # read two ways: left to the check after synthesis
        self.assertIn("方", d["context"]["auto"])
        self.assertNotIn("入れ", w)                               # an everyday word the check flagged: only watched
        self.assertIn("入れ", d["watch"])
        self.assertEqual(w["青波"]["origin"] if "origin" in w["青波"] else "", "")    # a name stays in the name section
        self.assertEqual([c["source"] for c in w["蜜柑"]["candidates"]], [R.SRC_OJT])  # a known word gets a candidate
        self.assertEqual((found["taken"], found["frequentFlagged"]), (1, 1))
        # a second run replaces what the first found, and keeps its decisions
        w["嘲笑"]["decision"] = "ちょうわらい"
        R.general_words(d, recs, tok, {}, {})
        self.assertEqual(d["words"]["嘲笑"]["reading"], "ちょうわらい")

    def test_general_is_written_as_ruby_without_nesting(self):
        words = {"青波": entry(reading="あおなみ", source=R.SRC_TABLE, confidence=R.HIGH),
                 "嘲笑": entry("hard", reading="ちょうしょう", source=R.SRC_OJT, confidence=R.MID),
                 "波": entry("hard", reading="なみ", source=R.SRC_OJT, confidence=R.MID)}
        out = R.ruby_words("青波の嘲笑と『波』", R.make_patterns(words, R.MID))
        self.assertEqual(out, "｜青波《あおなみ》の｜嘲笑《ちょうしょう》と『｜波《なみ》』")
        # a word of the ordinary section that is the same as the inside of a name is not written inside its ruby
        words["青波"]["kind"] = "person"
        words["波"]["kind"] = "hard"
        words["青波"]["reading"] = "あおは"
        self.assertEqual(R.ruby_words("青波", R.make_patterns(words, R.MID)), "｜青波《あおは》")

    def test_tokens_helper_is_optional(self):
        # without the venv the command fails cleanly instead of crashing
        with self.assertRaises(ValueError):
            R.run_tokens([{"id": "a", "text": "x"}], tempfile.mkdtemp(), os.path.join(tempfile.gettempdir(), "no_such_python.exe"), True)


if __name__ == "__main__":
    unittest.main()
