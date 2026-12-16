"""Tests of series_run.py with stand-in stages and invented scripts (no GPU, no filmcraft-cli, no game text)."""

import copy
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import series_run as sr  # noqa: E402


def script(ep, n=6, dup=False, title=None, povs=("a",)):
    scenes = []
    k = 0
    for si, pov in enumerate(povs):
        lines = []
        for i in range(n):
            k += 1
            lines.append({"id": f"s{si}-{i:03d}", "speaker": "narrator" if i % 3 == 0 else pov, "text": f"テスト{k}の台詞です。"})
        lines.append({"id": f"s{si}-rec", "speaker": pov, "text": "録音あり。", "voiceFile": "v.wav"})
        scenes.append({"id": f"s{si}", "pov": pov, "lines": lines})
    if dup:
        scenes[0]["lines"].append(dict(scenes[0]["lines"][0]))
    return {"version": 1, "title": title or f"第{ep}話 テスト", "characters": {"a": {"name": "A"}, "b": {"name": "B"}, "narrator": {"name": "N"}},
            "scenes": scenes}


class Probe:
    """Stands in for nvidia-smi, the process list and free space."""

    def __init__(self):
        self.smi_out = "0, 500"
        self.apps_out = ""
        self.procs = []
        self.free_fn = lambda path: 10**12
        self.ram = 32 * 2**30
        self.calls = {"smi": 0, "free": 0}
        self.lock = threading.Lock()

    def smi(self):
        with self.lock:
            self.calls["smi"] += 1
        return self.smi_out() if callable(self.smi_out) else self.smi_out

    def apps(self):
        return self.apps_out

    def processes(self):
        return self.procs

    def free(self, path):
        with self.lock:
            self.calls["free"] += 1
        return self.free_fn(path)

    def ram_free(self):
        return self.ram


class Calls:
    def __init__(self):
        self.n = {}
        self.lock = threading.Lock()

    def add(self, name, ep):
        with self.lock:
            self.n[(name, ep)] = self.n.get((name, ep), 0) + 1

    def get(self, name, ep):
        return self.n.get((name, ep), 0)


def stand_in(calls, sleeps=None, fail=None):
    """A stage for every name: copies its input to its output after a sleep, counting the calls."""
    sleeps = sleeps or {}
    out = {}
    for name in sr.STAGES:
        def run(s, ep, inp, name=name):
            calls.add(name, ep.ep)
            time.sleep(sleeps.get(name, 0.0))
            if fail and fail(name, ep.ep):
                raise sr.StageError(f"{name}: asked to fail")
            o = sr.out_path(ep, name)
            shutil.copyfile(inp, o)
            return {"script": o}
        out[name] = sr.Stage(run)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="series_run_test_")
        self.inp = os.path.join(self.tmp, "in")
        os.makedirs(self.inp)
        self.probe = Probe()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_eps(self, n, **kw):
        for e in range(1, n + 1):
            self.write_ep(e, script(e, **kw))

    def write_ep(self, e, sc):
        with io.open(os.path.join(self.inp, f"eve_ng.ep{e:02d}.fcscript.json"), "w", encoding="utf-8") as f:
            json.dump(sc, f, ensure_ascii=False)

    def config(self, **over):
        c = copy.deepcopy(sr.DEFAULTS)
        c.update(input_dir=self.inp, work_root=os.path.join(self.tmp, "work"), out_dir=os.path.join(self.tmp, "out"),
                 tmp_dir=os.path.join(self.tmp, "tmp"), status_dir=None, names=None, sprites=os.path.join(self.tmp, "sprites"),
                 cli=os.path.join(self.tmp, "no-cli.exe"), batch=1)
        c["voices"] = dict(c["voices"], candidates=None, pick={})
        c["readings"] = dict(c["readings"], dir=None, tool=None, source="burst", names_and_counters=False)
        c["disk"] = dict(c["disk"], poll_seconds=0.01, wait_minutes=1)
        c["gpu"] = dict(c["gpu"], poll_seconds=0.01, max_wait_minutes=1)
        c["fake"] = dict(c["fake"], synth_seconds_per_line=0, build_seconds=0, export_seconds=0, validate_seconds=0)
        return sr.merge(c, over)

    def series(self, c, n=None, **kw):
        kw.setdefault("probe", self.probe)
        kw.setdefault("out", io.StringIO())
        kw.setdefault("allow_stale_cli", True)
        return sr.Series(c, only=list(range(1, (n or c.get("episodes", 34)) + 1)), **kw)

    def state(self, c, ep):
        with io.open(os.path.join(c["work_root"], f"ep{ep:02d}", f"ep{ep:02d}.state.json"), encoding="utf-8") as f:
            return json.load(f)


def overlap(intervals):
    """Most intervals open at once."""
    ev = sorted([(a, 1) for a, _ in intervals] + [(b, -1) for _, b in intervals])
    best = cur = 0
    for _, d in ev:
        cur += d
        best = max(best, cur)
    return best


