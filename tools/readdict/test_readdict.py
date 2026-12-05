import json
import os
import tempfile
import unittest

import readdict as rd


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "dict")

    def tearDown(self):
        self.tmp.cleanup()

    def flat(self, data):
        p = os.path.join(self.tmp.name, "flat.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return p

    def test_import_version_and_changelog(self):
        p = self.flat({"孔": "こう", "茜": "あかね"})
        self.assertEqual(rd.main(["--root", self.root, "import-flat", "--in", p, "--work", "w"]), 0)
        self.assertEqual(rd.load(self.root, "w")["version"], 1)
        # a second import adds nothing and bumps the version again
        self.assertEqual(rd.main(["--root", self.root, "import-flat", "--in", p, "--work", "w"]), 0)
        self.assertEqual(rd.load(self.root, "w")["version"], 2)
        self.assertEqual(len(rd.load(self.root, "w")["entries"]), 2)
        with open(os.path.join(self.root, "CHANGELOG.jsonl"), encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 2)

    def test_lookup_context_and_order(self):
        d = {"schema": 1, "version": 0, "entries": [
            {"surface": "母", "reading": "はは", "kind": "多音字", "context": "前:代理", "source": "聞き直し",
             "confidence": "mid", "status": "仮", "work": "", "note": ""}]}
        rd.save(self.root, "", d, "t")
        self.assertEqual(len(rd.lookup(self.root, "", "代理母")), 1)
        self.assertEqual(len(rd.lookup(self.root, "", "母さん")), 0)

    def test_bad_input_exits_2(self):
        p = self.flat(["not", "a", "dict"])
        self.assertEqual(rd.main(["--root", self.root, "import-flat", "--in", p]), 2)
        self.assertEqual(rd.main(["--root", self.root, "import-flat", "--in", p + ".missing"]), 2)
        self.assertEqual(rd.main(["--root", self.root, "stats", "--work", "../x"]), 2)

    def test_conflict_detected(self):
        e = {"surface": "a", "reading": "x", "kind": "名前", "context": "", "source": "聞き直し",
             "confidence": "low", "status": "仮", "work": "", "note": ""}
        d = {"schema": 1, "version": 0, "entries": [e, {**e, "reading": "y"}]}
        self.assertTrue(rd.validate(d))
        with self.assertRaises(rd.DictError):
            rd.save(self.root, "", d, "t")

    def test_corrections(self):
        p = self.flat({"孔": "こう", "茜": "あかね"})
        rd.main(["--root", self.root, "import-flat", "--in", p, "--status", "仮"])
        tsv = os.path.join(self.tmp.name, "c.tsv")
        with open(tsv, "w", encoding="utf-8") as f:
            f.write("表記\t条件\t読み\t操作\n孔\t\tこん\t修正\n茜\t\t\t確定\n新語\t\tしんご\t修正\n孔雀\t\t\t削除\n")
        self.assertEqual(rd.main(["--root", self.root, "apply-corrections", "--in", tsv]), 0)
        es = {e["surface"]: e for e in rd.load(self.root)["entries"]}
        self.assertEqual((es["孔"]["reading"], es["孔"]["status"]), ("こん", "確定"))
        self.assertEqual(es["茜"]["status"], "確定")
        self.assertEqual(es["新語"]["reading"], "しんご")
        self.assertEqual(rd.main(["--root", self.root, "apply-corrections", "--in", tsv + ".none"]), 2)

    def test_export_flat_only_confirmed(self):
        p = self.flat({"孔": "こう"})
        rd.main(["--root", self.root, "import-flat", "--in", p, "--work", "w", "--status", "仮"])
        out = os.path.join(self.tmp.name, "out.json")
        rd.main(["--root", self.root, "export-flat", "--work", "w", "--out", out])
        with open(out, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {})


if __name__ == "__main__":
    unittest.main()
