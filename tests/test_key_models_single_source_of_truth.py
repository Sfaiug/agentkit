"""`[models.*]` (`c` -> Models) is the single model on/off switch: leftover `companies` and
`models_off` keys (list or non-list) are ignored on load, `ak models --json` includes every
configured model in `live`, configured models run, pair and open seats (`ak orch fix-api --model <name>
--dry-run`) regardless of those keys, removing a model from `[models.*]` turns it off, and
`matrix` defines none of `off`, `OFF`, `refuse_off`, `compared`, `ours`, `companies` or
`company_order`.  Direct Python assertions (`usage.unready`, `staffing.pair_refusal`,
`usage.marked_providers`, `config.remove_model`) live in
tests/test_models_single_source_of_truth.py on the home `staged` builds here.

Black-box: `AK_BIN` (tests/fixtures/akbin.py) with invented models and fake adapters.
Offline.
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

GONE = {"off", "OFF", "refuse_off", "compared", "ours", "companies", "company_order"}
MODELS = {
    "acme-one": {"harness": "claude", "model": "acme-one", "effort": "high", "provider": "acme"},
    "bolt-two": {"harness": "codex", "model": "bolt-two", "effort": "high", "provider": "bolt"},
}
MAKER_MODELS = {"mid": {"harness": "claude", "model": "acme-mid-5", "effort": "high"},
                "bolt": {"harness": "codex", "model": "bolt-3", "effort": "high"},
                "crux": {"harness": "codex", "model": "crux-2", "effort": "low"},
                "flash": {"harness": "codex", "model": "crux-flash-1", "effort": "high"}}
PROVIDERS = {"acme": {"mode": "subscription"}, "bolt": {"mode": "subscription"}}


def staged(home, *, settings=None, models=None):
    """Prepare `home` with invented models, healthy meters and leftover settings."""
    fakes = fakeadapter.install(home, claude="pass", codex="pass")
    fakes["claude"].answer("models", "acme-one\tAcme One\thigh\n")
    fakes["codex"].answer("models", "bolt-two\tBolt Two\thigh\n")
    week = {"name": "weekly", "used": 10, "resets_at": int(time.time()) + 86400,
            "window_secs": 604800}
    for fake in fakes.values():
        fake.answer("usage", json.dumps({"meters": [week], "error": None}))
    chosen = dict(MODELS if models is None else models)
    names = list(chosen)
    akconfig.write(home, chosen, orchestrator=names[0], workers=names, reviewers=names,
                   providers=PROVIDERS,
                   settings={"companies": ["Other"], "models_off": ["acme-one"]}
                   if settings is None else settings)
    return home.ak("models", "--json", env=ENV)


class ModelsSingleSourceOfTruth(unittest.TestCase):
    def test_leftover_companies_and_models_off_load_cleanly_and_never_block_or_filter(self):
        for settings in ({"companies": ["Other"], "models_off": ["acme-one"]},
                         {"companies": 3, "models_off": "acme-one"}):
            with self.subTest(settings=settings), Home() as home:
                shown = staged(home, settings=settings)
                usage = home.ak("usage", "--json", env=ENV)
                seat = home.ak("orch", "fix-api", "--model", "acme-one", "--dry-run", env=ENV)
                for done in (shown, usage, seat):
                    self.assertEqual(done.code, 0, done.out + done.err)
                # `ak models --json` includes every configured model regardless of leftover keys
                self.assertEqual(set(json.loads(shown.out)["live"]), set(MODELS))
                # configured models run, pair and open seats regardless of leftover keys
                answer = json.loads(usage.out)
                self.assertEqual(sorted(answer["pick_order"]), ["acme-one", "bolt-two"])
                self.assertEqual({answer["review"]["executor"], answer["review"]["reviewer"]},
                                 {"acme-one", "bolt-two"})
                self.assertTrue(answer["providers"]["acme"]["marked"])
                self.assertIn("orch: acme-one (--model)", seat.out)

    def test_removing_model_from_config_turns_it_off(self):
        with Home() as home:
            self.assertEqual(staged(home).code, 0)
            akconfig.write(home, {"bolt-two": MODELS["bolt-two"]}, orchestrator="bolt-two",
                           workers=["bolt-two"], reviewers=["bolt-two"], providers=PROVIDERS,
                           settings={"companies": ["Other"], "models_off": ["acme-one"]})
            seat = home.ak("orch", "fix-api", "--model", "acme-one", "--dry-run", env=ENV)
            self.assertNotEqual(seat.code, 0)
            usage = home.ak("usage", "--json", env=ENV)
            self.assertEqual(usage.code, 0, usage.out + usage.err)
            answer = json.loads(usage.out)
            self.assertEqual(answer["pick_order"], ["bolt-two"])
            self.assertFalse(answer["providers"]["acme"]["marked"])

    def _maker_fakes(self, home):
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        fakes["claude"].answer("models", "acme-mid-5\tAcme Mid 5\tlow medium high xhigh max\n")
        fakes["codex"].answer("models", "bolt-3\tBolt 3\tlow medium high\ncrux-2\tCrux 2\tlow\n"
                                        "crux-flash-1\tCrux Flash 1\thigh\n")

    def test_a_model_running_a_release_without_a_score_works_and_reviews(self):
        with Home() as home:
            self._maker_fakes(home)
            akconfig.write(home, MAKER_MODELS, workers=["mid", "flash"], reviewers=["flash"])
            for args in (("models", "--json"), ("usage", "--json")):
                done = home.ak(*args, env=ENV)
                self.assertEqual(done.code, 0, done.out + done.err)
            answer = json.loads(done.out)
            self.assertEqual(sorted(answer["pick_order"]), ["flash", "mid"])
            self.assertEqual(answer["review"]["reviewer"], "flash")
            self.assertIn(answer["review"]["executor"], ("mid", "flash"))

    def test_a_model_stays_picked_with_no_board_at_all(self):
        with Home() as home:
            self._maker_fakes(home)
            akconfig.write(home, MAKER_MODELS, workers=["mid", "bolt"])
            for args in (("models", "--json"), ("usage", "--json")):
                done = home.ak(*args, env=ENV)
                self.assertEqual(done.code, 0, done.out + done.err)
            answer = json.loads(done.out)
            self.assertEqual(sorted(answer["pick_order"]), ["bolt", "mid"])

    def test_matrix_defines_no_removed_company_or_off_symbols(self):
        # read, never imported: a key runs ak from outside (tests/test_keys_run_ak_from_outside.py)
        table = symtable.symtable((REPO / "agentkit" / "matrix.py").read_text(), "matrix.py", "exec")
        bound = {each.get_name() for each in table.get_symbols()
                 if each.is_assigned() or each.is_imported() or not each.is_referenced()}
        self.assertFalse(bound & GONE, sorted(bound & GONE))


if __name__ == "__main__":
    unittest.main()
