"""`a apply to all sessions`' page follows the seats and config.toml on the warm server's word
(`menu._HubWake`): the highlight keeps its row, a seat unticked stays so under a new name and one
made since under its old name comes ticked, and Enter changes only the seats ticked,
by the names they go by then.

Offline: a throwaway HOME, every key read (`menu.matrix_key`) scripted to first do what
another process does meanwhile.
"""

from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, handback, menu, orch, terminal, usage, watch  # noqa: E402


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
                (usage, "held", Mock()), (terminal, "counting", Mock()),
                (terminal, "utf8", lambda: True), (menu, "_held", (self.cfg, menu.NOT_READ))):
            self.stack.enter_context(patch.object(target, name, value))
        for name in ("alpha", "beta", "gamma"):
            self.seat(name)

    def seat(self, name, model=None):
        """A seat made now under `name`, its record new whoever had the name before."""
        self.made += 1
        config.save_session(self.cfg, name, model or self.old, [self.old],
                            {"created": self.made, "cwd": "/x/acme"})

    def listing(self, reconcile=True):
        self.assertFalse(reconcile)
        return [{"name": name, "closed": name in self.closed} for name, _ in sorted(
            config.session_records().items(), key=lambda item: item[1]["created"])]

    def apply(self, *keys):
        """The page opened, each key given as (what happens first, act, optional row).
        Each draw's rows as text, `›` leading the highlight's; what `a` says; the seats changed."""
        drawn, keys = [], iter(keys)

        def matrix_key(_title, body, places, _rows, here, top, *_a, **_kw):
            drawn.append(["›" * (places[at][0] == here) + " ".join(
                terminal.plain(text).replace("›", "").split()) for at, text in enumerate(body)])
            before, act, text = (*next(keys, (None, "back", None)), None)[:3]
            if text:
                here = next(places[at][0] for at, line in enumerate(body) if text in line)
            if before:
                before()
            return act, here, None, top

        with patch.object(menu, "matrix_key", matrix_key), redirect_stdout(io.StringIO()):
            said = menu.apply_defaults(self.cfg, lambda: None)
        return drawn, said, {name for name, record in config.session_records().items()
                             if record["workers"] == [self.new]}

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
        drawn, said, taken = self.apply((moves, None, f"■ {self.old}"), (None, "enter"))
        self.assertEqual(drawn, [
            [f"›{old} ■ 3 sessions", "■ alpha", f"■ {self.old}", "■ gamma"],
            [f"{new} ■ 2 sessions", f"›■ {self.old}", "■ delta", f"{old} ■ 1 session", "■ gamma"]])
        self.assertEqual((said, taken), ({}, {self.old, "delta", "gamma"}))
        self.assertEqual([call.args[1:3] for call in self.switch.call_args_list],
                         [(self.old, self.old), ("delta", self.old)])

    def test_an_unticked_seat_stays_so_renamed_and_one_made_under_its_name_is_ticked(self):
        def meanwhile():
            config.rename_session("alpha", "omega")
            self.seat("beta")
        drawn, _, taken = self.apply((None, "space", "beta"), (None, "space", "alpha"),
                                     (meanwhile, None), (None, "enter"))
        self.assertEqual(drawn[-1][1:], ["›□ omega", "■ gamma", "■ beta"])
        self.assertEqual(taken, {"beta", "gamma"})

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


if __name__ == "__main__":
    unittest.main()
