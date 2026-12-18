"""Run history keeps completed runs and sizing history across filesystem encodings."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, history, record  # noqa: E402

C_LOCALE = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}

_C_LOCALE_PROBE = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from agentkit import config, history, record

config.HOME = Path(sys.argv[2])
config.RUNS = config.HOME / "runs"
mode, parent = sys.argv[3], sys.argv[4]
entry = next(os.scandir(parent))
repo = entry.path
assert sys.getfilesystemencoding() == "ascii", sys.getfilesystemencoding()
assert "\\udcc3\\udca9" in entry.name, ascii(entry.name)
if mode == "record":
    run_dir = config.RUNS / "c-run"
    run_dir.mkdir(parents=True)
    record.save_state(run_dir, {"run_id": "c-run", "repo": repo, "state": "pass"})
    saved = record.read_state(run_dir)
    assert os.fsencode(saved["repo"]) == os.fsencode(repo)
    history.start_run("c-run", repo=repo, started_at=10)
    history.update_run("c-run", repo=repo, task_words=450)
    history.finish_run("c-run", repo=repo, final_state="pass", verdict="PASS",
                       rounds_used=3, finished_at=20, rules_bytes=88)
    row = history.get("c-run")
    out = {"repo": row["repo"], "final_state": row["final_state"], "verdict": row["verdict"],
           "rounds_used": row["rounds_used"], "task_words": row["task_words"],
           "rules_bytes": row["rules_bytes"], "size": history.size_summary(repo),
           "rules": history.rules_size(repo)}
else:
    out = {"c_size": history.size_summary(repo), "c_rules": history.rules_size(repo),
           "u_size": history.size_summary("acme-caf\\u00e9"),
           "u_rules": history.rules_size("acme-caf\\u00e9")}
print(json.dumps(out, ensure_ascii=True))
"""


