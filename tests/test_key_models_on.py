"""ak compares only the models on in your companies.  A listed model, a current release
with a score, is on when its maker is one of `companies` and its slug is not in `models_off`;
without `companies`, your companies are the makers of what `[defaults]` runs.  `ak models
--json` compares only the models on; `[models.*]` alone governs what runs
(tests/test_key_models_off_never_blocks_runs.py), so `ak usage` picks a configured model
without a score or once the boards drop its scores or row.

Black-box: the program `AK_BIN` names runs from outside (tests/fixtures/akbin.py), its
harnesses fakes listing invented models and the boards held as just asked with the invented
rows of tests/test_key_models_answer.py, each release under the maker its name starts with
(Acme Max 5 and Acme Mid 5 under Acme, Bolt 3 under Bolt, Crux 2 under Crux), beside Crux
Flash 1, a release of Crux's with no score.  `ak models --json` stores the lineup every pick
reads.  Judged by exit codes and what each command prints.  Fails against /bin/false.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akboards import ENV, NOW, aa, boards as scored

# each configured model: its harness, the release it runs and the effort it lists
MODELS = {"mid": {"harness": "claude", "model": "acme-mid-5", "effort": "high"},
          "bolt": {"harness": "codex", "model": "bolt-3", "effort": "high"},
          "crux": {"harness": "codex", "model": "crux-2", "effort": "low"},
          "flash": {"harness": "codex", "model": "crux-flash-1", "effort": "high"}}


def boards():
    held = scored()
    rows = held["artificialanalysis.ai"]["rows"]
    rows.append(aa("crux-flash-1", "Crux Flash 1", "high", {}))
    for row in rows:
        row["maker"] = row["model"].split()[0]
    return held


# Bolt 3's rows day after day as the boards retire it: kept, without scores, gone
RETIRING = (lambda row: row, lambda row: {**row, "values": {}}, lambda row: None)


class ModelsOn(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        fakes["claude"].answer("models", "acme-mid-5\tAcme Mid 5\tlow medium high xhigh max\n")
        fakes["codex"].answer("models", "bolt-3\tBolt 3\tlow medium high\ncrux-2\tCrux 2\tlow\n"
                                        "crux-flash-1\tCrux Flash 1\thigh\n")
        self.home.write(".agentkit/state/boards.json", boards())

    def ak(self, *args):
        done = self.home.ak(*args, env=ENV)
        self.assertEqual(done.code, 0, done.out + done.err)
        return done

    def configure(self, **given):
        """The config holding `MODELS`, [defaults] and the top-level keys `given`, and the
        lineup `ak models --json` stores off it: what it compares."""
        settings = {key: given.pop(key) for key in ("companies", "models_off") if key in given}
        akconfig.write(self.home, MODELS, settings=settings, **given)
        answer = json.loads(self.ak("models", "--json").out)
        return {row["release"] for role in ("orchestrate", "execute", "review")
                for row in answer[role]["front"]}

    def test_without_companies_the_defaults_makers_are_compared(self):
        # mid and bolt run Acme's and Bolt's releases; crux, in no [defaults], is not compared
        self.assertEqual(self.configure(orchestrator="mid", workers=["bolt"], reviewers=["mid"]),
                         {"acme-max-5", "acme-mid-5", "bolt-3"})

    def test_companies_and_models_off_say_which_are_on(self):
        self.assertEqual(self.configure(companies=["Acme", "Crux"], models_off=["acme-max-5"]),
                         {"acme-mid-5", "crux-2"})

    def test_a_model_running_a_release_without_a_score_works_and_reviews(self):
        # flash runs Crux Flash 1, which the boards list without a score
        self.configure(workers=["mid", "flash"], reviewers=["flash"])
        answer = json.loads(self.ak("usage", "--json").out)
        self.assertEqual(sorted(answer["pick_order"]), ["flash", "mid"])
        self.assertEqual(answer["review"]["reviewer"], "flash")
        self.assertIn(answer["review"]["executor"], ("mid", "flash"))

    def retire_bolt(self):
        """Store the boards each day of `RETIRING`, read anew: `ak models` stores them."""
        held = boards()
        for day, kept in enumerate(RETIRING, 1):
            for board in held.values():
                board["rows"] = [one for row in board["rows"]
                                 for one in [kept(row) if row["model"] == "Bolt 3" else row] if one]
                board["fetched_at"] = NOW + day * 86400
            self.home.write(".agentkit/state/boards.json", held)
            yield

    def test_a_model_stays_picked_when_the_boards_list_it_no_more(self):
        # bolt runs Bolt 3: picked as the boards take its scores, then its rows
        for _ in self.retire_bolt():
            self.configure(workers=["mid", "bolt"])
            answer = json.loads(self.ak("usage", "--json").out)
            self.assertEqual(sorted(answer["pick_order"]), ["bolt", "mid"])


if __name__ == "__main__":
    unittest.main()