class TestHelpers(unittest.TestCase):
    def test_parse_only(self):
        self.assertEqual(sr.parse_only("1-3,7", 34), [1, 2, 3, 7])
        self.assertEqual(sr.parse_only("5-3, 3", 34), [3, 4, 5])
        self.assertEqual(sr.parse_only("30-40", 34), [30, 31, 32, 33, 34])
        self.assertEqual(sr.parse_only(None, 3), [1, 2, 3])
        with self.assertRaises(ValueError):
            sr.parse_only("a-b", 34)

    def test_duplicate_ids_and_title(self):
        self.assertEqual(sr.check_script(script(2), 2), "")
        self.assertIn("more than once", sr.check_script(script(2, dup=True), 2))
        self.assertIn("episode 3", sr.check_script(script(3), 2))
        self.assertIn("not a script", sr.check_script([], 1))

    def test_narrator_split(self):
        one = script(1)
        self.assertEqual(sr.split_narrator(one), {"narrator": "a"})
        two = script(1, povs=("a", "b"))
        plan = sr.split_narrator(two)
        self.assertEqual(plan, {"narrator_a": "a", "narrator_b": "b"})
        speakers = {l["speaker"] for _, l in sr.iter_lines(two)}
        self.assertNotIn("narrator", speakers)
        self.assertIn("narrator_b", two["characters"])
        refs, missing = sr.speaker_refs(["narrator_a", "narrator_b", "a"], plan, {"a": {"refAudio": "x", "refText": "y"}})
        self.assertEqual(sorted(refs), ["a", "narrator_a"])
        self.assertEqual(missing, ["narrator_b"])

    def test_rebase_absolute(self):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "sub", "mouth"))
            open(os.path.join(d, "sub", "mouth", "m.json"), "w").close()
            out = sr.rebase({"scenes": [{"lines": [{"mouth": "mouth/m.json", "text": "mouth/m.json", "voiceFile": "none.wav"}]}]},
                            os.path.join(d, "sub"))
            l = out["scenes"][0]["lines"][0]
            self.assertTrue(os.path.isabs(l["mouth"]))
            self.assertEqual(l["text"], "mouth/m.json")
            self.assertEqual(l["voiceFile"], "none.wav")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_fill_mouths(self):
        d = tempfile.mkdtemp()
        try:
            for k in ("closed", "open", "a", "o"):
                open(os.path.join(d, f"x01_{k}.png"), "w").close()
            sc = {"characters": {"a": {"expressions": {"e1": {"image": "/far/x01.png"}, "e2": {"image": "/far/x02.png"},
                                                       "e3": {"image": "p.png", "openImage": "q.png"}}}}}
            st = sr.fill_mouths(sc, d)
            e1 = sc["characters"]["a"]["expressions"]["e1"]
            self.assertTrue(e1["openImage"].endswith("x01_open.png"))
            self.assertTrue(e1["image"].endswith("x01_closed.png"))
            self.assertEqual(sorted(e1["vowelImages"]), ["a", "o"])
            self.assertEqual((st["filled"], st["had"], st["noVariants"]), (1, 1, ["x02"]))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_merge_readings(self):
        mine = script(1)
        donor = copy.deepcopy(mine)
        lines = [l for _, l in sr.iter_lines(donor)]
        lines[1]["reading"] = "よみ"
        lines[2]["reading"] = "べつ"
        lines[2]["text"] = "違う文"
        st = sr.merge_readings(mine, donor)
        self.assertEqual((st["taken"], st["textDiffers"]), (1, 1))
        self.assertEqual([l for _, l in sr.iter_lines(mine)][1]["reading"], "よみ")

    def test_gpu_reasons(self):
        self.assertEqual(sr.gpu_reason("3, 900", 50, 8000), "")
        self.assertIn("in use", sr.gpu_reason("80, 900", 50, 8000))
        self.assertIn("in use", sr.gpu_reason("3, 12000", 50, 8000))
        self.assertEqual(sr.gpu_reason("garbage", 50, 8000), "")
        self.assertIn("pid 7", sr.gpu_apps_reason("7, python.exe, 5000", set(), 1000))
        self.assertEqual(sr.gpu_apps_reason("7, python.exe, 5000", {7}, 1000), "")
        procs = [{"ProcessId": 1, "CommandLine": "python filmcraft_tts.py --jobs x"},
                 {"ProcessId": 2, "CommandLine": 'cli.exe exec anime.run {\\"path\\":\\"x\\",\\"synthesize\\":false}'},
                 {"ProcessId": 3, "CommandLine": 'cli.exe exec anime.run {"path":"x"}'},
                 {"ProcessId": 4, "CommandLine": "python tts_readings.py check --script x"},
                 {"ProcessId": 5, "CommandLine": "python series_run.py --fake"},
                 {"ProcessId": 6, "CommandLine": "notepad"}]
        found = [x.split(":")[0] for x in sr.speech_processes(procs, sr.GPU_PATTERNS, {4})]
        self.assertEqual(found, ["1", "3"])

    def test_scratch_slots(self):
        G = 2**30
        self.assertEqual(sr.scratch_slots(15 * G, 25 * G, 2.5, 1, 8, 0, 3), 3)
        self.assertEqual(sr.scratch_slots(15 * G, 25 * G, 2.5, 1, 8, 3, 3), 0)
        self.assertEqual(sr.scratch_slots(4 * G, 25 * G, 2.5, 1, 8, 0, 3), 1)   # the RAM disk is nearly full
        self.assertEqual(sr.scratch_slots(15 * G, 10 * G, 2.5, 1, 8, 0, 3), 0)  # the memory is short
        self.assertEqual(sr.scratch_slots(15 * G, None, 2.5, 1, 8, 1, 9), 4)

    def test_simulate_and_estimate(self):
        end, ends = sr.simulate([10, 10, 10], [25, 25, 25], 2)
        self.assertEqual(ends, [35, 45, 60])
        self.assertEqual(end, 60)
        est = sr.DEFAULTS["estimate"]
        g8, c = sr.estimate_episode(217, est, 8)
        g1, _ = sr.estimate_episode(217, est, 1)
        self.assertLess(g8, g1)
        self.assertGreater(c, 600)
        self.assertEqual(sr.rate_for({"1": 0.1, "8": 0.4}, 12), 0.4)
        self.assertEqual(sr.rate_for({"1": 0.1, "8": 0.4}, 4), 0.1)
        rows = sr.estimate_table(sr.DEFAULTS, [200] * 4)
        self.assertEqual(len(rows), 2 * 2 * 3)

    def test_speak_plans(self):
        eps = [[("S", 10.0), ("C", 5.0), ("S", 2.0), ("C", 5.0)] for _ in range(3)]
        seq_end, seq_ends = sr.simulate_speak(eps, False)
        self.assertEqual((seq_end, seq_ends), (66.0, [22.0, 44.0, 66.0]))
        ov_end, ov_ends = sr.simulate_speak(eps, True)
        self.assertLess(ov_end, seq_end)
        self.assertGreaterEqual(ov_end, 3 * 12.0)  # the GPU lane still synthesizes everything
        for e in ov_ends:
            self.assertGreater(e, 0)
        est = sr.DEFAULTS["estimate"]
        full = sr.speak_jobs(200, est, 8, est["synth_lines_per_second"], 2, False, False)
        narrow = sr.speak_jobs(200, est, 8, est["synth_lines_per_second"], 2, True, False)
        self.assertEqual([k for k, _ in full], ["S", "C", "S", "C", "S", "C"])
        self.assertLess(sum(d for _, d in narrow), sum(d for _, d in full))
        rows = sr.option_table(sr.DEFAULTS, [200] * 5)
        self.assertEqual(len(rows), 4 * len(sr.DEFAULTS["estimate"]["profiles"]))
        busy = [r["endSeconds"] for r in rows if r["profile"] == "busy"]
        self.assertEqual(busy, sorted(busy, reverse=True))

    def test_fill_args(self):
        self.assertEqual(sr.fill_args(["--in", "{in}", "x{out}"], {"in": "A", "out": "B"}), ["--in", "A", "xB"])