class DeliveryReceiptNames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="agentkit-receipt-names-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / ".agentkit"
        self.home.mkdir()
        for attr, value in (("HOME", self.home), ("RUNS", self.home / "runs")):
            patcher = patch.object(config, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(history._OPEN.clear)

    def make_dir(self, *parts):
        raw = os.path.join(os.fsencode(self.root), *parts)
        os.makedirs(raw, exist_ok=True)
        return raw, os.fsdecode(raw)

    def save_record(self, run_id, repo_path):
        run_dir = config.RUNS / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        record.save_state(run_dir, {"run_id": run_id, "repo": repo_path, "state": "pass"})
        return record.read_state(run_dir)

    def test_undecodable_folder_keeps_run_result_and_stays_separate_from_replacement_character(self):
        bad_raw, bad_path = self.make_dir(b"acme-caf\xe9")
        _, fffd_path = self.make_dir("acme-caf\ufffd".encode("utf-8"))

        saved = self.save_record("bad", bad_path)
        self.assertEqual(saved["repo"], bad_path)
        self.assertEqual(os.fsencode(saved["repo"]), bad_raw)

        history.start_run("bad", repo=bad_path, started_at=10)
        history.update_run("bad", repo=bad_path, task_words=450)
        history.finish_run("bad", repo=bad_path, final_state="pass", verdict="PASS",
                           rounds_used=2, finished_at=20, rules_bytes=123)
        bad_row = history.get("bad")
        self.assertEqual(
            (bad_row["repo"], bad_row["final_state"], bad_row["verdict"],
             bad_row["rounds_used"], bad_row["task_words"], bad_row["rules_bytes"]),
            (None, "pass", "PASS", 2, 450, 123))

        # Landing and red-test queries take labels directly and must not match unknown-repo rows.
        checked = (config.RUNS / "bad", 1, "landing", "a" * 40)
        with history.check(checked, "suite", 12) as outcome:
            outcome["exit"] = 1
        history.test_reds(checked, {"1/1": ["tests/test_acme.py"]}, [])
        bad_label = Path(bad_path).name
        self.assertEqual(history.test_audit(bad_label), ({}, None, 0))
        self.assertFalse(history.has_landing_check(bad_label))
        self.assertEqual(history.landing_checks(bad_label), [])

        history.start_run("fffd", repo=fffd_path, started_at=10)
        history.update_run("fffd", repo=fffd_path, task_words=500)
        history.finish_run("fffd", repo=fffd_path, final_state="pass", verdict="PASS",
                           rounds_used=4, finished_at=25, rules_bytes=77)
        fffd_row = history.get("fffd")
        self.assertEqual(
            (fffd_row["repo"], fffd_row["final_state"], fffd_row["verdict"],
             fffd_row["rounds_used"], fffd_row["task_words"], fffd_row["rules_bytes"]),
            ("acme-caf\ufffd", "pass", "PASS", 4, 500, 77))

        self.assertIsNone(history.size_summary(bad_path))
        self.assertIsNone(history.rules_size(bad_path))
        self.assertEqual(history.size_summary(fffd_path), (4, 4, None))
        self.assertEqual(history.rules_size(fffd_path), 77)
        self.assertEqual(history.finished_repos(), ["acme-caf\ufffd"])

        # Lone non-surrogateescape surrogate also gets the unknown key and matches no summary.
        history.start_run("surr", repo="/tmp/acme-\ud800", started_at=10)
        history.finish_run("surr", repo="/tmp/acme-\ud800", final_state="pass", verdict="PASS",
                           rounds_used=6, finished_at=30, rules_bytes=11)
        self.assertIsNone(history.get("surr")["repo"])
        self.assertIsNone(history.size_summary("/tmp/acme-\ud800"))
        self.assertIsNone(history.rules_size("/tmp/acme-\ud800"))

    def test_utf8_folder_across_locales_reaches_the_same_size_and_rules_summary(self):
        box = self.root / "utf8-box"
        box.mkdir()
        raw = os.path.join(os.fsencode(box), b"acme-caf\xc3\xa9")
        os.mkdir(raw)

        def run_c_locale(mode):
            proc = subprocess.run(
                [sys.executable, "-B", "-c", _C_LOCALE_PROBE, str(REPO), str(self.home),
                 mode, str(box)],
                env={**os.environ, **C_LOCALE}, capture_output=True, text=True, check=True)
            return json.loads(proc.stdout)

        recorded = run_c_locale("record")
        self.assertEqual(recorded, {
            "repo": "acme-caf\u00e9", "final_state": "pass", "verdict": "PASS",
            "rounds_used": 3, "task_words": 450, "rules_bytes": 88,
            "size": [3, 3, None], "rules": 88})

        utf8_path = f"{box}/acme-caf\u00e9"
        self.assertEqual(history.size_summary(utf8_path), (3, 3, None))
        self.assertEqual(history.rules_size(utf8_path), 88)

        history.start_run("utf8-run", repo=utf8_path, started_at=25)
        history.update_run("utf8-run", repo=utf8_path, task_points=5)
        history.finish_run("utf8-run", repo=utf8_path, final_state="pass", verdict="PASS",
                           rounds_used=1, finished_at=30, rules_bytes=99)
        self.assertEqual(history.size_summary(utf8_path), (2, 3, 1))
        self.assertEqual(history.rules_size(utf8_path), 99)

        queried = run_c_locale("query")
        self.assertEqual(queried, {
            "c_size": [2, 3, 1], "c_rules": 99,
            "u_size": [2, 3, 1], "u_rules": 99})

    def test_valid_unicode_root_decomposed_and_bad_parent_bytes_are_preserved(self):
        # Decomposed (NFD) and precomposed (NFC) folders stay distinct verbatim.
        _, nfd_path = self.make_dir(b"cafe\xcc\x81")
        _, nfc_path = self.make_dir(b"caf\xc3\xa9")
        nfd_surrogate = f"{self.root}/" + b"cafe\xcc\x81".decode("ascii", "surrogateescape")

        history.start_run("nfd", repo=nfd_path, started_at=10)
        history.finish_run("nfd", repo=nfd_path, final_state="pass", verdict="PASS",
                           rounds_used=2, finished_at=20, rules_bytes=40)
        history.start_run("nfc", repo=nfc_path, started_at=10)
        history.finish_run("nfc", repo=nfc_path, final_state="pass", verdict="PASS",
                           rounds_used=5, finished_at=20, rules_bytes=50)
        self.assertEqual(history.get("nfd")["repo"], "cafe\u0301")
        self.assertEqual(history.get("nfc")["repo"], "caf\u00e9")
        self.assertEqual(history.size_summary(nfd_path), (2, None, None))
        self.assertEqual(history.size_summary(nfd_surrogate), (2, None, None))
        self.assertEqual(history.rules_size(nfd_surrogate), 40)
        self.assertEqual(history.size_summary(nfc_path), (5, None, None))
        self.assertEqual(history.rules_size(nfc_path), 50)

        # Filesystem root keeps its existing empty folder key, separate from unknown (None).
        _, bad_path = self.make_dir(b"acme-\xe9")
        history.start_run("bad", repo=bad_path, started_at=10)
        history.finish_run("bad", repo=bad_path, final_state="pass", verdict="PASS",
                           rounds_used=9, finished_at=20, rules_bytes=99)
        history.start_run("root", repo="/", started_at=10)
        history.update_run("root", repo="/", task_words=450)
        history.finish_run("root", repo="/", final_state="pass", verdict="PASS",
                           rounds_used=2, finished_at=20, rules_bytes=55)
        self.assertEqual(history.get("root")["repo"], "")
        self.assertEqual(history.size_summary("/"), (2, 2, None))
        self.assertEqual(history.rules_size("/"), 55)
        self.assertEqual(history.size_summary(""), (2, 2, None))
        self.assertEqual(history.rules_size(""), 55)

        # Bad byte in the parent directory does not affect a valid folder name.
        child_raw, child_path = self.make_dir(b"parent-\xe9", b"acme")
        saved = self.save_record("bad-parent", child_path)
        self.assertEqual(os.fsencode(saved["repo"]), child_raw)
        history.start_run("bad-parent", repo=child_path, started_at=10)
        history.update_run("bad-parent", repo=child_path, task_words=450)
        history.finish_run("bad-parent", repo=child_path, final_state="pass", verdict="PASS",
                           rounds_used=3, finished_at=20, rules_bytes=66)
        row = history.get("bad-parent")
        self.assertEqual((row["repo"], row["final_state"], row["verdict"],
                          row["rounds_used"], row["task_words"], row["rules_bytes"]),
                         ("acme", "pass", "PASS", 3, 450, 66))
        self.assertEqual(history.size_summary(child_path), (3, 3, None))
        self.assertEqual(history.size_summary("acme"), (3, 3, None))
        self.assertEqual(history.rules_size(child_path), 66)
        self.assertEqual(history.rules_size("acme"), 66)


if __name__ == "__main__":
    unittest.main(verbosity=2)
