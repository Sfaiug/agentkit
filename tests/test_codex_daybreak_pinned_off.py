"""Every Codex launch pins Daybreak off, so the login's config.toml never stops a run starting, and
a worker's turn gets none of its owner's connected tools, which a seat keeps.

Codex 0.179.0 exits 1 at launch on a model without Daybreak while config.toml says
`daybreak = true`.  The Home's fake `codex` logs each argv a worker turn hands it, and a seat's
launch line is read as printed, so no real Codex runs.
"""

from pathlib import Path
import shlex
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from fixtures.akbin import LOG, Home  # noqa: E402

ADAPTER = str(TESTS.parent / "adapters/codex.sh")
PIN = ("-c", "daybreak=false")
UNCONNECTED = {("--disable", "apps"), ("--disable", "plugins"),
               *(("-c", f"mcp_servers.{name}.enabled=false") for name in ("browser", "two words"))}
CONNECTED = LOG + """[ "$1" != mcp ] || echo '[{{"name": "browser"}}, {{"name": "two words"}}]'\n"""


def pairs(words):
    return list(zip(words, words[1:]))


class CodexDaybreakPinnedOff(unittest.TestCase):
    def test_a_first_and_a_resumed_worker_turn_run_with_daybreak_off(self):
        with Home() as home:
            home.refuse("codex", CONNECTED)
            prompt = home.write("prompt.md", "Fix the api.\n")
            for sid in ((), ("thread-1",)):
                home.run(ADAPTER, "run", "acme-model", "high", str(home.path), str(prompt),
                         str(home.path / "out"), *sid)
            first, resumed = (argv for argv in home.calls("codex") if argv[0] == "exec")
            self.assertEqual(first[:2], ["exec", "-m"])
            self.assertEqual(resumed[:3], ["exec", "resume", "thread-1"])
            for argv in (first, resumed):
                self.assertLessEqual({PIN, *UNCONNECTED}, set(pairs(argv)), argv)

    def test_no_turn_runs_where_codex_does_not_say_what_is_connected(self):
        with Home() as home:
            for answer in ("exit 1\n", "echo no servers yet\n"):
                home.refuse("codex", LOG + answer)
                done = home.run(ADAPTER, "run", "acme-model", "high", str(home.path),
                                str(home.write("prompt.md", "Fix the api.\n")), str(home.path / "out"))
                self.assertEqual(done.code, 2, done.err)
            self.assertEqual({argv[0] for argv in home.calls("codex")}, {"mcp"})

    def test_a_seats_launch_line_runs_codex_with_daybreak_off(self):
        with Home() as home:
            rulebook = home.write("rules.md", "Follow the owner's task.\n")
            done = home.run(ADAPTER, "interactive", "acme-model", "high",
                            env={"AGENTKIT_RULEBOOK": str(rulebook)})
            self.assertEqual(done.code, 0, done.err)
            words = shlex.split(done.out)
            codex = words[pairs(words).index(("--", "codex")):]
            self.assertIn(PIN, pairs(codex), done.out)
            self.assertFalse(UNCONNECTED & set(pairs(codex)), done.out)


if __name__ == "__main__":
    unittest.main()
