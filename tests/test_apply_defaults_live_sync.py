"""`a apply to all sessions`' page follows the seats and config.toml on the warm server's word
(`menu._HubWake`): the highlight keeps its row, a seat unticked stays so under a new name and one
made since under its old name comes ticked, and Apply changes the seats its card asked for alone,
by the names they go by then.

Offline: a throwaway HOME, every key read (`menu.matrix_key`) and card answered (`terminal.confirm`)
a script whose steps first do what another process does meanwhile.
"""

from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, handback, menu, orch, terminal, usage  # noqa: E402

NONE = {"no session to apply them to": []}


class ApplyLive(Sandbox):
    def setUp(self):
        super().setUp()
        self.old, self.new = menu.config_models(self.cfg)[:2]
        self.cfg["defaults"].update(orchestrator=self.new, workers=[self.new],
                                    reviewers=[self.old])
        config.save(self.cfg, self.cfg["defaults"])
        self.closed, self.made, self.switch = set(), 0, Mock(return_value=None)
        for target, name, value in (
                (orch, "listing", self.listing), (orch, "switch_orchestrator", self.switch),
                (orch, "switch_lines", lambda *_a: ["/model"]),
                (handback, "redress_seat", Mock()),
                (usage, "held", lambda _cfg: {}), (terminal, "counting", Mock()),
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

    def apply(self, *keys, cards=()):
        """The page opened, each of `keys` -- (what happens first, the act, the row it is on, else
        the highlight's) -- and of `cards` -- what happens while it is up -- answered `Apply`.
        Each draw's rows as text, `›` leading the highlight's; what `a` says; the seats changed."""
        drawn, keys, cards, self.asked = [], iter(keys), iter(cards), []

        def matrix_key(_title, body, places, _rows, here, top, _note, line, *_a, **_kw):
            drawn.append(["›" * (places[at][0] == here) + " ".join(
                terminal.plain(text).replace("›", "").split()) for at, text in enumerate(body)])
            before, act, text = (*next(keys, (None, "back", None)), None)[:3]
            if text:
                here = next(places[at][0] for at, line in enumerate(body) if text in line)
            if before:
                before()
            return act, here, None, top

        def confirm(question, _meaning, _answer, around, _wait):
            def shown():
                around(["card"], "")
                return terminal.frame.call_args.args[1]
            self.asked.append(question)
            before = shown()
            next(cards, lambda: None)()
            self.assertEqual(shown(), before)       # nothing moves under the card
            return True
        with patch.object(menu, "matrix_key", matrix_key), patch.object(terminal, "frame"), \
                patch.object(terminal, "confirm", confirm), redirect_stdout(io.StringIO()):
            said = menu.apply_defaults(self.cfg, lambda: None)
        return drawn, said, {name for name, record in config.session_records().items()
                             if record["workers"] == [self.new]}

    def test_the_rows_groups_and_defaults_follow_and_the_highlight_keeps_its_row(self):
        config.rename_session("beta", self.old)       # a seat named as a model is another row
        old, new = (config.model_name(self.cfg, name) for name in (self.old, self.new))

        def moves():
            config.update_session("alpha", orchestrator=self.new)
            self.seat("delta", self.new)
            self.closed.add("gamma")
            cfg = config.load()             # new seats' orchestrator is now the old one
            cfg["defaults"].update(orchestrator=self.old)
            config.save(cfg, cfg["defaults"])
        drawn, said, taken = self.apply((moves, None, f"■ {self.old}"), (None, "enter"))
        self.assertEqual(drawn, [
            [f"›{old} ■ 3 sessions", "■ alpha", f"■ {self.old}", "■ gamma"],
            [f"{new} ■ 2 sessions", "■ alpha", "■ delta", f"{old} ■ 1 session", f"›■ {self.old}"]])
        self.assertEqual((said, taken), ({}, {"alpha", "delta", self.old}))
        self.assertEqual([call.args[1:3] for call in self.switch.call_args_list],
                         [("alpha", self.old), ("delta", self.old)])

    def test_an_unticked_seat_stays_so_renamed_and_one_made_under_its_name_is_ticked(self):
        def remade():
            config.session_path("beta").unlink()
            self.seat("beta")
        drawn, _, taken = self.apply(
            (None, "space", "beta"), (None, "space", "alpha"),
            (lambda: (config.rename_session("alpha", "omega"), remade()), None), (None, "enter"))
        self.assertEqual(drawn[-1][1:], ["›□ omega", "■ gamma", "■ beta"])
        self.assertEqual(taken, {"beta", "gamma"})

    def test_a_rename_between_the_listing_and_the_records_drops_no_seat(self):
        listing = self.listing

        def renamed(**kw):
            found = listing(**kw)
            if config.session_record("alpha"):
                config.rename_session("alpha", "omega")
            return found
        with patch.object(orch, "listing", renamed):
            drawn, *_ = self.apply()
        self.assertEqual(drawn[0][1:], ["■ omega", "■ beta", "■ gamma"])

    def test_apply_takes_the_seats_confirmed_by_their_names_now_and_no_other(self):
        def meanwhile():
            config.rename_session("alpha", "omega")
            self.closed.add("beta")
            config.session_path("gamma").unlink()
            self.seat("gamma")              # another seat: the card, asked again, leaves it out
            self.seat("delta")
        _, said, taken = self.apply((None, "enter"), cards=[meanwhile])
        self.assertEqual(self.asked, [menu.APPLY_ASK.format(f"{n} sessions") for n in (3, 2)])
        self.assertEqual((said, taken), ({}, {"omega"}))

    def test_the_page_closes_saying_why_once_no_seat_is_left(self):
        drawn, said, _ = self.apply((lambda: self.closed.update(config.session_records()), None))
        self.assertEqual((len(drawn), said), (1, NONE))


if __name__ == "__main__":
    unittest.main()
