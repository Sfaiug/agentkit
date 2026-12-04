"""A menu ak answers itself reads `working` from when it is first read, whatever came before.

Uses `test_key_a_menu_ak_answers_itself_never_reads_needs_you.py`'s fixtures (clock injected):
an answerable menu reads `working` over a hook asking, after an older question or another rule
sharing its ID, or on first sight; a hook asking over no answerable rule stays `needs you`.
"""

import json, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import Hooks, ROOT

READ_AT = (
    "import json, sys; sys.path.insert(0, sys.argv[1]); from agentkit import orch, watch\n"
    "n, t, h = sys.argv[2], float(sys.argv[3]), sys.argv[4] or None; s = orch.find(n)\n"
    "live = watch.live_state(s, harness=h, now=t)\n"
    "print(json.dumps({'live': live, 'wait': watch.ANSWER_WAIT,"
    " 'state': watch.session_state(n, now=t, session=s, live=live, harness=h)}))\n"
)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuAkAnswersReadsWorkingFromFirstReading(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.hooks = Hooks(self.home)

    def record(self, name):
        return json.loads((self.home.path / ".agentkit/state" / f"seat-{name}.json").read_text())

    def read_at(self, name, at, harness="", env=None):
        done = self.home.run(sys.executable, "-c", READ_AT, str(ROOT), name, str(at), harness, env=env)
        self.assertEqual(done.code, 0, done.err)
        return json.loads(done.out)

    def tick_ended(self, began):
        """A tick begun then has ended: past `ANSWER_WAIT`, a menu first read before it is the owner's."""
        self.home.write(".agentkit/state/watch.json", {"tick": {
            "started_at": began, "ended_at": began + 1, "slowest": {"pass": "seat health", "seconds": 0}}})

    def hook_asking(self, name):
        seat = Seat(self.home, name, screen="claude-prompt-pane.txt")
        self.assertEqual(self.hooks.fire("Stop", {}, seat=name, pane=seat, finished=True).code, 0)
        fired = self.hooks.fire("PermissionRequest", {"tool_name": "Bash"}, seat=name, finished=True)
        self.assertEqual(fired.code, 0, fired.err)
        return seat

    def assert_why(self, name, word, authority, answerable):
        done = self.home.ak("orch", "why", name)
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.out.splitlines()[0], f"{name}  {word}")
        self.assertIn(f"authority: {authority}", done.out)
        rec = self.record(name)
        self.assertEqual((rec["word"], rec["answerable"]), (word, answerable))
        return done.out

    def assert_working_menu(self, found, began, rule="asking.limit"):
        live, state = found["live"], found["state"]
        self.assertEqual((live["authority"], live["rule"], live["answerable"], live["began"],
                          state["word"], state["reason"]),
                         ("screen", rule, True, began, "working", "closing a menu ak answers itself"))

    def test_a_limit_menu_over_a_hook_asking_reads_working(self):
        seat = self.hook_asking("acme")
        seat.show("claude-limit-menu-pane.txt")
        out = self.assert_why("acme", "working", "screen  rule: asking.limit", True)
        self.assertIn("reason:    closing a menu ak answers itself", out)

    def test_a_limit_menu_after_an_old_question_and_on_first_sight_reads_working(self):
        seat = Seat(self.home, "beta", screen="claude-question-pane.txt")
        asked = self.read_at("beta", 10_000.0)
        self.assertEqual((asked["live"]["rule"], asked["live"]["answerable"], asked["state"]["word"]),
                         ("asking.question", False, "needs you"))
        seat.show("claude-limit-menu-pane.txt")
        later = 10_000.0 + asked["wait"] + 60.0
        self.assert_working_menu(self.read_at("beta", later), later)
        self.tick_ended(later + 1)
        self.assert_working_menu(self.read_at("beta", later + asked["wait"] - 0.5), later)
        past = self.read_at("beta", later + asked["wait"])
        self.assertEqual((past["live"]["began"], past["state"]["word"]), (later, "needs you"))
        for name, screen in (("gamma", "claude-limit-menu-pane.txt"), ("delta", "claude-question-pane.txt")):
            Seat(self.home, name, screen=screen)
            self.home.write(f".agentkit/state/seat-{name}.json", {"session": name, "opened_at": 10_000.0})
        self.assert_working_menu(self.read_at("gamma", later), later)
        unans = self.read_at("delta", later)
        self.assertEqual((unans["live"]["began"], unans["live"]["answerable"], unans["state"]["word"]),
                         (10_000.0, False, "needs you"))

    def test_different_rules_sharing_an_id_reset_began(self):
        cross = Seat(self.home, "zeta", screen="codex-limit-chooser-pane.txt")
        self.assert_working_menu(self.read_at("zeta", 10_000.0, "codex"), 10_000.0)
        cross.show("grokbuild-limit-free-pane.txt")
        self.assert_working_menu(self.read_at("zeta", 10_300.0, "grokbuild"), 10_300.0)
        rules = ('[[rule]]\nid = "asking.menu"\nstate = "asking"\nrow = "^Question A$"\n'
                 '[[rule]]\nid = "asking.menu"\nstate = "asking"\nrow = "^Menu B$"\nanswer = "Escape"\n'
                 '[[rule]]\nid = "asking.menu"\nstate = "asking"\nrow = "^Menu C$"\nanswer = "0"\n')
        self.home.write("adapters/claude.toml", rules)
        env = {"AGENTKIT_ADAPTER_DIR": str(self.home.path / "adapters")}
        same = Seat(self.home, "eta", screen="Question A\n")
        first = self.read_at("eta", 10_000.0, "claude", env)
        self.assertEqual((first["live"]["answerable"], first["state"]["word"]), (False, "needs you"))
        for screen, at in (("Menu B\n", 10_300.0), ("Menu C\n", 10_600.0)):
            same.show(screen)
            self.assert_working_menu(self.read_at("eta", at, "claude", env), at, "asking.menu")
        self.home.write("adapters/claude.toml", '[[rule]]\nid="working.x"\nstate="working"\nrow="^Other$"\n' + rules)
        self.tick_ended(10_601.0)
        still = self.read_at("eta", 11_000.0, "claude", env)
        self.assertEqual((still["live"]["began"], still["state"]["word"]), (10_600.0, "needs you"))

    def test_a_hook_asking_without_an_answerable_rule_reads_needs_you(self):
        seat = self.hook_asking("eps")
        for screen in ("claude-permission-pane.txt", "claude-question-scrolled-pane.txt"):
            with self.subTest(screen):
                seat.show(screen)
                self.assert_why("eps", "needs you", "hook  rule: PermissionRequest", False)
        later = self.record("eps")["began"] + 3600.0
        seat.show("claude-limit-menu-pane.txt")
        found = self.read_at("eps", later)
        self.assertGreater(3600.0, found["wait"])
        self.assert_working_menu(found, later)


if __name__ == "__main__":
    unittest.main()
