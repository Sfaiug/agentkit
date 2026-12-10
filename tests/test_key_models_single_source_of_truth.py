"""`[models.*]` (`c` -> Models) is the single model on/off switch: leftover `companies` and
`models_off` keys (list or non-list) are ignored on load, `ak models --json` compares every
release in `lineup`, configured models run, pair and open seats (`ak orch fix-api --model <name>
--dry-run`) regardless of those keys (including releases with no board score or whose scores and
rows disappear), removing a model from `[models.*]` turns it off, and
`matrix` defines none of `off`, `OFF`, `refuse_off`, `compared`, `ours`, `companies` or
`company_order`.  Direct Python assertions (`usage.unready`, `staffing.pair_refusal`,
`usage.marked_providers`, `config.remove_model`) live in
tests/test_models_single_source_of_truth.py on the home `staged` builds here.

Black-box: `AK_BIN` (tests/fixtures/akbin.py) with invented models, boards and fake adapters.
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
from fixtures.akboards import (ENV, EVALUATIONS, MODELS as MAKER_MODELS, NOW, SAME, aa,
                               boards as base_boards, boards_by_maker)

GONE = {"off", "OFF", "refuse_off", "compared", "ours", "companies", "company_order"}
# Bolt 3's rows day after day as the boards retire it: kept, without scores, gone
RETIRING = (lambda row: row, lambda row: {**row, "values": {}}, lambda row: None)
MODELS = {
    "acme-one": {"harness": "claude", "model": "acme-one", "effort": "high", "provider": "acme"},
    "bolt-two": {"harness": "codex", "model": "bolt-two", "effort": "high", "provider": "bolt"},
}
PROVIDERS = {"acme": {"mode": "subscription"}, "bolt": {"mode": "subscription"}}
RELEASES = (
    ("acme-one", "Acme One", "Acme", 70, 0.80, 0.80, 10.0),
    ("bolt-two", "Bolt Two", "Bolt", 65, 0.75, 0.78, 5.0),
    ("crux-three", "Crux Three", "Crux", 60, 0.70, 0.75, 2.0),
)


def boards():
    held = base_boards()
    for board in held.values():
        board["rows"] = [row for row in board["rows"] if row["model"] == "Old 1"]
    for slug, name, maker, index, share, agent, cost in RELEASES:
        row = aa(slug, name, "high", {
            **SAME, "aa.intelligenceIndex": index, "aa.frontierCode20": share,
            "aa.terminalBench40": share,
            **{f"aa.intelligenceIndexEvaluations.{ev}.costPerTask": cost for ev in EVALUATIONS}})
        row["maker"] = maker
        held["artificialanalysis.ai"]["rows"].append(row)
        held["arena.ai"]["rows"].append({"model": name, "effort": "high",
                                         "values": {"arena.agent": agent}})
    return held


def staged(home, *, settings=None, models=None):
    """Prepare `home` with invented models, healthy meters, boards and leftover settings."""
    fakes = fakeadapter.install(home, claude="pass", codex="pass")
    fakes["claude"].answer("models", "acme-one\tAcme One\thigh\n")
    fakes["codex"].answer("models", "bolt-two\tBolt Two\thigh\n")
    week = {"name": "weekly", "used": 10, "resets_at": int(time.time()) + 86400,
            "window_secs": 604800}
    for fake in fakes.values():
        fake.answer("usage", json.dumps({"meters": [week], "error": None}))
    home.write(".agentkit/state/boards.json", boards())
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
                # `ak models --json` compares every release in `lineup`
                parsed = json.loads(shown.out)["execute"]
                compared = {row["release"] for row in (*parsed["front"], *parsed["others"])}
                self.assertEqual(compared, {slug for slug, *_ in RELEASES})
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
            home.write(".agentkit/state/boards.json", boards_by_maker())
            akconfig.write(home, MAKER_MODELS, workers=["mid", "flash"], reviewers=["flash"])
            for args in (("models", "--json"), ("usage", "--json")):
                done = home.ak(*args, env=ENV)
                self.assertEqual(done.code, 0, done.out + done.err)
            answer = json.loads(done.out)
            self.assertEqual(sorted(answer["pick_order"]), ["flash", "mid"])
            self.assertEqual(answer["review"]["reviewer"], "flash")
            self.assertIn(answer["review"]["executor"], ("mid", "flash"))

    def test_a_model_stays_picked_when_the_boards_list_it_no_more(self):
        with Home() as home:
            self._maker_fakes(home)
            akconfig.write(home, MAKER_MODELS, workers=["mid", "bolt"])
            held = boards_by_maker()
            for day, kept in enumerate(RETIRING, 1):
                for board in held.values():
                    board["rows"] = [one for row in board["rows"]
                                     for one in [kept(row) if row["model"] == "Bolt 3" else row]
                                     if one]
                    board["fetched_at"] = NOW + day * 86400
                home.write(".agentkit/state/boards.json", held)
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
