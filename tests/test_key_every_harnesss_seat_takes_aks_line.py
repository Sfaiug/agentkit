"""The live suite opens a seat of every harness and proves it takes ak's line: check 6h.

Block 6h's own lines, cut from tests/smoke.sh with the helpers it calls, run in an answer-key
Home whose adapters are fakes (AGENTKIT_ADAPTER_DIR).  Claude's and Muse's open seats on
tests/fixtures/akpane.py: Claude's shows its prompt and, once a line is entered there, its
working screen until the second, then its prompt, a question and its prompt again. Muse's shows only
its working screen. Once it appears the probe needs just one look to fail there.
Every other harness's manifest names a program at a path nothing is at, whatever this host has
installed.  Fable is the first model the config offers of Claude, Opus its next.
Which seats run side by side is proved on the block alone, its helpers and host readings faked.
"""

import json
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
FIXTURES = TESTS / "fixtures"
sys.path.insert(0, str(TESTS))
from fixtures.akbin import AK, REAL_TMUX, Home  # noqa: E402
import suite_shares  # noqa: E402

SMOKE = (TESTS / "smoke.sh").read_text()
# Muse never advances. Give its fake terminal the probe's two minutes to paint the working
# frame, then let the real probe judge it once instead of waiting two minutes for a prompt.
MUSE_PROBE = """
python3() {
  if [[ ${1-} == "$REPO/tests/probe_seat.py" && ${HARNESS-} == muse ]]; then
    local pane end=$((SECONDS + 120))
    while ((SECONDS < end)) && pane=$(tm capture-pane -p -t "=$2:") && [[ $pane != *"◇ Thinking"* ]]; do
      sleep 0.1
    done
    set -- "$@" --wait 0
  fi
  command python3 "$@"
}
"""
BLOCK = SMOKE[SMOKE.index("# --- 6h:"):SMOKE.index("# --- 6e:")]
# the helpers block 6h calls, and the block itself
SCRIPT = "\n".join(["set -uo pipefail",
                    SMOKE[SMOKE.index("tm()  {"):SMOKE.index('echo "workdir: $WORK"')],
                    SMOKE[SMOKE.index("model_unavailable()"):SMOKE.index("reprobe()")],
                    SMOKE[SMOKE.index("spent_until()"):SMOKE.index("skip_refused()")],
                    MUSE_PROBE,
                    BLOCK])
# Block 6h alone: `log` takes each event in order, and a probe runs PROBE_<model>, then exits it.
ALONE = """
set -uo pipefail
NPASS=0 NFAIL=0
skip_spent() { eval "${CHECKING-}"; [[ $2 == spent* ]]; }
ok_call() { echo "pass $*"; NPASS=$((NPASS + 1)); }
no() { echo "fail $*"; NFAIL=$((NFAIL + 1)); }
newseat() { echo "open $2" >>log; }
ak() { echo "stop $3" >>log; }
tm() { [[ $1 == kill-session ]] && echo "kill $3" >>log; [[ $3 == "=${STUCK-}" ]]; }
await() {   # until the log holds this line
  local end=$((SECONDS + 60))
  until grep -qx "$1" log; do ((SECONDS < end)) || return 1; sleep 0.05; done
}
python3() {
  [[ $1 == "$REPO/tests/probe_seat.py" ]] || { command python3 "$@"; return; }
  local act="PROBE_$HARNESS" rc
  echo "said by $HARNESS"
  eval "${!act-}"; rc=$?
  echo "done $2" >>log
  return "$rc"
}
""" + BLOCK + """
echo "counts $NPASS $NFAIL"
"""
PROMPT = "claude-prompt-pane.txt"
WORKING = "claude-working-pane.txt"
SEATS = {"claude": PROMPT, "muse": "muse-working-pane.txt"}    # the screen each seat opens on
# Claude's, one a line entered: the fourth Enter picks the first option of the third line's card
TURN = (WORKING, PROMPT, "claude-2.1.341-question-pane.txt", PROMPT)
ABSENT = ("codex", "grokbuild", "antigravity", "opencode")      # whose program is not there


