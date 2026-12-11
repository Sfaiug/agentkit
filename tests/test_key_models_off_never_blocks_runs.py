"""`[models.*]` (`c` -> Models) alone turns a model on or off for a run.  A configured model
whose release `models_off` holds, made by a company outside `companies`, is picked for its role,
reviews as the pair a launch takes, marks its provider (`ak usage --json`) and opens a seat (`ak
orch NAME --model it --dry-run`); Python ak's `matrix` defines no `off`, `OFF` or `refuse_off`.
`usage.unready`, `staffing.pair_refusal` and `usage.marked_providers` are asked directly in
tests/test_models_off_never_blocks_runs.py on the home `staged` builds here.

Black-box: the program `AK_BIN` names (tests/fixtures/akbin.py), its harnesses
tests/fixtures/fakeadapter.py's, where crux runs Crux 2.  Offline.
"""

import json
from pathlib import Path
import symtable
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REPO, Home
from fixtures.akscreen import ENV

MODELS = {"mid": {"harness": "claude", "model": "acme-mid-5", "effort": "high"},
          "crux": {"harness": "codex", "model": "crux-2", "effort": "low"}}


def staged(home):
    """`home` with crux, running Crux 2, in `models_off` and of no company of yours, marked to
    build and review; what `ak models --json` answered as it stored the lineup a pick reads."""
    fakes = fakeadapter.install(home, claude="pass", codex="pass")
    fakes["codex"].answer("models", "crux-2\tCrux 2\tlow\n")
    week = {"name": "weekly", "used": 10, "resets_at": int(time.time()) + 86400,
            "window_secs": 604800}
    for fake in fakes.values():
        fake.answer("usage", json.dumps({"meters": [week], "error": None}))
    akconfig.write(home, {name: MODELS[name] for name in ("mid", "crux")},
                   orchestrator="mid", workers=["crux"], reviewers=["crux"],
                   settings={"companies": ["Acme"], "models_off": ["crux-2"]})
    return home.ak("models", "--json", env=ENV)


class ModelsOffNeverBlocksRuns(unittest.TestCase):
    def test_a_model_off_in_the_list_and_of_no_company_of_yours_runs(self):
        with Home() as home:
            stored = staged(home)
            usage = home.ak("usage", "--json", env=ENV)
            seat = home.ak("orch", "fix-api", "--model", "crux", "--dry-run", env=ENV)
            for done in (stored, usage, seat):
                self.assertEqual(done.code, 0, done.out + done.err)
            answer = json.loads(usage.out)
            self.assertEqual(answer["pick_order"], ["crux"])
            self.assertEqual((answer["review"]["executor"], answer["review"]["reviewer"]),
                             ("crux", "crux"))
            self.assertTrue(answer["providers"]["openai"]["marked"])
            self.assertIn("orch: crux (--model)", seat.out)

    def test_matrix_keeps_no_model_off_list(self):
        # read, never imported: a key runs ak from outside (tests/test_keys_run_ak_from_outside.py)
        table = symtable.symtable((REPO / "agentkit" / "matrix.py").read_text(), "matrix.py", "exec")
        bound = {each.get_name() for each in table.get_symbols()
                 if each.is_assigned() or each.is_imported() or not each.is_referenced()}
        self.assertFalse(bound & {"off", "OFF", "refuse_off"})


if __name__ == "__main__":
    unittest.main()