class TestLanes(Base):
    def test_gpu_lane_does_not_wait_for_exports(self):
        self.write_eps(4)
        c = self.config(episodes=4)
        calls = Calls()
        s = self.series(c, stages=stand_in(calls, {"speak": 0.15, "export": 0.6}))
        self.assertEqual(s.run(), 0)
        st = {e: self.state(c, e)["stages"] for e in range(1, 5)}
        # the GPU lane takes the episodes one after the other, in order
        speaks = [(st[e]["speak"]["t0"], st[e]["speak"]["t1"]) for e in range(1, 5)]
        self.assertEqual(speaks, sorted(speaks))
        self.assertEqual(overlap(speaks), 1)
        for e in range(1, 5):
            self.assertLessEqual(st[e]["fetch"]["t1"], st[e]["speak"]["t0"])
            self.assertLessEqual(st[e]["speak"]["t1"], st[e]["build"]["t0"])
            self.assertEqual(st[e]["speak"]["lane"], "gpu")
            self.assertTrue(st[e]["export"]["lane"].startswith("cpu"))
        # episode 2 is spoken while episode 1 is still exporting
        self.assertLess(st[2]["speak"]["t0"], st[1]["export"]["t1"])
        self.assertLess(st[3]["speak"]["t1"], st[1]["export"]["t1"] + 0.6)
        status = json.load(io.open(os.path.join(c["out_dir"], "status.json"), encoding="utf-8"))
        self.assertTrue(status["final"])
        self.assertEqual([r["outcome"] for r in status["episodes"]], ["done"] * 4)
        self.assertTrue(os.path.isfile(os.path.join(c["out_dir"], "status.md")))

    def test_cpu_lanes_run_side_by_side(self):
        for lanes in (2, 3):
            with self.subTest(lanes=lanes):
                self.tearDown()
                self.setUp()
                self.write_eps(6)
                c = self.config(episodes=6, lanes={"cpu": lanes, "prep": 2})
                s = self.series(c, stages=stand_in(Calls(), {"export": 0.4}))
                self.assertEqual(s.run(), 0)
                ex = [(self.state(c, e)["stages"]["export"]["t0"], self.state(c, e)["stages"]["export"]["t1"]) for e in range(1, 7)]
                self.assertEqual(overlap(ex), lanes)
                used = {self.state(c, e)["stages"]["export"]["lane"] for e in range(1, 7)}
                self.assertEqual(used, {f"cpu{i}" for i in range(lanes)})

    def test_prep_runs_ahead_of_the_gpu(self):
        self.write_eps(4)
        c = self.config(episodes=4)
        s = self.series(c, stages=stand_in(Calls(), {"speak": 0.3}))
        self.assertEqual(s.run(), 0)
        st = {e: self.state(c, e)["stages"] for e in range(1, 5)}
        # every episode is prepared before the GPU has spoken the second one
        self.assertLess(max(st[e]["validate"]["t1"] for e in range(1, 5)), st[2]["speak"]["t1"])

    def test_a_failed_episode_does_not_stop_the_others(self):
        self.write_eps(4)
        c = self.config(episodes=4)
        s = self.series(c, stages=stand_in(Calls(), fail=lambda name, ep: name == "build" and ep == 2))
        self.assertEqual(s.run(), 1)
        st = {e: self.state(c, e)["stages"] for e in range(1, 5)}
        self.assertEqual(st[2]["build"]["status"], "failed")
        self.assertNotIn("export", st[2])
        for e in (1, 3, 4):
            self.assertEqual(st[e]["result"]["status"], "done")
        rows = json.load(io.open(os.path.join(c["out_dir"], "results.json"), encoding="utf-8"))
        self.assertEqual([r["episode"] for r in rows], [1, 2, 3, 4])
        self.assertFalse(rows[1]["ok"])
        self.assertEqual(rows[1]["failedStage"], "build")
        md = io.open(os.path.join(c["out_dir"], "results.md"), encoding="utf-8").read()
        self.assertIn("✗ build", md)
        status = json.load(io.open(os.path.join(c["out_dir"], "status.json"), encoding="utf-8"))
        self.assertEqual(status["episodes"][1]["outcome"], "failed")

    def test_a_failed_speak_still_lets_the_gpu_go_on(self):
        self.write_eps(3)
        c = self.config(episodes=3)
        s = self.series(c, stages=stand_in(Calls(), fail=lambda name, ep: name == "speak" and ep == 1))
        self.assertEqual(s.run(), 1)
        self.assertEqual(self.state(c, 2)["stages"]["result"]["status"], "done")
        self.assertEqual(self.state(c, 3)["stages"]["result"]["status"], "done")

    def test_duplicate_ids_refused(self):
        self.write_eps(3)
        self.write_ep(2, script(2, dup=True))
        c = self.config(episodes=3, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")})
        s = self.series(c, fake=True)
        self.assertEqual(s.run(), 1)
        st2 = self.state(c, 2)["stages"]
        self.assertEqual(st2["fetch"]["status"], "failed")
        self.assertIn("more than once", st2["fetch"]["error"])
        self.assertEqual(self.state(c, 1)["stages"]["result"]["status"], "done")
        self.assertEqual(self.state(c, 3)["stages"]["result"]["status"], "done")

    def test_title_of_another_episode_refused(self):
        self.write_eps(2)
        self.write_ep(2, script(5))
        c = self.config(episodes=2, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")})
        self.assertEqual(self.series(c, fake=True).run(), 1)
        self.assertIn("episode 5", self.state(c, 2)["stages"]["fetch"]["error"])

    def test_stop_file_starts_nothing_new(self):
        self.write_eps(3)
        c = self.config(episodes=3)
        os.makedirs(c["out_dir"], exist_ok=True)
        open(os.path.join(c["out_dir"], "STOP"), "w").close()
        calls = Calls()
        self.series(c, stages=stand_in(calls)).run()
        self.assertEqual(calls.n, {})
        status = json.load(io.open(os.path.join(c["out_dir"], "status.json"), encoding="utf-8"))
        self.assertEqual({r["outcome"] for r in status["episodes"]}, {"stopped"})


class TestResume(Base):
    def test_resume_after_a_failure(self):
        self.write_eps(3)
        c = self.config(episodes=3)
        calls = Calls()
        broken = {"on": True}
        s = self.series(c, stages=stand_in(calls, fail=lambda name, ep: broken["on"] and name == "export" and ep == 3))
        self.assertEqual(s.run(), 1)
        broken["on"] = False
        calls2 = Calls()
        s2 = self.series(c, stages=stand_in(calls2))
        self.assertEqual(s2.run(), 0)
        # episodes 1 and 2 were done: nothing runs again; episode 3 from its export on
        self.assertEqual({k for k in calls2.n}, {("export", 3), ("result", 3)})

    def test_force_and_from_stage(self):
        self.write_eps(2)
        c = self.config(episodes=2)
        self.series(c, stages=stand_in(Calls())).run()
        calls = Calls()
        self.series(c, stages=stand_in(calls), force={"readings"}).run()
        # readings redone; its output is the same, so what comes after it is still up to date
        self.assertEqual(sorted(calls.n), [("readings", 1), ("readings", 2)])
        calls = Calls()
        self.series(c, stages=stand_in(calls), from_stage="export").run()
        self.assertEqual(sorted(calls.n), [("export", 1), ("export", 2), ("result", 1), ("result", 2)])

    def test_prep_input_changed_after_the_prep_lane(self):
        self.write_eps(2)
        dic = os.path.join(self.tmp, "dict.json")
        io.open(dic, "w", encoding="utf-8").write("{}")
        calls = Calls()
        stages = stand_in(calls)

        def speak(s, ep, inp):
            calls.add("speak", ep.ep)
            if ep.ep == 1:
                time.sleep(0.3)  # the prep lane has passed episode 2 by now
                with io.open(dic, "w", encoding="utf-8") as f:
                    f.write('{"changed": 1}')
            o = sr.out_path(ep, "speak")
            shutil.copyfile(inp, o)
            return {"script": o}

        stages["speak"] = sr.Stage(speak)
        stages["readings"] = sr.Stage(stages["readings"]._run, lambda s, ep, inp: ({dic: s.hasher.sha(dic)}, {}, ""))
        c = self.config(episodes=2)
        self.assertEqual(self.series(c, stages=stages).run(), 0)
        st2 = self.state(c, 2)["stages"]
        self.assertEqual(calls.get("readings", 2), 2)
        self.assertEqual(st2["readings"]["lane"], "gpu")
        self.assertEqual(st2["result"]["status"], "done")
        # without the prep lane in the run, a stale prep stage blocks the episode
        io.open(dic, "w", encoding="utf-8").write('{"changed": 2}')
        s = self.series(c, stages=stand_in(Calls()) | {"readings": stages["readings"]}, lanes=["gpu", "cpu"])
        s.run()
        self.assertEqual({e.outcome for e in s.eps}, {"blocked"})

    def test_changed_input_redoes_what_it_reaches(self):
        self.write_eps(2)
        c = self.config(episodes=2, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")}, fake={"misread_share": [0.0]})
        self.assertEqual(self.series(c, fake=True).run(), 0)
        before = {e: self.state(c, e) for e in (1, 2)}
        self.assertEqual(before[2]["stages"]["result"]["status"], "done")
        sc = script(2)
        sc["scenes"][0]["lines"][1]["text"] = "変えた台詞です。"
        self.write_ep(2, sc)
        self.assertEqual(self.series(c, fake=True).run(), 0)
        after = {e: self.state(c, e) for e in (1, 2)}
        for name in sr.STAGES:
            self.assertEqual(after[1]["stages"][name].get("t0"), before[1]["stages"][name].get("t0"), name)
        for name in ("fetch", "speak", "build", "export", "result"):
            self.assertNotEqual(after[2]["stages"][name]["t0"], before[2]["stages"][name]["t0"], name)
        self.assertNotEqual(after[2]["stages"]["fetch"]["info"]["sourceSha256"], before[2]["stages"]["fetch"]["info"]["sourceSha256"])
        # only the changed line is synthesized again (the others are in the cache)
        self.assertEqual(after[2]["stages"]["speak"]["info"]["rounds"][0]["synthesized"], 1)

    def test_fake_run_writes_results_and_mp4(self):
        self.write_eps(3)
        c = self.config(episodes=3, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")},
                        fake={"misread_share": 0.5})
        self.assertEqual(self.series(c, fake=True).run(), 0)
        rows = json.load(io.open(os.path.join(c["out_dir"], "results.json"), encoding="utf-8"))
        self.assertTrue(all(r["ok"] for r in rows))
        for e in (1, 2, 3):
            self.assertTrue(os.path.isfile(os.path.join(c["out_dir"], f"ep{e:02d}.mp4")))
            self.assertFalse(os.path.exists(os.path.join(c["work_root"], f"ep{e:02d}", f"ep{e:02d}.export.mp4")))
            st = self.state(c, e)["stages"]
            self.assertEqual(st["voices"]["status"], "skipped")
            self.assertIn("pending", st["voices"]["note"])
            self.assertIn("voices.emotion", st["labels"]["note"])
            self.assertGreaterEqual(len(st["speak"]["info"]["rounds"]), 1)
        md = io.open(os.path.join(c["out_dir"], "status.md"), encoding="utf-8").read()
        self.assertIn("stages skipped", md)

    def test_dry_run_writes_nothing(self):
        self.write_eps(2)
        c = self.config(episodes=2)
        out = io.StringIO()
        s = self.series(c, dry=True, out=out)
        self.assertEqual(sr.dry_run(s), 0)
        self.assertFalse(os.path.exists(c["work_root"]))
        self.assertFalse(os.path.exists(c["out_dir"]))
        self.assertIn("fetch: run", out.getvalue())


class TestGpuWait(Base):
    def test_waits_until_free(self):
        c = self.config(episodes=1)
        seq = iter(["90, 12000", "90, 12000", "2, 600"])
        self.probe.smi_out = lambda: next(seq, "2, 600")
        s = self.series(c, n=1)
        s.wait_gpu(s.eps[0])
        self.assertEqual(self.probe.calls["smi"], 3)

    def test_other_speech_process_makes_it_wait(self):
        c = self.config(episodes=1)
        self.probe.procs = [{"ProcessId": 4242, "CommandLine": "python filmcraft_tts.py --jobs j.json"}]
        s = self.series(c, n=1)
        self.assertIn("4242", s.gpu_busy())
        s.own.add(4242)  # our own child is not someone else's job
        self.assertEqual(s.gpu_busy(), "")

    def test_policy_stop_and_deadline(self):
        self.probe.smi_out = "95, 15000"
        c = self.config(episodes=1, gpu={"policy": "stop"})
        with self.assertRaises(sr.LaneStop):
            self.series(c, n=1).wait_gpu(sr.Episode(self.series(c, n=1), 1))
        c = self.config(episodes=1, gpu={"max_wait_minutes": 0})
        s = self.series(c, n=1)
        with self.assertRaises(sr.LaneStop):
            s.wait_gpu(s.eps[0])
        s = self.series(c, n=1, ignore_gpu=True)
        s.wait_gpu(s.eps[0])  # no wait

    def test_fake_run_waits_for_gpu_when_asked(self):
        self.write_eps(2)
        seq = iter(["90, 12000"] * 3)
        self.probe.smi_out = lambda: next(seq, "1, 500")
        c = self.config(episodes=2, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")},
                        fake={"check_gpu": True})
        self.assertEqual(self.series(c, fake=True).run(), 0)
        self.assertGreater(self.probe.calls["smi"], 3)
        log = io.open(os.path.join(c["work_root"], "ep01", "ep01.log"), encoding="utf-8").read()
        self.assertIn("waiting for the GPU", log)

    def test_a_gpu_that_stays_busy_stops_the_lane_not_the_prep(self):
        self.write_eps(3)
        self.probe.smi_out = "99, 15000"
        c = self.config(episodes=3, gpu={"max_wait_minutes": 0}, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")},
                        fake={"check_gpu": True})
        s = self.series(c, fake=True)
        self.assertEqual(s.run(), 1)
        self.assertIn("gpu lane", s.stop_reason)
        for e in (1, 2, 3):
            self.assertEqual(self.state(c, e)["stages"]["validate"]["status"], "done")
            self.assertEqual(s.eps[e - 1].outcome, "blocked")


class TestDiskWait(Base):
    def test_waits_for_room_then_goes_on(self):
        self.write_eps(2)
        c = self.config(episodes=2)
        n = {"work": 0}
        work = c["work_root"]

        def free(path):
            if os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(self.tmp))) and "out" not in path:
                n["work"] += 1
                return 2 * 2**30 if n["work"] <= 4 else 50 * 2**30  # 2 GB free first: below min_free_gb_work
            return 10**12

        self.probe.free_fn = free
        s = self.series(c, stages=stand_in(Calls()))
        self.assertEqual(s.run(), 0)
        self.assertGreater(n["work"], 4)
        self.assertTrue(any("waiting for room" in e for e in s.events))
        self.assertTrue(os.path.isdir(work))

    def test_no_room_for_long_stops_the_lane(self):
        self.write_eps(2)
        c = self.config(episodes=2, disk={"wait_minutes": 0})
        self.probe.free_fn = lambda path: 1 * 2**30
        calls = Calls()
        s = self.series(c, stages=stand_in(calls))
        self.assertEqual(s.run(), 1)
        self.assertEqual(calls.n, {})
        self.assertIn("free", s.stop_reason)
        self.assertEqual({e.outcome for e in s.eps}, {"blocked"})

    def test_output_room_is_looked_at_before_the_cpu_stages(self):
        self.write_eps(1)
        c = self.config(episodes=1, disk={"wait_minutes": 0})
        out = os.path.normcase(os.path.abspath(c["out_dir"]))
        self.probe.free_fn = lambda path: 1 * 2**30 if os.path.normcase(os.path.abspath(path)).startswith(out) else 10**12
        calls = Calls()
        s = self.series(c, stages=stand_in(calls))
        self.assertEqual(s.run(), 1)
        self.assertEqual(calls.get("speak", 1), 1)
        self.assertEqual(calls.get("build", 1), 0)

    def test_export_scratch_used_when_there_is_room(self):
        self.write_eps(2)
        scratch = os.path.join(self.tmp, "ram")
        c = self.config(episodes=2, export_scratch=scratch, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")})
        self.assertEqual(self.series(c, fake=True).run(), 0)
        self.assertTrue(self.state(c, 1)["stages"]["export"]["info"]["viaScratch"])
        self.assertEqual(os.listdir(scratch), [])
        # no memory: written in the work folder
        self.probe.ram = 1 * 2**30
        c2 = self.config(episodes=2, export_scratch=scratch, work_root=os.path.join(self.tmp, "work2"), out_dir=os.path.join(self.tmp, "out2"),
                         stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")})
        self.assertEqual(self.series(c2, fake=True).run(), 0)
        self.assertFalse(self.state(c2, 1)["stages"]["export"]["info"]["viaScratch"])


class TestPrepStages(Base):
    def test_variants_tool_and_readings_folder(self):
        self.write_eps(1)
        sprites = os.path.join(self.tmp, "sprites")
        os.makedirs(sprites)
        tool = os.path.join(self.tmp, "sv_stand_in.py")
        with io.open(tool, "w", encoding="utf-8") as f:
            f.write("import argparse, json, os, shutil\n"
                    "ap = argparse.ArgumentParser(); ap.add_argument('--in', dest='i'); ap.add_argument('--out'); "
                    "ap.add_argument('--sprites'); ap.add_argument('--report'); ap.add_argument('--paths')\n"
                    "a = ap.parse_args(); s = json.load(open(a.i, encoding='utf-8'))\n"
                    "s['characters']['a']['expressions'] = {'e1': {'image': 'x.png', 'openImage': 'y.png'}, 'e2': {'image': 'z.png'}}\n"
                    "json.dump(s, open(os.path.join(a.out, os.path.basename(a.i)), 'w', encoding='utf-8'))\n"
                    "json.dump({'ok': 1}, open(a.report, 'w'))\n")
        read = os.path.join(self.tmp, "read")
        os.makedirs(read)
        donor = script(1)
        [l for _, l in sr.iter_lines(donor)][1]["reading"] = "てすとのよみ"
        with io.open(os.path.join(read, "eve_ng.ep01.fcscript.json"), "w", encoding="utf-8") as f:
            json.dump(donor, f, ensure_ascii=False)
        c = self.config(episodes=1, variants={"tool": tool}, readings={"source": "auto", "dir": read, "names_and_counters": False},
                        stages={"sounds": {"enabled": False}})
        self.assertEqual(self.series(c, fake=True).run(), 0)
        st = self.state(c, 1)["stages"]
        self.assertEqual(st["variants"]["info"]["how"], "sv_stand_in.py")
        self.assertEqual(st["variants"]["info"]["spritesWithoutMouth"], ["z"])
        self.assertEqual(st["readings"]["info"]["source"], "dir")
        self.assertEqual(st["readings"]["info"]["merged"]["taken"], 1)
        out = json.load(io.open(st["readings"]["script"], encoding="utf-8"))
        self.assertEqual([l for _, l in sr.iter_lines(out)][1]["reading"], "てすとのよみ")
        # a changed reading folder redoes the readings and what comes after
        [l for _, l in sr.iter_lines(donor)][2]["reading"] = "もうひとつ"
        with io.open(os.path.join(read, "eve_ng.ep01.fcscript.json"), "w", encoding="utf-8") as f:
            json.dump(donor, f, ensure_ascii=False)
        self.assertEqual(self.series(c, fake=True).run(), 0)
        st2 = self.state(c, 1)["stages"]
        self.assertEqual(st2["narrator"]["t0"], st["narrator"]["t0"])
        self.assertNotEqual(st2["readings"]["t0"], st["readings"]["t0"])
        self.assertNotEqual(st2["speak"]["t0"], st["speak"]["t0"])
        self.assertEqual(st2["readings"]["info"]["merged"]["taken"], 2)

    def test_two_points_of_view_split_the_narrator(self):
        self.write_ep(1, script(1, povs=("a", "b")))
        c = self.config(episodes=1, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")})
        self.assertEqual(self.series(c, fake=True, lanes=["prep"]).run(), 0)
        st = self.state(c, 1)["stages"]
        self.assertEqual(st["narrator"]["info"]["narrators"], {"narrator_a": "a", "narrator_b": "b"})
        self.assertIn("narrator_a", st["voices"]["note"])


class TestSilentAndSifting(Base):
    def test_nothing_to_say(self):
        say = lambda text, **kw: sr.nothing_to_say(dict({"id": "x", "speaker": "a", "text": text}, **kw))  # noqa: E731
        self.assertTrue(say("…………。"))
        self.assertTrue(say("！？"))
        self.assertTrue(say("――。"))
        self.assertFalse(say("あ……。"))
        self.assertFalse(say("……３？"))
        self.assertFalse(say("……Ｏｋ"))
        self.assertFalse(say("……漢"))
        self.assertFalse(say("…………。", voiceFile="v.wav"))  # a recorded gasp is played
        self.assertFalse(say("…………。", spoken=False))
        self.assertFalse(say("…………。", reading="ええと"))
        self.assertFalse(say("…………。", kind="direction"))

    def test_mark_silent(self):
        sc = {"scenes": [{"id": "s", "lines": [{"id": "a", "speaker": "p", "text": "……。", "sfx": "x.wav", "expression": "e"},
                                                {"id": "b", "speaker": "p", "text": "はい。"}]}]}
        one = copy.deepcopy(sc)
        self.assertEqual(sr.mark_silent(one), ["a"])
        self.assertIs(one["scenes"][0]["lines"][0]["spoken"], False)
        self.assertNotIn("pauseAfter", one["scenes"][0]["lines"][0])
        self.assertNotIn("spoken", one["scenes"][0]["lines"][1])
        two = copy.deepcopy(sc)
        sr.mark_silent(two, captions=True, pause_after=1.2)
        self.assertEqual(two["scenes"][0]["lines"][0]["pauseAfter"], 1.2)
        three = copy.deepcopy(sc)
        sr.mark_silent(three, captions=False)
        self.assertEqual(three["scenes"][0]["lines"][0], {"id": "a", "sfx": "x.wav", "kind": "direction", "pauseAfter": 0.8})

    def test_silent_stage_in_a_run(self):
        sc = script(1)
        sc["scenes"][0]["lines"][1]["text"] = "…………。"
        self.write_ep(1, sc)
        c = self.config(episodes=1, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")})
        self.assertEqual(self.series(c, fake=True).run(), 0)
        st = self.state(c, 1)["stages"]
        self.assertEqual(st["silent"]["info"]["lines"], 1)
        self.assertEqual(st["silent"]["info"]["ids"], ["s0-001"])
        man = json.load(io.open(os.path.join(c["work_root"], "ep01", "tts", "manifest.json"), encoding="utf-8"))
        self.assertNotIn("s0-001", man["lines"])  # never synthesized
        res = json.load(io.open(os.path.join(c["out_dir"], "ep01.result.json"), encoding="utf-8"))
        self.assertEqual(res["silentLines"], 1)

    def test_trim_edges(self):
        self.assertEqual(sr.trim_edges("――そして朝が来た。"), "そして朝が来た。")
        self.assertEqual(sr.trim_edges("……ああ、そうか。"), "ああ、そうか。")
        self.assertEqual(sr.trim_edges("待て――"), "待て")
        self.assertEqual(sr.trim_edges("それは――」"), "それは」")
        self.assertEqual(sr.trim_edges("そうか……。"), "そうか……。")
        self.assertEqual(sr.trim_edges("そうか……。", dots_tail=True), "そうか。")
        self.assertEqual(sr.trim_edges("途中――で切る"), "途中――で切る")
        self.assertEqual(sr.trim_edges("――――"), "――――")
        # a wave dash after a kana or a kanji is a long sound; a range of numbers and a line of nothing else stay
        self.assertEqual(sr.trim_edges("ふぅ〜、見つかったか。", tilde="ー"), "ふぅー、見つかったか。")
        self.assertEqual(sr.trim_edges("なあ〜〜？", tilde="ー"), "なあー？")
        self.assertEqual(sr.trim_edges("そうかー〜！", tilde="ー"), "そうかー！")
        self.assertEqual(sr.trim_edges("｜人捜し《ひとさがし》〜？", tilde="ー"), "｜人捜し《ひとさがし》ー？")
        self.assertEqual(sr.trim_edges("３〜４人だ。", tilde="ー"), "３から４人だ。")
        self.assertEqual(sr.trim_edges("１〜｜１４《じゅうよん》の数字", tilde="ー"), "１から｜１４《じゅうよん》の数字")
        self.assertEqual(sr.trim_edges("｜５《ご》〜６個", tilde="ー"), "｜５《ご》から６個")
        self.assertEqual(sr.trim_edges("ふぅ〜、"), "ふぅ〜、")
        self.assertEqual(sr.trim_edges("〜", tilde="ー"), "〜")
        sc = {"scenes": [{"id": "s", "lines": [{"id": "a", "speaker": "p", "text": "――朝。"},
                                                {"id": "b", "speaker": "p", "text": "――朝。", "voiceFile": "v.wav"},
                                                {"id": "c", "speaker": "p", "text": "――朝日。", "reading": "――｜朝日《あさひ》。"},
                                                {"id": "d", "speaker": "p", "text": "朝。"}]}]}
        self.assertEqual(sr.mark_edges(sc), ["a", "c"])
        lines = sc["scenes"][0]["lines"]
        self.assertEqual((lines[0]["text"], lines[0]["reading"]), ("――朝。", "朝。"))
        self.assertNotIn("reading", lines[1])
        self.assertEqual(lines[2]["reading"], "｜朝日《あさひ》。")
        self.assertNotIn("reading", lines[3])

    def test_sift_report(self):
        names = {"山田太郎": "やまだたろう", "青葉町": "あおばちょう"}
        rep = {"lines": {
            "l1": {"whisper": "", "words": {"郎": "ろう", "田太": "たた", "山田太郎": "やまだたろう", "夕焼け": "ゆうやけ"}},
            "l2": {"whisper": "", "words": {"田太": "たた"}},
            "l3": {"whisper": "", "words": {"夕焼け": "ゆうやけ", "黄昏": "たそがれ"}}}}
        texts = {"l1": "山田太郎は夕焼けを見た", "l2": "田太という字", "l3": "夕焼けと黄昏"}
        out, dropped = sr.sift_report(rep, texts, names, drop={"黄昏"})
        self.assertEqual(out["lines"]["l1"]["words"], {"夕焼け": "ゆうやけ"})
        self.assertEqual(sorted(dropped["l1"]), sorted(["郎", "田太", "山田太郎"]))
        self.assertEqual(out["lines"]["l2"]["words"], {"田太": "たた"})  # no dictionary word in that line
        self.assertEqual(out["lines"]["l3"]["words"], {"夕焼け": "ゆうやけ"})
        self.assertEqual(rep["lines"]["l1"]["words"]["郎"], "ろう")  # the input is not changed

    def test_misheard_names_not_counted(self):
        aliases = {"霧ヶ峰": ["きりがね"]}
        rep = {"lines": {
            "a": {"whisper": "キリガネさんが来た", "words": {"霧ヶ峰": "きりがみね"}},
            "b": {"whisper": "キリガミネさんが来た", "words": {"霧ヶ峰": "きりがみね"}},
            "c": {"whisper": "キリカミさんが来た", "words": {"霧ヶ峰": "きりがみね"}},
            "d": {"whisper": "そらいろ", "words": {"空色": "そらいろ"}}}}
        out, info = sr.sift_check(rep, {}, {}, {"asr_aliases": aliases})
        self.assertEqual(sorted(info["aliased"]), ["a", "b"])
        self.assertEqual(sorted(info["left"]), ["c", "d"])  # an unknown form is still a misread; no alias for 空色
        self.assertNotIn("霧ヶ峰", out["lines"]["a"]["words"])

    def test_suggest_asr_aliases(self):
        words = {"霧ヶ峰": {"reading": "きりがみね", "confidence": "高", "evidence": [
                    {"ok": True, "whisper": "キリガネです", "line": "x1", "text": "霧ヶ峰です。", "heard": "きりがみね"},
                    {"ok": True, "whisper": "霧ヶ峰です", "line": "x2"},
                    {"ok": False, "whisper": "なにか", "line": "x3"}]},
                 "空色": {"reading": "そらいろ", "evidence": [{"ok": True, "whisper": "そらいろの", "line": "y"}]}}
        sug = sr.suggest_asr_aliases(words)
        self.assertEqual(list(sug), ["霧ヶ峰"])
        self.assertEqual(sug["霧ヶ峰"]["n"], 1)
        self.assertEqual(sug["霧ヶ峰"]["samples"][0]["whisperKana"], "きりがね")  # the line's "です" cut off
        d = os.path.join(self.tmp, "dict.json")
        io.open(d, "w", encoding="utf-8").write(json.dumps({"words": words}, ensure_ascii=False))
        cfg = os.path.join(self.tmp, "cfg.json")
        io.open(cfg, "w", encoding="utf-8").write(json.dumps({"readings": {"dict": d}}))
        out = os.path.join(self.tmp, "sug.json")
        self.assertEqual(sr.main(["--config", cfg, "--suggest-asr-aliases", out]), 0)
        self.assertEqual(json.load(io.open(out, encoding="utf-8"))["words"], 1)
        self.assertEqual(sr.main(["--config", cfg, "--suggest-asr-aliases", os.path.join(sr.REPO, "x.json")]), 2)

    def test_dictionary_names(self):
        words = {"山田太郎": {"reading": "ヤマダタロウ", "confidence": "高"}, "青葉町": {"reading": "あおば", "confidence": "低"},
                 "空色": {"reading": "そらいろ", "confidence": "中", "decision": "-"}, "ABC": {"reading": "えーびーしー", "confidence": "高"}}
        got = sr.dictionary_names(words, {"青葉町": "あおばちょう", "山田太郎": "-"})
        self.assertEqual(got, {"青葉町": "あおばちょう"})
        self.assertEqual(sr.dictionary_names(words), {"山田太郎": "やまだたろう"})

    def test_changed_lines_sub_script_and_merge(self):
        a = script(1)
        b = copy.deepcopy(a)
        lines = [l for _, l in sr.iter_lines(b)]
        lines[1]["reading"] = "よみ"
        lines[2]["text"] = "変わった。"
        self.assertEqual(sr.changed_lines(a, b), {lines[1]["id"], lines[2]["id"]})
        self.assertEqual(sr.changed_lines(a, b, [lines[4]["id"], "nope"]), {lines[1]["id"], lines[2]["id"], lines[4]["id"]})
        sub = sr.sub_script(b, {lines[2]["id"]})
        self.assertEqual([l["id"] for _, l in sr.iter_lines(sub)], [lines[2]["id"]])
        self.assertEqual(sub["characters"], b["characters"])
        full = {"lines": {"x": {"words": {"語": "ご"}}, "y": {"words": {}}, "z": {"words": {"字": "じ"}}}}
        got = sr.merge_reports(full, {"lines": {"x": {"words": {}}}}, {"x", "z"})
        self.assertEqual(got["lines"], {"x": {"words": {}}, "y": {"words": {}}})

    def test_fix_rounds_check_only_the_changed_lines(self):
        self.write_ep(1, script(1, n=40))
        for mode, expect_all in (("changed", False), ("all", True)):
            with self.subTest(mode=mode):
                c = self.config(episodes=1, work_root=os.path.join(self.tmp, f"w-{mode}"), out_dir=os.path.join(self.tmp, f"o-{mode}"),
                                check_fix_rounds=mode, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")},
                                fake={"misread_share": [0.3, 0.1, 0.0]})
                self.assertEqual(self.series(c, fake=True).run(), 0)
                rounds = self.state(c, 1)["stages"]["speak"]["info"]["rounds"]
                self.assertGreaterEqual(len(rounds), 2)
                total = rounds[0]["synthesized"]
                if expect_all:
                    self.assertIsNone(rounds[1]["checkedLines"])
                else:
                    self.assertEqual(rounds[1]["checkedLines"], rounds[1]["synthesized"])
                    self.assertLess(rounds[1]["checkedLines"], total)
                    # the report of all lines still holds every line checked in the first pass
                    full = json.load(io.open(rounds[1]["check"], encoding="utf-8"))
                    first = json.load(io.open(rounds[0]["check"], encoding="utf-8"))
                    self.assertTrue(set(first["lines"]) <= set(full["lines"]) | set())
                    self.assertLessEqual(rounds[1]["real"], rounds[0]["real"])

    def test_overlap_checks_beside_the_next_synthesis(self):
        for e in (1, 2, 3):
            self.write_ep(e, script(e, n=20))
        c = self.config(episodes=3, overlap={"enabled": True}, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")},
                        fake={"misread_share": [0.3, 0.0], "synth_seconds_per_line": 0.01, "check_seconds_per_pass": 0.4})
        s = self.series(c, fake=True)
        self.assertTrue(s.overlap)
        self.assertEqual(s.run(), 0)
        r = {e: self.state(c, e)["stages"]["speak"]["info"]["rounds"] for e in (1, 2, 3)}
        for e in (1, 2, 3):
            self.assertEqual(self.state(c, e)["stages"]["result"]["status"], "done")
            self.assertEqual(len(r[e]), 2)
        # the check of episode 1 runs while episode 2 is synthesized
        self.assertLess(r[2][0]["synthT0"], r[1][0]["checkT1"])
        # one synthesis at a time on the GPU lane, one check at a time on the check lane
        synths = sorted((x["synthT0"], x["synthT0"] + x["synthSeconds"]) for e in r for x in r[e])
        checks = sorted((x["checkT0"], x["checkT1"]) for e in r for x in r[e])
        self.assertEqual(overlap([(a, b - 0.1) for a, b in synths]), 1)  # synthSeconds is rounded to 0.1 s
        self.assertEqual(overlap([(a, b - 0.01) for a, b in checks]), 1)
        # a fix synthesis comes after its own check
        for e in r:
            self.assertGreaterEqual(r[e][1]["synthT0"], r[e][0]["checkT1"] - 0.01)
        status = json.load(io.open(os.path.join(c["out_dir"], "status.json"), encoding="utf-8"))
        self.assertIn("check", status["lanes"])

    def test_overlap_resumes_and_fails_alone(self):
        self.write_eps(3)
        c = self.config(episodes=3, overlap={"enabled": True}, stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")},
                        fake={"misread_share": [0.2, 0.0], "fail_episodes": [2]})
        self.assertEqual(self.series(c, fake=True).run(), 1)  # episode 2 fails at build, the others go on
        self.assertEqual(self.state(c, 3)["stages"]["result"]["status"], "done")
        before = self.state(c, 1)["stages"]["speak"]["t0"]
        c2 = sr.merge(c, {"fake": {"fail_episodes": []}})
        self.assertEqual(self.series(c2, fake=True).run(), 0)
        self.assertEqual(self.state(c, 1)["stages"]["speak"]["t0"], before)  # done speaking is not redone

    def test_own_process_tree_is_not_someone_else(self):
        c = self.config(episodes=1)
        s = self.series(c, n=1)
        s.own.add(100)
        self.probe.procs = [{"ProcessId": 100, "ParentProcessId": os.getpid(), "CommandLine": "cli.exe exec script.synthesize {}"},
                            {"ProcessId": 101, "ParentProcessId": 100, "CommandLine": "python filmcraft_tts.py --jobs j"},
                            {"ProcessId": 102, "ParentProcessId": 101, "CommandLine": "python filmcraft_tts.py --worker"},
                            {"ProcessId": 200, "ParentProcessId": 1, "CommandLine": "python other.py"}]
        self.assertEqual(s.gpu_busy(), "")
        self.probe.procs.append({"ProcessId": 300, "ParentProcessId": 1, "CommandLine": "python tts_readings.py check --script x"})
        self.assertIn("300", s.gpu_busy())
        # while our own job runs, the GPU's load is ours
        self.probe.smi_out = "95, 14000"
        self.probe.procs.pop()
        s.gpu_jobs = 1
        self.assertEqual(s.gpu_busy(), "")
        s.gpu_jobs = 0
        self.assertIn("in use", s.gpu_busy())

    def test_tts_wrapper_and_oom(self):
        c = self.config(episodes=1, overlap={"enabled": True, "synth_vram_gb": 10.5}, batch=8)
        s = self.series(c, n=1)
        self.assertEqual(s.synth_vram_cap(), 10.5)
        w = s.tts_wrapper()
        self.assertEqual(os.path.basename(w), "filmcraft_tts.py")  # the CLI's cache keys hold the file name
        compile(io.open(w, encoding="utf-8").read(), w, "exec")
        self.assertEqual(self.series(self.config(episodes=1, overlap={"enabled": True}, batch=1), n=1).synth_vram_cap(), 0.0)
        self.assertEqual(self.series(self.config(episodes=1, batch=8), n=1).synth_vram_cap(), 0.0)
        out = os.path.join(self.tmp, "synth.json")
        io.open(out, "w").write("{}")
        io.open(out + ".err", "w").write("2 batch(es) split and retried (2 out of memory)")
        ep = s.eps[0]
        os.makedirs(ep.work, exist_ok=True)
        s.note_oom(ep, out)
        self.assertTrue(s.overlap_hold)

    def test_put_ruby_and_fixed(self):
        self.assertEqual(sr.put_ruby("立ち｜尽く《ことごとく》している", "立ち尽くして", "たちつくして"), "｜立ち尽くして《たちつくして》いる")
        self.assertEqual(sr.put_ruby("家に｜帰す《きす》ほう", "帰す", "かえす"), "家に｜帰す《かえす》ほう")
        self.assertEqual(sr.put_ruby("｜山田《やまだ》は腕の立つ男", "立つ", "たつ", "腕の"), "｜山田《やまだ》は腕の｜立つ《たつ》男")
        self.assertEqual(sr.put_ruby("急｜勾配《こうばい》の坂", "急勾配", "きゅうこうばい"), "｜急勾配《きゅうこうばい》の坂")
        self.assertEqual(sr.put_ruby("｜青空《あおぞら》", "空色", "そらいろ"), None)
        self.assertEqual(sr.ruby_base("｜青空《あおぞら》の下"), "青空の下")
        sc = {"scenes": [{"id": "s", "lines": [{"id": "a", "speaker": "p", "text": "家に帰すほう", "reading": "家に｜帰す《きす》ほう"},
                                                {"id": "b", "speaker": "p", "text": "雨が降り出す"},
                                                {"id": "c", "speaker": "p", "text": "雨", "voiceFile": "v.wav"}]}]}
        st = sr.apply_fixed(sc, {"a": [["帰す", "かえす"]], "b": [["降り", "ふり"], ["晴れ", "はれ"]], "c": [["雨", "あめ"]]})
        lines = sc["scenes"][0]["lines"]
        self.assertEqual(lines[0]["reading"], "家に｜帰す《かえす》ほう")
        self.assertEqual(lines[1]["reading"], "雨が｜降り《ふり》出す")
        self.assertEqual(st["missing"], ["b/晴れ"])
        self.assertNotIn("reading", lines[2])  # a recorded line is not touched

    def test_ruby_fragments_and_fixed_words_are_not_misreads(self):
        rep = {"lines": {"x": {"whisper": "", "words": {"まん円": "まんまる", "財布": "さいふ"}},
                         "y": {"whisper": "", "words": {"帰す": "きす", "危険": "きけん"}}}}
        texts = {"x": "３０００万円の財布\n｜３０００万《さんぜんまん》円の財布", "y": "帰すのは危険だ"}
        out, info = sr.sift_check(rep, texts, {}, {}, protected={"y": ["帰す"]})
        self.assertEqual(info["left"], {"x": {"財布": "さいふ"}, "y": {"危険": "きけん"}})
        self.assertEqual(info["sifted"], {"x": ["まん円"]})
        self.assertEqual(info["protected"], {"y": ["帰す"]})

    def test_reading_verdicts(self):
        v = sr.reading_verdict
        # the first run's mistakes: none of them would be written now
        self.assertFalse(v("無人", "ぶにん", "研究室は無人で", "むじん", "ぶにん", "むじん")["take"])
        self.assertFalse(v("降り", "ぶり", "16階で降り", "おり", "おり", "おり")["take"])
        self.assertFalse(v("帰す", "きす", "ひとりで返す方が", "きす", "きす", "かえす", [("返す", "かえす")])["take"])
        self.assertFalse(v("弾か", "ひか", "はかれたように", "たまか", "ひか", "はか")["take"])
        self.assertFalse(v("吐かせ", "ぬかせ", "全部履かせて", "ぬかせ", "ぬかせ", "はかせ", [("履かせ", "はかせ")])["take"])
        # a word with okurigana the voice misread is still fixed (the recogniser wrote no real word for it)
        self.assertTrue(v("訊き", "きき", "なにもくさいきたい", "きき", "きき", "くさいき", [])["take"])
        self.assertTrue(v("訊き", "きき", "なにも聞きたい", "きき", "きき", "きき", [("聞き", "きき")])["take"])
        # a real misread is still fixed
        self.assertTrue(v("外科医", "げかい", "脳神経外が勤めている", "げかい", "げかい", "げ")["take"])
        self.assertTrue(v("閏年", "うるうどし", "半年を除けば", "うるうどし", "うるうどし", "はんとし")["take"])
        # with a stand-in for OpenJTalk
        table = {"帰す": "きす", "ひとりで": "ひとりで", "ほう": "ほう", "ひとりで返す方": "ひとりでかえすほう", "返す": "かえす"}

        def kana(t):
            return table.get(t, "")

        def morphs(t):
            return [("ひとりで", "ひとりで"), ("帰す", "きす"), ("ほう", "ほう")] if t == "ひとりで帰すほう" else [(t, kana(t))]

        got = sr.context_verdicts_with([{"id": "a", "text": "ひとりで帰すほう", "word": "帰す", "expected": "きす", "whisper": "ひとりで返す方"}], kana, morphs)
        self.assertFalse(got[0]["take"])
        self.assertIn("okurigana", got[0]["why"])
        self.assertEqual(sr.heard_span("あいうえお", 1, 3, "あかきえお"), "かき")

    def test_a_remade_speak_carries_the_last_readings_over(self):
        self.write_ep(1, script(1, n=30))
        c = self.config(episodes=1, stages={s: {"enabled": False} for s in ("sounds", "variants")},
                        fake={"misread_share": [0.3, 0.0]}, readings={"source": "burst", "names_and_counters": False})
        self.assertEqual(self.series(c, fake=True).run(), 0)
        first = self.state(c, 1)["stages"]["speak"]
        self.assertGreater(first["info"]["rounds"][1]["synthesized"], 0)  # a fix round wrote readings
        # a line fixed by hand: only that line is synthesized and checked again, the fix rounds' readings stay
        fixed = os.path.join(self.tmp, "fixed.json")
        io.open(fixed, "w", encoding="utf-8").write(json.dumps({"lines": {"s0-001": {"episode": 1, "patches": [["テスト", "てすと"]]}}}, ensure_ascii=False))
        c2 = sr.merge(c, {"readings": {"fixed": fixed}})
        self.assertEqual(self.series(c2, fake=True).run(), 0)
        st = self.state(c, 1)["stages"]
        r = st["speak"]["info"]["rounds"]
        self.assertTrue(r[0]["carried"])
        self.assertEqual(r[0]["synthesized"], 1)
        self.assertEqual(r[0]["checkedLines"], 1)
        final = json.load(io.open(st["speak"]["script"], encoding="utf-8"))
        lines = {l["id"]: l for _, l in sr.iter_lines(final)}
        self.assertTrue(lines["s0-001"]["reading"].startswith("｜テスト《てすと》"))
        before = json.load(io.open(first["script"], encoding="utf-8"))
        for _, l in sr.iter_lines(before):
            if l["id"] != "s0-001" and l.get("reading"):
                self.assertEqual(lines[l["id"]].get("reading"), l["reading"])

    def test_carry_over_from_the_last_progress_when_the_record_was_lost(self):
        self.write_ep(1, script(1, n=20))
        c = self.config(episodes=1, stages={s: {"enabled": False} for s in ("sounds", "variants")},
                        fake={"misread_share": [0.3, 0.0]}, readings={"source": "burst", "names_and_counters": False})
        self.assertEqual(self.series(c, fake=True).run(), 0)
        p = os.path.join(c["work_root"], "ep01", "ep01.state.json")
        st = json.load(io.open(p, encoding="utf-8"))
        st["stages"]["speak"] = {"status": "stopped", "error": "STOP"}  # what a stopped run left behind
        io.open(p, "w", encoding="utf-8").write(json.dumps(st, ensure_ascii=False))
        fixed = os.path.join(self.tmp, "fixed.json")
        io.open(fixed, "w", encoding="utf-8").write(json.dumps({"lines": {"s0-002": {"episode": 1, "patches": [["テスト", "てすと"]]}}}, ensure_ascii=False))
        self.assertEqual(self.series(sr.merge(c, {"readings": {"fixed": fixed}}), fake=True).run(), 0)
        r = self.state(c, 1)["stages"]["speak"]["info"]["rounds"]
        self.assertTrue(r[0]["carried"])
        self.assertEqual(r[0]["synthesized"], 1)

    def test_fixed_reading_keeps_a_rewritten_wave_dash(self):
        sc = {"scenes": [{"id": "s", "lines": [{"id": "a", "kind": "dialogue", "speaker": "x", "text": "嫌〜な予感。", "reading": "嫌ーな予感。"},
                                               {"id": "b", "kind": "dialogue", "speaker": "x", "text": "――角を折れた。", "reading": "かどをおれた。"}]}]}
        st = sr.apply_fixed(sc, {"a": [["嫌", "イヤ"]], "b": [["角", "かど"]]})
        self.assertEqual(st["missing"], [])
        self.assertEqual(sc["scenes"][0]["lines"][0]["reading"], "｜嫌《イヤ》ーな予感。")
        self.assertEqual(sc["scenes"][0]["lines"][1]["reading"], "――｜角《かど》を折れた。")  # written out in kana: from the text

    def test_reading_extends(self):
        ext = sr.reading_extends
        self.assertTrue(ext("｜珍しい《めずらしい》な。", "珍しいな。"))
        self.assertTrue(ext("ひと｜捜し《さがし》ー？", "ひと｜捜し《さがし》ー？"))
        self.assertFalse(ext("ふぅ〜、見つかったか。", "ふぅー、見つかったか。"))  # the wave dash is written as a long sound now
        self.assertFalse(ext("――そして｜朝《あさ》が来た。", "そして朝が来た。"))  # an edge trimmed now
        self.assertFalse(ext("｜眼鏡《めがね》越しに", "｜眼鏡《がんきょう》越しに"))  # the dictionary reads it otherwise now
        self.assertFalse(ext("双｜眼鏡《めがね》", "｜双眼鏡《そうがんきょう》"))
        self.assertTrue(ext("双｜眼鏡《めがね》", "｜双眼鏡《そうがんきょう》", loose=True))  # a line fixed by hand

    def test_rounds_stop(self):
        stop = sr.rounds_should_stop
        self.assertFalse(stop([], 2))
        self.assertTrue(stop([{"flagged": 9, "real": 0}], 2))
        self.assertFalse(stop([{"real": 55}], 2))
        self.assertFalse(stop([{"real": 55}, {"real": 10}], 2))
        self.assertTrue(stop([{"real": 55}, {"real": 10}, {"real": 3}], 2))  # fix rounds used up
        self.assertTrue(stop([{"real": 10}, {"real": 10}], 2))  # no fewer than before
        self.assertTrue(stop([{"real": 10}, {"real": 12}], 5))
        self.assertTrue(stop([{"real": 4}], 0))

    def test_fix_rounds_end_when_the_checks_stop_improving(self):
        self.write_ep(1, script(1, n=40))
        for shares, passes in (([0.3, 0.3, 0.3], 2), ([0.3, 0.1, 0.05], 3), ([0.3, 0.0], 2)):
            with self.subTest(shares=shares):
                c = self.config(episodes=1, work_root=os.path.join(self.tmp, f"w{passes}{shares[1]}"), out_dir=os.path.join(self.tmp, f"o{passes}{shares[1]}"),
                                stages={s: {"enabled": False} for s in ("sounds", "variants", "readings")}, fake={"misread_share": shares})
                self.assertEqual(self.series(c, fake=True).run(), 0)
                sp = self.state(c, 1)["stages"]["speak"]["info"]
                self.assertEqual(len(sp["rounds"]), passes)
                res = json.load(io.open(os.path.join(c["out_dir"], "ep01.result.json"), encoding="utf-8"))
                self.assertEqual(len(res["misreadsLeft"]), sp["rounds"][-1]["real"])
                if passes > 1:
                    self.assertGreater(sp["rounds"][1]["synthesized"], 0)  # the sifted words were written: lines changed


class TestSafety(Base):
    def test_stale_cli_refused(self):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(repo, "crates"))
        cli = os.path.join(self.tmp, "cli.exe")
        open(cli, "w").close()
        src = os.path.join(repo, "crates", "x.rs")
        open(src, "w").close()
        os.utime(cli, (time.time() - 100, time.time() - 100))
        c = self.config(episodes=1, cli=cli, cli_repo=repo, cli_sources=["crates/x.rs"])
        s = self.series(c, n=1, allow_stale_cli=False)
        self.assertIn("before crates/x.rs changed", s.check_cli())
        self.write_eps(1)
        self.assertEqual(s.run(), 2)
        os.utime(cli, None)
        os.utime(src, (time.time() - 100, time.time() - 100))
        self.assertEqual(self.series(c, n=1).check_cli(), "")

    def test_batch_needs_a_synthesizer_that_knows_it(self):
        old = os.path.join(self.tmp, "old_tts.py")
        new = os.path.join(self.tmp, "new_tts.py")
        io.open(old, "w", encoding="utf-8").write("ap.add_argument('--jobs')\n")
        io.open(new, "w", encoding="utf-8").write('ap.add_argument("--batch", type=int)\n')
        self.assertIn("does not know --batch", self.series(self.config(tts_script=old, batch=8), n=1).check_tts())
        self.assertEqual(self.series(self.config(tts_script=new, batch=8), n=1).check_tts(), "")
        self.assertEqual(self.series(self.config(tts_script=old, batch=1), n=1).check_tts(), "")

    def test_main_fake_folders_and_bad_arguments(self):
        self.assertEqual(sr.main(["--only", "x"]), 2)
        self.assertEqual(sr.main(["--lanes", "nope"]), 2)
        self.assertEqual(sr.main(["--force", "nope"]), 2)
        p = os.path.join(self.tmp, "cfg.json")
        self.assertEqual(sr.main(["--write-config", p]), 0)
        self.assertEqual(json.load(io.open(p, encoding="utf-8"))["batch"], 8)


if __name__ == "__main__":
    unittest.main()