def show(screen, name):
    """Put fixture `name` in a pane's screen file whole, as its harness's next frame."""
    swap = screen.with_suffix(".swap")
    swap.write_bytes((FIXTURES / name).read_bytes())
    swap.replace(screen)


class SeatCheck:
    """Block 6h run on fake adapters, for each test case that inherits it."""

    def adapters(self, home, seats=SEATS, pane=()):
        """The fake adapters: a seat on akpane.py for each of `seats`, given `pane` as its last
        words, and for every other harness of SEATS and ABSENT a manifest whose program is a
        path nothing is at."""
        adapters, panes = home.root / "adapters", home.root / "panes"
        adapters.mkdir()
        panes.mkdir()
        for name, screen in seats.items():
            command = shlex.join(["sh", "-c", 'cp "$1" "$3" && shift && exec "$0" "$@"',
                                  sys.executable, str(FIXTURES / screen),
                                  str(FIXTURES / "akpane.py"), str(panes / f"{name}.txt"),
                                  str(panes / f"{name}.typed"), *pane])
            adapter = adapters / f"{name}.sh"
            adapter.write_text("#!/bin/sh\ncase $1 in\n  auth) echo 'a fake login'; exit 0 ;;\n"
                               f"  interactive) echo {shlex.quote(command)}; exit 0 ;;\n"
                               "esac\nexit 2\n")
            adapter.chmod(0o755)
        for harness in [*ABSENT, *SEATS.keys() - seats.keys()]:
            (adapters / f"{harness}.toml").write_text(
                f'[update]\nversion = ["{home.root / "absent" / harness}"]\n')
        return adapters

    def turn(self, home, stop, frames):
        """Show Claude's seat the next of `frames` at each line entered."""
        screen, entered = home.root / "panes/claude.txt", home.root / "panes/claude.typed.lines"
        for count, frame in enumerate(frames, 1):
            while not entered.exists() or len(entered.read_text().splitlines()) < count:
                if stop.wait(0.05):
                    return
            show(screen, frame)

    def check(self, home, frames=TURN, **env):
        """Run block 6h in `home`, the labels it fails written to `home.root / "failed"`."""
        stop = threading.Event()
        self.addCleanup(stop.set)
        threading.Thread(target=self.turn, args=(home, stop, frames)).start()
        return home.run("/bin/bash", "-c", SCRIPT, timeout=600, env={
            "REPO": str(REPO), "WORK": str(home.root / "work"),
            "SMOKE_CALLER_HOME": str(home.path), "AK_LIVE_FAILED": str(home.root / "failed"),
            "PATH": f"{Path(AK).parent}:{home.env['PATH']}", **env})


