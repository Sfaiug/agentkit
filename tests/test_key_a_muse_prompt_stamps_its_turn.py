"""A Muse prompt stamps its seat's turn in its stop file and does nothing else.

Where Muse's schema names `userPromptSubmit`, `adapters/muse.sh` hooks `UserPromptSubmit` in both
a seat's launch line and Muse's settings file, waited on (not `async`).  Hearing that event in a
seat writes `stop-<seat>.json` as `looker.prompted` does first, prints nothing, writes no hook
fact and leaves `ak orch why` reading the seat as before.  Where Muse's schema omits
`userPromptSubmit` (or `notification`), neither the launch line nor settings hooks it.
"""

import json, shlex, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import PANE
from fixtures.akterm import Terminal
from fixtures.hookdrive import adapter
from test_key_muse_hooks import FILE, FIXTURES, MUSE, SCHEMA, ours, settings

WITH_PROMPT = '{"hook_event": {"enum": ["stop", "notification", "userPromptSubmit"]}}'
NO_NOTIFICATION = '{"hook_event": {"enum": ["userPromptSubmit"]}}'
# Muse 1.4.25, 28 Nov 2026: its UserPromptSubmit hook payload whole.
PROMPT = {
    "hook_event_name": "UserPromptSubmit", "prompt": "say hi",
    "cwd": "/home/acme/code/acme", "session_id": "01a2237d-6f3f-7d43-b79c-30db444dc81f",
    "transcript_path": None, "turn_id": "01a2237d-77a0-70d0-8d6b-e33f8438a146",
    "model": "muse-spark-1.3", "model_provider": "meta", "permission_mode": "default",
}


def install_fake(home, schema):
    home.fake("muse", MUSE.format(root=shlex.quote(str(home.root)),
                                  python=shlex.quote(sys.executable),
                                  pane=shlex.quote(str(PANE))))
    (home.root / "schema.json").write_text(schema)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MusePromptStampsTurn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        install_fake(cls.home, WITH_PROMPT)
        (cls.home.root / "question.txt").write_text(
            (FIXTURES / "muse-prompt-pane.txt").read_text())
        argv = cls.home.root / "argv-acme.json"
        term = Terminal(cls.home, "orch", "acme", "--model", "spark", "--workers", "spark",
                        size=(120, 40))
        deadline = time.monotonic() + 60
        while not argv.exists() or not argv.read_text().endswith("]"):
            if time.monotonic() > deadline:
                raise AssertionError(f"no muse started:\n{term.screen()}")
            time.sleep(0.05)
        cls.hooks = settings(json.loads(argv.read_text()))

    def test_prompt_stamps_stop_file_prints_nothing_and_leaves_why_unchanged(self):
        state = self.home.path / ".agentkit/state"
        stop_file, fact_file = state / "stop-acme.json", state / "hook-acme.json"
        for path in (stop_file, fact_file):
            path.unlink(missing_ok=True)
        def why():
            done = self.home.ak("orch", "why", "acme")
            self.assertEqual(done.code, 0, done.err)
            return [line for line in done.out.splitlines() if not line.startswith("  since:")]

        before_why = why()
        hooks = [h for g in self.hooks["UserPromptSubmit"] for h in g["hooks"]]
        self.assertTrue(hooks and all("async" not in h for h in hooks))

        before = time.time()
        for hook in hooks:
            done = self.home.run("sh", "-c", hook["command"], input=json.dumps(PROMPT))
            self.assertEqual((done.code, done.out, done.err), (0, "", ""))
        after = time.time()

        stamp = json.loads(stop_file.read_text())
        at = stamp.get("turn")
        self.assertEqual(stamp, {"session": "acme", "turn": at, "blocks": 0})
        self.assertTrue(isinstance(at, (int, float)) and not isinstance(at, bool))
        self.assertTrue(before <= at <= after, (before, at, after))
        self.assertFalse(fact_file.exists())
        self.assertEqual(why(), before_why)

        # A second prompt advances the stamp; outside a seat or in a worker writes nothing.
        done = self.home.run("sh", "-c", hooks[0]["command"], input=json.dumps(PROMPT))
        self.assertEqual((done.code, done.out), (0, ""), done.err)
        second = json.loads(stop_file.read_text())
        self.assertGreater(second["turn"], at)
        for seat, env in ((None, None), ("acme", {"AK_RUN_ROLE": "worker"})):
            ignored = adapter(self.home, "muse", "hook", payload=PROMPT, seat=seat, env=env)
            self.assertEqual((ignored.code, ignored.out), (0, ""), ignored.err)
        self.assertEqual(json.loads(stop_file.read_text()), second)

    def test_launch_line_and_settings_follow_the_schema(self):
        for schema, has_prompt, has_stop in ((WITH_PROMPT, True, True), (SCHEMA, False, True),
                                             (NO_NOTIFICATION, False, False)):
            with self.subTest(schema=schema), Home() as home:
                install_fake(home, schema)
                rules = home.write("rules.md", "rules\n")
                line = adapter(home, "muse", "interactive", "muse-spark-1.3", "minimal",
                               seat="beta", env={"AGENTKIT_RULEBOOK": str(rules)})
                self.assertEqual(line.code, 0, line.err)
                launched = settings(shlex.split(line.out))
                self.assertEqual(("UserPromptSubmit" in launched, "Stop" in launched),
                                 (has_prompt, has_stop))
                if has_prompt:
                    self.assertNotIn("async", launched["UserPromptSubmit"][0]["hooks"][0])
                path = home.path / FILE
                path.unlink(missing_ok=True)
                done = adapter(home, "muse", "hooks", seat=None)
                self.assertEqual(done.code, 0, done.err)
                if has_stop:
                    written = json.loads(path.read_text())["hooks"]
                    self.assertEqual(written.get("UserPromptSubmit"),
                                     [ours("UserPromptSubmit")] if has_prompt else None)
                    self.assertIn("Stop", written)
                else:
                    self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
