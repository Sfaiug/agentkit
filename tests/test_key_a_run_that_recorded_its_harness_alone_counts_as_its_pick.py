"""A builder whose run recorded its harness and no model counts as that harness's pick, its name
standing in for the model, whatever config.toml's entry of that name runs now: in no row of the
model the entry names today, and in the entry's marked row where it names none.

Black-box: `ak models --json` over a Home built as tests/test_key_models_own_tables.py's
`home_of` builds one; fails against /bin/false.
"""

import json
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_json_counts_tasks_by_team import history, run

# 20 tasks bolt built at max, each run recording harness chime and no model, crux reviewing
RUNS = [run(f"fix-{n}", n / 24, executor_harness="chime", executor_model=None)
        for n in range(20)]
CRUX = {"harness": "codex", "model": "crux-2", "effort": "medium"}


def builders(bolt):
    """`ak models --json`'s builder rows, under config.toml's `bolt` entry `bolt`."""
    with Home() as home:
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, {"bolt": bolt, "crux": CRUX}, workers=["bolt"],
                       reviewers=["crux"])
        history(home, RUNS, [(row["run_id"], 1, "medium") for row in RUNS])
        done = home.ak("models", "--json", env=ENV)
    assert done.code == 0, done.err
    return [{key: row[key] for key in ("harness", "model", "name", "in_use", "tasks")}
            for row in json.loads(done.out)["own"]["executor"]]


class HarnessAlone(unittest.TestCase):
    def test_counts_as_its_harness_pick_not_the_model_its_name_runs_now(self):
        self.assertEqual(builders({"harness": "chime", "model": "bolt-2", "effort": "max"}), [
            {"harness": "chime", "model": "bolt-2", "name": None, "in_use": True, "tasks": 0},
            {"harness": "chime", "model": "bolt", "name": "bolt", "in_use": False,
             "tasks": 20}])

    def test_counts_in_its_marks_row_where_its_name_names_no_model(self):
        self.assertEqual(builders({"harness": "chime", "model": "default", "effort": "max"}), [
            {"harness": "chime", "model": "bolt", "name": "bolt", "in_use": True,
             "tasks": 20}])


if __name__ == "__main__":
    unittest.main()
