"""`a apply to current sessions`' list follows the seats and config.toml on the warm server's word
(`menu._HubWake`): the highlight keeps its row, a seat unticked stays so under a new name and one
made since under its old name comes ticked, and Enter changes only the seats ticked,
by the names they go by then.
"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import signal
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from test_session_rosters import _spans
from agentkit import config, handback, menu, orch, terminal, usage, watch  # noqa: E402

def GRID(_draft, sheet):
    """Apply's grid stub with no models above it: opens the list, lays the panel, answers its keys."""
    here, top = ("all",), 0
    lay = lambda here, top: sheet.lay(([], {}, [], {}, []), sheet.follow(
        menu.holding(menu._held[0]), here), top, lambda *_a: "", "")
    if lay(("choose",), top):
        sheet.press("space", ("choose",), top, False)
    while laid := lay(here, top):
        over, _, body, places, moves, under, keys, here, top, _ = laid
        act, here, _, top = menu.matrix_key(
            "config", body, places, sheet.targets, here, top, "", keys,
            timeout=menu.STIR, clock=sheet.clock, moves=moves, under=under, over=over)
        if act is not None and (here := sheet.press(act, here, top, False)) is None:
            return


class ApplyLive(Sandbox):
    def setUp(self):
        super().setUp()
        self.old, self.new = menu.config_models(self.cfg)[:2]
        self.cfg["defaults"].update(orchestrator=self.new, workers=[self.new],
                                    reviewers=[self.old])
        config.save(self.cfg, self.cfg["defaults"])
        self.closed, self.made, self.switch = set(), 0, Mock(return_value=None)
        for target, name, value in (
                (watch, "seat_stopped_at", self.closed.__contains__),
                (orch, "listing", self.listing), (orch, "switch_orchestrator", self.switch),
                (orch, "switch_lines", Mock()), (handback, "redress_seat", Mock()),
                (usage, "held", Mock(return_value={})), (terminal, "counting", Mock()),
                (terminal, "utf8", lambda: True), (menu, "_held", (self.cfg, menu.NOT_READ))):
            self.stack.enter_context(patch.object(target, name, value))
        for name in ("alpha", "beta", "gamma"):
            self.seat(name)

    def seat(self, name, model=None):
        """A seat made now under `name`, its record new whoever had the name before."""
        self.made += 1
        config.save_session(self.cfg, name, model or self.old, [self.old],
                            {"created": self.made, "cwd": "/x/acme", "given": []})

    def listing(self, reconcile=True):
        self.assertFalse(reconcile)
        return [{"name": name, "closed": name in self.closed} for name, _ in sorted(
            config.session_records().items(), key=lambda item: item[1]["created"])]

    def apply(self, *keys, roles=config.ROLE_EFFORTS):
        """Each draw's session and Only buttons, what `a` says and the seats changed."""
        drawn, keys = [], iter(keys)
        self.prompts = []

        def matrix_key(_title, body, places, _rows, here, top, *_a, under, **_kw):
            if ("all",) not in _rows:
                return "back", here, None, top      # folded by the last one
            self.prompts.append(" ".join(map(terminal.plain, under)))
            drawn.append(["›" * (target == here) + terminal.plain(body[row], True)[lo - 1:hi]
                          for row, lo, hi, _, target in _spans(places) if target[0] in ("only", "session")])
            before, act, name = (*next(keys, (None, "back", None)), None)[:3]
            if name:
                here = name if isinstance(name, tuple) else ("session", name)
                self.assertIn(here, _rows)
            if before:
                before()
            return act, here, None, top

        with patch.object(menu, "matrix_key", matrix_key), redirect_stdout(io.StringIO()):
            said = menu.apply_defaults(self.cfg, GRID, roles=roles)
        return drawn, said, {name for name, record in config.session_records().items()
                             if self.new in record["workers"]}

    def test_the_rows_groups_and_defaults_follow_and_the_highlight_keeps_its_row(self):
        config.rename_session("beta", self.old)       # a seat named as a model is another row
        old, new = (config.model_name(self.cfg, name) for name in (self.old, self.new))

        def moves():
            self.closed.add("alpha")
            config.update_session(self.old, orchestrator=self.new)      # above that model now
            self.seat("delta", self.new)
            cfg = config.load()             # new seats' orchestrator is now the old one
            cfg["defaults"].update(orchestrator=self.old)
            config.save(cfg, cfg["defaults"])
        drawn, said, taken = self.apply((moves, None, self.old), (None, "enter"))
        self.assertEqual(drawn[:2], [
            [f"Only {old}", "■ alpha", f"■ {self.old}", "■ gamma"],
            [f"Only {new}", f"›■ {self.old}", "■ delta", f"Only {old}", "■ gamma"]])
        self.assertEqual((said, taken), ({}, {self.old, "delta", "gamma"}))
        self.assertEqual([call.args[1:3] for call in self.switch.call_args_list],
                         [(self.old, self.old), ("delta", self.old)])

    def test_enter_confirms_the_restart_destination_even_when_snapshots_share_a_label(self):
        orch.switch_lines.return_value = []

        def default(name, date, label="Nova 7.1 Édition"):
            cfg = config.load()
            cfg["models"][name] = {**cfg["models"]["fable"], "model": f"claude-nova-7-1-{date}",
                                   "label": label}
            self.assertEqual(config.model_name(cfg, name), label)
            config.save(cfg, {**cfg["defaults"], "orchestrator": name})

        default("early", "20251101", "Nova\u200b 7.1 E\u0301dition")
        drawn, _, taken = self.apply((lambda: default("early", "20251102"), None),
                                     (lambda: default("late", "20251201"), "enter"),
                                     (lambda: default("late", "20251202"), "enter"),
                                     (None, "enter"))
        self.assertEqual(len(drawn), 5)
        self.assertIn("claude-nova-7-1-20251102", self.prompts[1])
        self.assertIn("claude-nova-7-1-20251201", self.prompts[2])
        self.assertIn("claude-nova-7-1-20251202", self.prompts[3])
        self.assertEqual(taken, {"alpha", "beta", "gamma"})
        switched = [(call.args[2], config.worker_model(call.args[0], call.args[2])[1])
                    for call in self.switch.call_args_list]
        self.assertEqual(switched, [("late", "claude-nova-7-1-20251202")] * 3)

    def _set_in_place_default(self, orchestrator="fable", model="claude-sonnet-4-6",
                              effort="high", **roles):
        cfg = config.load()
        cfg["models"]["sonnet"] = {**cfg["models"]["fable"], "model": model,
                                   "label": "Sonnet 4.6", "effort": effort}
        config.save(cfg, {**cfg["defaults"], "orchestrator": orchestrator, **roles})

    def test_a_connection_that_drops_at_the_first_session_leaves_none_behind(self):
        self.addCleanup(signal.signal, signal.SIGHUP,
                        signal.signal(signal.SIGHUP, signal.default_int_handler))
        self.switch.side_effect = lambda *_a, **_kw: os.kill(os.getpid(), signal.SIGHUP)
        with patch.object(terminal, "frame", side_effect=OSError("terminal gone")):
            self.assertEqual(self.apply((None, "enter"))[2], {"alpha", "beta", "gamma"})
        self.assertEqual(self.switch.call_count, 3)

    def test_no_process_slot_leaves_apply_ready_to_retry(self):
        before = config.session_records()

        def retry():
            self.assertIn("no process slot", self.prompts[-1])
            self.assertEqual(config.session_records(), before)

        with patch.object(orch, "_guarded_group", side_effect=[
                BlockingIOError("no process slot"), orch._guarded_group()]):
            _, _, taken = self.apply((None, "enter"), (retry, "enter"), roles=["executor"])
        self.assertEqual(taken, {"alpha", "beta", "gamma"})

    def test_stale_enter_never_switches_in_place_to_a_new_orchestrator(self):
        self.closed.update(("beta", "gamma"))
        orch.switch_lines.return_value = [{"line": "/model"}]
        self._set_in_place_default(orchestrator="fable")
        before = config.session_records()["alpha"]
        drawn, _, _ = self.apply(
            (lambda: self._set_in_place_default(orchestrator="sonnet"), "enter"),
            (None, "back"))
        self.assertEqual(len(drawn), 2)
        self.assertTrue(all("restart" not in p for p in self.prompts))
        self.switch.assert_not_called()
        self.assertEqual(config.session_records()["alpha"], before)

    def test_enter_rechecks_in_place_destination_and_defaults_before_applying(self):
        self.closed.update(("beta", "gamma"))
        orch.switch_lines.return_value = [{"line": "/model"}]
        self._set_in_place_default(orchestrator="fable")
        drawn, _, _ = self.apply(
            (lambda: self._set_in_place_default(orchestrator="sonnet"), "enter"),
            (lambda: self._set_in_place_default(orchestrator="sonnet", effort="max"), "enter"),
            (lambda: self._set_in_place_default(orchestrator="sonnet", model="claude-sonnet-4-6-2",
                                                effort="max"), "enter"),
            (lambda: self._set_in_place_default(orchestrator="sonnet", model="claude-sonnet-4-6-2",
                                                effort="max", workers=["sonnet"],
                                                reviewers=["fable"]), "enter"),
            (self.switch.assert_not_called, "enter"))
        self.assertEqual(len(drawn), 6)
        self.assertTrue(all("restart" not in p for p in self.prompts))
        self.switch.assert_called_once()
        (cfg, name, target, _), kw = self.switch.call_args
        self.assertEqual((name, target, config.worker_model(cfg, target)[1], kw["effort"]),
                         ("alpha", "sonnet", "claude-sonnet-4-6-2", "max"))
        updated = config.session_records()["alpha"]
        self.assertEqual((updated["workers"], updated["reviewers"]), ([self.old, "sonnet"], ["fable"]))

    def test_worker_identity_changed(self):
        lead, builder, reviewer, other, *later = menu.config_models(self.cfg)
        continue_with = {role: ["gone", name] for role, name in zip(
            ("workers", "reviewers", "orchestrator"), later, strict=True)}     # one not offered
        self.cfg["defaults"].update(orchestrator=lead, workers=[builder], reviewers=[reviewer],
                                    continue_with=continue_with)
        config.save(self.cfg, self.cfg["defaults"])
        self.closed.update(("beta", "gamma"))
        path = config.session_path("alpha")
        before = path.read_bytes()

        def meanwhile(name, **entry):
            def change():
                self.assertEqual(path.read_bytes(), before)
                cfg = config.load()
                cfg["models"][name].update(entry)
                config.save(cfg)
            return change
        held = self.cfg["models"][reviewer]
        drawn, said, _ = self.apply(
            (meanwhile(builder, model="acme-other"), "enter"),
            (meanwhile(reviewer, provider=next(name for name in self.cfg["providers"]
                                               if name != held["provider"])), "enter"),
            *((meanwhile(name, model="acme-later"), "enter") for name in later),
            (meanwhile(other, model="acme-outside"), "enter"))    # no session is given this one
        updated = config.session_records()["alpha"]
        self.assertEqual((len(drawn), said, updated["workers"], updated["reviewers"],
                          updated["continue_with"]), (7, {}, [lead, builder], [lead, reviewer], continue_with))
        self.switch.assert_not_called()

    def test_an_unticked_seat_stays_so_renamed_and_one_made_under_its_name_is_ticked(self):
        def meanwhile():
            config.rename_session("alpha", "omega")
            self.seat("beta")
        drawn, _, taken = self.apply((None, "space", "beta"), (None, "space", "alpha"),
                                     (meanwhile, None), (None, "enter"))
        self.assertEqual(drawn[-1][1:], ["›□ omega", "■ gamma", "■ beta"])
        self.assertEqual(taken, {"beta", "gamma"})

    def test_enter_follows_a_rename_and_leaves_a_seat_added_since_the_draw_alone(self):
        def meanwhile():
            config.rename_session("alpha", "omega")
            self.seat("delta")
        drawn, _, taken = self.apply((meanwhile, "enter"))
        self.assertEqual((len(drawn), taken), (2, {"omega", "beta", "gamma"}))

    def test_enter_asks_again_once_a_seat_stopped_or_another_took_its_name(self):
        for change, left in ((lambda: self.closed.add("alpha"), {"beta", "gamma"}),
                             (lambda: self.seat("beta"), {"beta", "gamma"})):
            def unchanged():
                self.assertEqual({tuple(record["workers"]) for name, record in
                                  config.session_records().items() if name in left}, {(self.old,)})
            for name in left:
                config.update_session(name, workers=[self.old])
            drawn, _, taken = self.apply((change, "enter"), (unchanged, "enter"))
            self.assertEqual((len(drawn), taken), (3, left))

    def test_only_takes_the_seats_its_page_showed_under_it(self):
        config.update_session("gamma", efforts=7)
        only, name = ("only", ("model", self.old)), f"Only {config.model_name(self.cfg, self.old)}"
        drawn, *_ = self.apply((lambda: config.update_session("gamma", efforts=None), "space", only))
        self.assertEqual(drawn, [[name, "■ alpha", "■ beta", "Only Unreadable record", "■ gamma"],
                                 [f"›{name}", "■ alpha", "■ beta", "□ gamma"]])

    def test_a_rename_between_the_listing_and_the_records_drops_no_seat(self):
        def renamed(**kw):
            found = self.listing(**kw)
            config.rename_session("alpha", "omega")
            return found
        with patch.object(orch, "listing", renamed):
            drawn, *_ = self.apply()
        self.assertEqual(drawn[0][1:], ["■ omega", "■ beta", "■ gamma"])

    def test_a_session_of_no_record_is_no_seat_nor_the_stopped_one_its_name_leads_to(self):
        self.seat("fix-api")
        self.closed.add("fix-api")
        # the stopped seat's old name, and a chain that loops
        for name, leads in (("old-api", "fix-api"), ("acme-a", "acme-b"), ("acme-b", "acme-a")):
            config.session_path(name).write_text(f'{{"renamed": "{leads}"}}')
        found = [{"name": name} for name in ("fix/api", "fix api", "old-api", "acme-a")]
        with patch.object(orch, "listing", return_value=[*self.listing(False), *found]):
            drawn, *_ = self.apply()
        self.assertEqual(drawn[0][1:], ["■ alpha", "■ beta", "■ gamma"])

    def test_the_page_closes_saying_why_once_no_seat_is_left(self):
        drawn, said, _ = self.apply((lambda: self.closed.update(config.session_records()), None))
        self.assertEqual((len(drawn), said), (1, {"no session to apply them to": []}))

    def test_malformed_effort_record_opens_lets_healthy_seats_apply_and_refuses_if_ticked(self):
        lead = self.new
        base = config.save_session(self.cfg, "fix-api", lead, [self.old],
                                   {"created": self.made + 1, "cwd": "/x/acme"})
        for bad_efforts in ({lead: "low"}, 7, "low", {lead: {}}):
            with self.subTest(efforts=bad_efforts):
                for name in ("alpha", "beta", "gamma", "fix-api"):
                    config.update_session(name, workers=[self.old])
                raw = {**base, "created": self.made + 2, "efforts": bad_efforts}
                config.session_path("fix-cache").write_text(json.dumps(raw))
                self.assertIsNone(menu.selection_of(self.cfg, "fix-cache"))
                if bad_efforts in ({lead: "low"}, 7):
                    with self.assertRaises(TypeError):
                        config.at_efforts(self.cfg, raw)
                drawn, said, taken = self.apply((None, "space", "fix-cache"), (None, "enter"))
                self.assertIn("Only Unreadable record", drawn[0])
                self.assertIn("■ fix-cache", drawn[0])
                self.assertEqual((said, taken), ({}, {"alpha", "beta", "gamma", "fix-api"}))
                self.assertEqual(json.loads(config.session_path("fix-cache").read_text()), raw)
        # Leaving the malformed seat ticked neither promises a restart for it nor moves it,
        # refuses it cleanly, and still applies to both moving and non-moving healthy seats.
        for name in ("alpha", "beta", "gamma", "fix-api"):
            config.update_session(name, workers=[self.old])
        bad = {**base, "created": self.made + 2, "efforts": {lead: "low"}}
        config.session_path("fix-cache").write_text(json.dumps(bad))
        self.switch.reset_mock()
        over_seen = []

        acts = iter(("enter", "back", "back"))

        def matrix_key(_title, _body, _places, _rows, here, top, *_a, under=(), **_kw):
            over_seen.append([terminal.plain(line).strip() for line in under])
            return next(acts), here, None, top

        with patch.object(menu, "matrix_key", matrix_key), \
                patch.object(orch, "switch_lines", return_value=None), \
                redirect_stdout(io.StringIO()):
            said = menu.apply_defaults(self.cfg, GRID, roles=config.ROLE_EFFORTS)
        taken = {name for name, record in config.session_records().items()
                 if self.new in record["workers"]}
        self.assertEqual(taken, {"alpha", "beta", "gamma", "fix-api"})
        self.assertIn("alpha, beta, gamma restart on ", over_seen[0][-1])
        self.assertNotIn("fix-cache", over_seen[0][-1])
        self.assertEqual([call.args[1:3] for call in self.switch.call_args_list],
                         [("alpha", lead), ("beta", lead), ("gamma", lead)])
        self.assertEqual(said, {})
        self.assertIn("fix-cache:", " ".join(over_seen[1]))
        self.assertIn("efforts must give each model its effort", " ".join(over_seen[1]))
        self.assertEqual(json.loads(config.session_path("fix-cache").read_text()), bad)

    def test_malformed_seat_repaired_mid_batch_is_not_partially_applied(self):
        self.closed.update(("alpha", "beta", "gamma"))
        lead = self.new
        config.save_session(self.cfg, "fix-api", lead, [self.old],
                            {"created": self.made + 1, "cwd": "/x/acme"})
        valid = config.save_session(self.cfg, "fix-cache", self.old, [self.old],
                                    {"created": self.made + 2, "cwd": "/x/acme"})
        path = config.session_path("fix-cache")
        path.write_text(json.dumps({**valid, "efforts": {**valid["efforts"], lead: "low"}}))
        self.switch.reset_mock()

        def repair_before_bad(_title, done, _total):
            if done == 1:
                path.write_text(json.dumps(valid))

        with patch.object(terminal, "counting", repair_before_bad):
            _, said, taken = self.apply((None, "enter"))
        self.assertEqual((said, taken), ({}, {"fix-api"}))
        self.assertIn("fix-cache:", self.prompts[-1])
        self.assertIn("efforts must give each model its effort", self.prompts[-1])
        self.assertEqual(json.loads(path.read_text()), valid)
        self.assertEqual(self.switch.call_args_list, [])

    def test_damaged_workers_only_repairs_without_restarting_or_dropping_back_to(self):
        self.closed.update(("alpha", "beta", "gamma"))
        lead = self.new
        config.save_session(self.cfg, "fix-api", lead, [lead],
                            {"reviewers": [lead], "created": self.made + 1, "cwd": "/x/acme", "given": []})
        config.save_session(self.cfg, "fix-cache", lead, [lead],
                            {"created": self.made + 2, "cwd": "/x/acme"})
        config.update_session("fix-cache", workers="damaged", back_to=self.old)
        self.assertIsNone(menu.selection_of(self.cfg, "fix-cache"))
        self.switch.reset_mock()
        over_seen = []

        acts = iter(("enter", "back", "back"))

        def matrix_key(_title, _body, _places, _rows, here, top, *_a, under=(), **_kw):
            over_seen.append([terminal.plain(line).strip() for line in under])
            return next(acts), here, None, top

        with patch.object(menu, "matrix_key", matrix_key), \
                patch.object(orch, "switch_lines", return_value=None), \
                redirect_stdout(io.StringIO()):
            said = menu.apply_defaults(self.cfg, GRID, roles=config.ROLE_EFFORTS)
        damaged = json.loads(config.session_path("fix-cache").read_text())
        self.assertIn("fix-cache:", " ".join(over_seen[1]))
        self.assertIn("workers must be a non-empty list of model names", " ".join(over_seen[1]))
        self.assertEqual((said, over_seen[0], self.switch.call_args_list),
                         ({}, ["1 of 2 sessions + Fable 5.1 xhigh"], []))
        self.assertEqual((config.load_session(self.cfg, "fix-api")["reviewers"],
                          damaged["workers"], damaged.get("back_to")), ([lead, self.old], "damaged", self.old))

    def test_concurrent_edits_after_enter_are_kept(self):
        have, add, other = menu.config_models(self.cfg)[:3]
        self.cfg["defaults"].update(orchestrator=add, workers=[add], reviewers=[have])
        config.save(self.cfg, self.cfg["defaults"])
        for label, before, edit, check in (
            ("builder", {}, {"workers": [have, other]},
             lambda got: self.assertEqual(set(got["workers"]), {have, add, other})),
            ("reviewers", {"reviewers": None}, {"reviewers": [have, other]},
             lambda got: self.assertEqual(got["reviewers"], [have, other])),
            ("back_to", {"orchestrator": add, "back_to": have}, {"orchestrator": other},
             lambda got: self.assertEqual(got.get("back_to"), have)),
        ):
            with self.subTest(label):
                self.seat("gamma")
                config.update_session("gamma", **before)
                def restarting(_cfg, name, *_a, e=edit, **_k):
                    if name == "alpha":
                        config.change_session("gamma", lambda d, _c: {**d, **e})
                self.switch.side_effect = restarting
                self.apply((None, "enter"), roles=("orchestrator", "executor"))
                check(config.session_records()["gamma"])

    def test_change_to_model_already_held_by_every_session_does_not_stop_enter(self):
        have, add, later = menu.config_models(self.cfg)[:3]
        self.cfg["defaults"].update(orchestrator=have, workers=[have, add], reviewers=[have],
                                    continue_with={"workers": [later, add]})
        config.save(self.cfg, self.cfg["defaults"])
        for name in ("alpha", "beta", "gamma"):
            config.update_session(name, continue_with={"workers": [later]})
        def meanwhile():
            cfg = config.load()
            cfg["models"][have]["model"] = "acme-later"
            cfg["models"][later]["model"] = "acme-later-2"
            config.save(cfg)
        drawn, _, taken = self.apply((meanwhile, "enter"), roles=("executor",))
        self.assertEqual((len(drawn), taken), (2, {"alpha", "beta", "gamma"}))

    def test_retry_enter_counts_over_status_without_previous_outcome(self):
        self.switch.return_value = "Claude is signed out"
        counted, acts = [], iter(("enter", "enter", "back", "back"))
        key = lambda _t, _b, _p, _r, here, top, *_a, **_k: (next(acts), here, None, top)
        frame = lambda _n, body=(), *_a, **_k: counted.append("\n".join(map(terminal.plain, body)))
        with patch.object(menu, "matrix_key", key), patch.object(terminal, "frame", frame), \
                redirect_stdout(io.StringIO()):
            menu.apply_defaults(self.cfg, GRID, roles=("orchestrator",))
        self.assertEqual(len(counted), 2)
        self.assertRegex(counted[0], rf"(?m)^ ?3 sessions {config.model_name(self.cfg, self.old)} xhigh → ")
        self.assertRegex(counted[1], rf"(?m)^ ?3 sessions {config.model_name(self.cfg, self.old)} xhigh → ")
        self.assertNotIn("signed out", counted[1])


if __name__ == "__main__":
    unittest.main()
