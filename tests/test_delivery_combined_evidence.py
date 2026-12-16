"""The done checker sees where separately delivered tasks may undo one another."""

from contextlib import closing
import json
import unittest
from unittest.mock import patch

import test_owner_words as fixture
from agentkit import config, done_check, gitcall, hand_in, history, worker


class CombinedEvidence(unittest.TestCase):
    setUp = fixture.OwnerWords.setUp
    record = fixture.OwnerWords.record
    append = fixture.OwnerWords.append

    def test_one_turn_sees_only_shared_build_paths_from_distinct_merges(self):
        self.append(fixture.prompt(20, "Send daily reports and archive them."),
                    fixture.prompt(30, "Make them weekly instead."))
        self.cfg["done_check"] = {"model": "astra"}
        shared = ["reports.py", "a\nb", r"a\nb", "caf\udce9", r"caf\udce9"]
        with closing(history._connect()) as db, db:
            def run(name, number, sha, paths=shared, repo="acme/reports", **fields):
                directory = config.RUNS / name
                directory.mkdir()
                state = {"run_id": name, "launched_session": "lagoon", "state": "pass",
                         "merged": True, "merge_sha": sha, "round_summaries": [{"files": 2}],
                         "pr": f"https://github.com/{repo}/pull/{number}", **fields}
                (directory / "run.json").write_text(json.dumps(state))
                db.execute("INSERT INTO runs (run_id, repo, task_files) VALUES (?, 'reports', ?)",
                           (name, json.dumps(paths) if isinstance(paths, list) else paths))

            run("daily", "1/", "a" * 40, [*shared, "one", "one", "two"],
                repo="Acme/Reports", live_at=50)
            run("weekly", 2, None, [*shared, "./one"], merge_commit="b" * 40)
            run("other-owner", 3, "c" * 40, repo="other/reports")
            run("other-repo", 4, "d" * 40, repo="acme/archive")
            run("retry", 5, "e" * 40, state="fail", merged=False)
            run("repeat", 1, None)
            run("same-pr", 1, "f" * 40, ["one"])
            run("same-merge", 6, "A" * 40, ["two"])
            run("unknown", 7, "c" * 40, pr=None)
            run("short", 8, "c" * 12)
            run("zero", 14, "0" * 40)
            run("another-seat", 9, "c" * 40, launched_session="elsewhere")
            run("damaged", 10, "c" * 40, '["reports.py"')
            run("mixed", 11, "d" * 40, ["reports.py", []])
            run("missing", 12, "e" * 40, None)
            run("bad-bytes", 13, "f" * 40)
            db.execute("UPDATE runs SET task_files=CAST(x'FF' AS TEXT) WHERE run_id='bad-bytes'")

        def turn(_cfg, _model, ask, workspace, out, **_kw):
            rows = (workspace / "overlap.jsonl").read_text().splitlines()
            self.assertEqual(list(map(json.loads, rows)), [
                {"repo": "acme/reports", "path": path, "runs": ["daily", "weekly"]}
                for path in sorted(shared)])
            runs = workspace / "runs"
            self.assertIn("merged: no", (runs / "retry.md").read_text())
            self.assertIn("merge_sha: unknown", (runs / "repeat.md").read_text())
            self.assertTrue((runs / "damaged.md").exists())
            self.assertIn("live_at: 50", (runs / "daily.md").read_text())
            self.assertIn("live_at: unknown", (runs / "weekly.md").read_text())
            prompt = " ".join(ask.split())
            for phrase in ("overlap.jsonl", "partial build-side observations", "before a rebase",
                           "differ from what merged", "Neither overlap nor its absence proves a gap",
                           "combined outcome", "against the latest request", "undid work",
                           "same commit of the same project", "A merge alone cannot prove"):
                self.assertIn(phrase, prompt)
            out.mkdir()
            hand_in.write(out / hand_in.FILE, [{"kind": "turn"}, {"kind": "done"}])

        with patch.object(gitcall, "git", side_effect=AssertionError("unexpected Git read")), \
                patch.object(history, "_connect", wraps=history._connect) as connect, \
                patch.object(worker, "turn", side_effect=turn) as check:
            done_check.gaps(self.cfg, "lagoon", self.record())
        check.assert_called_once()
        connect.assert_called_once_with(readonly=True)

    def test_missing_history_leaves_the_index_empty(self):
        runs = {name: {"merged": True, "merge_sha": name * 40,
                       "pr": f"https://github.com/acme/reports/pull/{name}"}
                for name in ("1", "2")}
        self.assertEqual(done_check.overlaps(runs), "")
        self.assertFalse(history.path().exists())


if __name__ == "__main__":
    unittest.main()