class SeatsSideBySide(unittest.TestCase):
    def alone(self, seats, cpus=4, free=4000, **env):
        """Block 6h on `seats`, (harness, provider, seat) each: its run and its log's lines."""
        with tempfile.TemporaryDirectory() as root:
            kit = Path(root, "agentkit")
            kit.mkdir()
            models = {name: {"harness": name, "provider": who} for name, who, _ in seats}
            names = {f"smoke-{name}": seat for name, _, seat in seats}
            for module, text in {
                    "__init__": "", "contract": "def spent_until(*_): return False",
                    "config": f"def load(): return {{'models': {models!r}}}\n"
                              "def offered(cfg): return list(cfg['models'])\n"
                              "def min_free_mb(): return 300",
                    "host": f"def cpu_count(): return {cpus}\n"
                            f"def memory_mb(name): return {{'MemAvailable': {free}}}[name]",
                    "orch": f"session_name = {names!r}.get"}.items():
                (kit / f"{module}.py").write_text(text)
            done = subprocess.run(
                ["/bin/bash", "-c", ALONE], cwd=root, text=True, capture_output=True, timeout=300,
                start_new_session=True,
                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "REPO": root, "WORK": root,
                     "HOME": root, "SMOKE_CALLER_HOME": root, **env})
            return done, Path(root, "log").read_text().splitlines()

    THREE = (("alpha", "one", "a"), ("beta", "two", "b"), ("gamma", "three", "c"))

    def most_open(self, log):
        """The most seats open at once: each from its `open` to its second `stop`."""
        now = most = 0
        for line in log:
            now += {"open": 2, "stop": -1}.get(line.split()[0], 0)
            most = max(most, now)
        return (most + 1) // 2

    def test_two_seats_at_most_run_side_by_side_and_each_reports_once(self):
        # Alpha and beta each wait for the other; a spent seat between them is no seat.
        seats = (self.THREE[0], ("spent", "four", "s"), *self.THREE[1:])
        done, log = self.alone(seats, PROBE_alpha="await 'open b'", PROBE_beta="await 'open a'",
                               PROBE_gamma="(exit 81)")
        said = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, said)
        self.assertEqual([line.split(":")[0] for line in done.stdout.splitlines()],
                         ["pass 6h alpha", "pass 6h beta", "fail 6h.after-enter gamma",
                          "counts 2 1"], said)
        self.assertIn("gamma: said by gamma (exit 81)", done.stdout)
        self.assertEqual(self.most_open(log), 2, log)
        for seat in "abc":
            self.assertEqual([line.split()[0] for line in log if line.endswith(f" {seat}")],
                             ["open", "done", "stop", "stop"], log)

    def test_seats_run_one_by_one_without_room_or_apart(self):
        for why, seats, host in (
                ("one processor", self.THREE, {"cpus": 1}),
                ("little memory", self.THREE, {"free": 2000}),
                ("unknown memory", self.THREE, {"free": None}),
                ("one provider", [(name, "one", seat) for name, _, seat in self.THREE], {}),
                ("one name, a provider's empty", [("alpha", "one", "a"), ("beta", "", "a"),
                                                  ("gamma", "three", "a")], {}),
                ("one name", [(name, who, "a") for name, who, _ in self.THREE], {})):
            with self.subTest(why):
                done, log = self.alone(seats, **host, PROBE_beta="(exit 80)")
                self.assertEqual(self.most_open(log), 1, log)
                self.assertIn("fail 6h.before-enter beta: said by beta (exit 80)", done.stdout)
                self.assertIn("counts 2 1", done.stdout, done.stderr)

    def test_beside_another_a_seat_is_asked_again_and_cleared_as_alone(self):
        done, log = self.alone(self.THREE[:2], STUCK="b", PROBE_beta="await 'open a'; (exit 75)",
                               PROBE_alpha="await 'open b'; [ -e again ] || { >again; (exit 75); }")
        self.assertIn("pass 6h alpha: ", done.stdout, done.stderr)
        self.assertIn("fail 6h beta: said by beta (exit 75); seat b or its record is still there",
                      done.stdout)
        self.assertEqual([log.count(line) for line in ("open a", "stop a", "open b", "stop b",
                                                       "kill =b", "kill =a")],
                         [2, 4, 1, 2, 1, 0], log)

    def test_a_stopped_probe_is_waited_for_under_job_control(self):
        done, log = self.alone(self.THREE[:2], SHELLOPTS="monitor", PROBE_alpha=(
            "sh -c 'echo $PPID >pid'; read -r p <pid; "   # BASHPID is not in macOS's bash
            "(sleep 0.3; kill -CONT $p) & kill -STOP $p; (exit 80)"))
        self.assertIn("fail 6h.before-enter alpha: said by alpha (exit 80)", done.stdout, log)

    def test_a_signal_ends_the_suite_after_every_seat_is_stopped(self):
        # To the suite alone or its whole group, while it waits for a probe or checks the next.
        beside = {"PROBE_alpha": "await 'open b'; await signalled; (exit 81)"}
        tell = "echo signalled >>log; kill -TERM -- "
        probing = "(echo probing >>log; sleep 60)"
        checking = "[[ $2 != gamma ]] || { await '%s'; " + tell + "%s; }"
        # A probe in parentheses dies of the group's signal, as the real one does.
        for why, env, verdicts in (
                ("waiting", {**beside, "PROBE_beta": tell + "$$; sleep 0.5"},
                 ["fail 6h.after-enter alpha", "fail 6h beta"]),
                ("waiting, the group", {"PROBE_alpha": probing,
                                        "PROBE_beta": "(await probing; " + tell + "-$$; sleep 60)"},
                 []),
                ("checking", {"CHECKING": checking % ("stop b", "$$"), "PROBE_beta": "(exit 81)"},
                 ["pass 6h alpha", "fail 6h.after-enter beta"]),
                ("checking, after a probe was killed",
                 {"CHECKING": checking % ("stop b", "$$"), "PROBE_beta": "sh -c 'kill -TERM $$'"},
                 ["pass 6h alpha", "fail 6h beta"]),
                ("checking, the group", {"CHECKING": checking % ("probing", "-$$"),
                                         "PROBE_beta": probing}, ["pass 6h alpha"])):
            with self.subTest(why):
                done, log = self.alone(self.THREE, STUCK="b", **env)
                said = done.stdout + done.stderr
                self.assertEqual(done.returncode, -signal.SIGTERM, said)
                self.assertEqual([log.count(f"stop {seat}") for seat in "abc"], [2, 2, 0], log)
                self.assertEqual(log.count("kill =b"), 1, log)
                self.assertEqual([line.split(":")[0] for line in done.stdout.splitlines()
                                  if line[0] != " "], verdicts, said)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EveryHarnesssSeatTakesAksLine(SeatCheck, unittest.TestCase):
    def test_each_harness_passes_fails_or_skips_alone_and_leaves_no_seat(self):
        with Home() as home:
            done = self.check(home, AGENTKIT_ADAPTER_DIR=str(self.adapters(home)))
            said = done.out + done.err
            lines = done.out.splitlines()
            self.assertIn("PASS  6h claude: fable's seat took ak's longest line", done.out, said)
            muse = [line for line in lines if line.startswith(("PASS  6h muse", "FAIL  6h muse"))]
            self.assertEqual(len(muse), 1, said)
            self.assertTrue(muse[0].startswith("FAIL  6h muse: step 1: did not read at_prompt "
                                               "with an empty composer"), said)
            self.assertIn("state='working'", muse[0])
            for name in ABSENT:
                with self.subTest(harness=name):
                    skipped = [line for line in lines if line.startswith(f"SKIP  6h {name}: ")]
                    self.assertEqual(len(skipped), 1, said)
                    self.assertIn("is not installed", skipped[0])
                    self.assertIn("not on this host", skipped[0])
            self.assertEqual((home.root / "failed").read_text().splitlines(), ["6h muse"])
            for model in ("fable", "spark"):
                with self.subTest(seat=model):
                    self.assertNotEqual(home.tmux("has-session", "-t", f"=smoke-{model}").code, 0)
                    self.assertFalse(
                        (home.path / f".agentkit/state/session-smoke-{model}.json").exists())

    def test_a_harness_whose_first_model_is_spent_opens_its_next(self):
        with Home() as home:
            # Anthropic lent by name, read only there: the usual login, which an inherited
            # SMOKE_LOGIN would name, reads nothing spent, and a seat runs on the lent one.
            config = home.path / ".agentkit/config.toml"
            config.write_text(config.read_text().replace(
                "[providers.anthropic]\n", '[providers.anthropic]\naccounts = ["acme"]\n'))
            adapters = str(self.adapters(home, {"claude": PROMPT}))
            self.reading(home, week=10)
            done = self.check(home, AGENTKIT_ADAPTER_DIR=adapters, SMOKE_LOGIN="usual")
            said = done.out + done.err
            self.assertIn("PASS  6h claude: opus's seat took ak's longest line", done.out, said)
            self.assertFalse([line for line in done.out.splitlines()
                              if line.startswith("SKIP  6h claude")], said)
            for model in ("fable", "opus"):
                with self.subTest(seat=model):
                    self.assertNotEqual(home.tmux("has-session", "-t", f"=smoke-{model}").code, 0)
                    self.assertFalse(
                        (home.path / f".agentkit/state/session-smoke-{model}.json").exists())

            self.reading(home, week=100)
            done = self.check(home, AGENTKIT_ADAPTER_DIR=adapters, SMOKE_LOGIN="usual")
            said = done.out + done.err
            claude = [line for line in done.out.splitlines() if line.startswith("SKIP  6h claude")]
            self.assertEqual(len(claude), 1, said)
            self.assertIn("required model fable has a spent anthropic window", claude[0])

    def test_a_line_ak_puts_off_is_asked_of_one_more_new_seat(self):
        for off, entered, verdict in (
                (1, 5, "PASS  6h claude: fable's seat took ak's longest line"),
                (2, 2, "FAIL  6h claude: step 4: could not read the composer (exit 75)")):
            with self.subTest(put_off=off), Home() as home:
                adapters = str(self.adapters(home, {"claude": PROMPT}))
                # a working screen with no composer to read, where ak puts a line off
                bare = home.root / "bare.txt"
                bare.write_text((FIXTURES / WORKING).read_text().replace("❯", " "))
                done = self.check(home, (bare,) * off + TURN, AGENTKIT_ADAPTER_DIR=adapters)
                self.assertIn(verdict, done.out, done.err)
                lines = (home.root / "panes/claude.typed.lines").read_text().splitlines()
                self.assertEqual(len(lines), entered, lines)

    def test_a_first_line_left_unsent_says_whether_its_enter_went(self):
        with Home() as home:
            # A composer mark absent from the screen: the line never shows there, so no Enter.
            adapters = str(self.adapters(home, {"claude": PROMPT}, ["never-drawn"]))
            done = self.check(home, (), AGENTKIT_ADAPTER_DIR=adapters)
            self.assertIn("FAIL  6h.before-enter claude: step 2: ", done.out, done.err)
            self.assertEqual((home.root / "failed").read_text(), "6h.before-enter claude\n")
            self.assertFalse((home.root / "panes/claude.typed.lines").exists())
            line = (home.root / "panes/claude.typed").read_text()
        with Home() as home:
            # The Enter is taken, and the screen it brings still holds the line.
            held = (FIXTURES / PROMPT).read_text().replace("❯", f"❯ {line}", 1)
            asks = home.write("asks.json", {line: held})
            adapters = str(self.adapters(home, {"claude": PROMPT}, ["❯", str(asks)]))
            done = self.check(home, (), AGENTKIT_ADAPTER_DIR=adapters)
            self.assertIn("FAIL  6h.after-enter claude: step 2: ", done.out, done.err)
            self.assertEqual((home.root / "failed").read_text(), "6h.after-enter claude\n")

    def reading(self, home, week):
        """The suite's usage reading: login acme's week of Anthropic `week`% used, Fable's own cap
        in it spent."""
        meters = [{"name": "weekly", "used": week},
                  {"name": "weekly_scoped", "scope": "Fable", "used": 100}]
        day = int(time.time()) + 86400
        work = home.root / "work"
        work.mkdir(exist_ok=True)
        (work / "usage-real.json").write_text(json.dumps({"providers": {"anthropic": {"accounts": {
            "acme": {"meters": [{**meter, "resets_at": day, "window_secs": 7 * 86400}
                                for meter in meters]}}}}}))

    def test_6h_is_a_live_check_that_makes_a_model_call(self):
        self.assertIn("6h", suite_shares.LIVE_CHECKS & suite_shares.MODEL_CALLS)


if __name__ == "__main__":
    unittest.main()
