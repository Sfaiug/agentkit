"""A Muse turn refused for its usage limit settles its seat and parks its login at once.

Muse 1.4.25 ends a refused turn in `StopFailure` (never `Stop`), carrying `last_assistant_message`
with the provider's 429 refusal, and keeps no error record of its own.  Where Muse's schema names
`stopFailure`, `adapters/muse.sh` hooks `StopFailure` in a seat's launch line and Muse's settings
file (waited on, not `async`) and handles it alongside `Stop`; `adapters/muse.toml` marks it
`failed` so `watch.hook_look` settles the seat at once, and `seat_account` reads the failed turn's
fact words where that fact is the seat's last and no prompt was stamped after it.  Black-box: a
Muse seat opened as tests/test_key_muse_hooks.py opens one, on a provider with one login and an
empty composer pane.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akpane import stamp as frame_stamp
from fixtures.akseat import PANE
from fixtures.akterm import Terminal
from fixtures.hookdrive import _drained, adapter
from test_key_muse_hooks import FILE, FIXTURES, MUSE, SCHEMA, STOPPED, ours, settings

WITH_FAILURE = '{"hook_event": {"enum": ["stop", "notification", "stopFailure", "userPromptSubmit"]}}'
NO_NOTIFICATION = '{"hook_event": {"enum": ["stopFailure"]}}'
FINE = {"mem_total_mb": 16000, "cpus": 8, "load": 0.1, "free_mb": 12000}


def install_fake(home, schema):
    home.fake("muse", MUSE.format(root=shlex.quote(str(home.root)),
                                  python=shlex.quote(sys.executable), pane=shlex.quote(str(PANE))))
    (home.root / "schema.json").write_text(schema)


def refusal(until):
    """Muse 1.4.25's StopFailure payload on a 429 usage limit, resetting at `until`."""
    stamp = datetime.fromtimestamp(until, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "hook_event_name": "StopFailure",
        "error": "rate_limit",
        "error_details": f"You've hit your usage limit. Your limit resets at {stamp}.",
        "last_assistant_message": (
            f"API error 429: You've hit your usage limit. Your limit resets at {stamp}."
            " (rate_limit_error)"),
        "cwd": "/home/acme/code/acme",
        "session_id": "01a2237d-6f3f-7d43-b79c-30db444dc81f",
        "transcript_path": None,
        "turn_id": "01a2237d-77a0-70d0-8d6b-e33f8438a146",
        "model": "muse-spark-1.3",
        "model_provider": "meta",
        "permission_mode": "default",
    }


def _tty_size(path):
    """The (columns, lines) of the harness's inner tty, or None until it can be read."""
    if not path:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    except OSError:
        return None
    try:
        size = os.get_terminal_size(fd)
        return size.columns, size.lines
    except OSError:
        return None
    finally:
        os.close(fd)


def open_seat(home, name="acme"):
    """Open a Muse seat on a single-login `meta` provider with an empty composer and room."""
    akconfig.write(home, ["spark"])
    install_fake(home, WITH_FAILURE)
    # Start on a non-prompt screen so the composer cannot be published before the startup attach
    # resizes the pane and its wrapper's inner tty; only then swap in the prompt and wait for its
    # full frame and automatic look to settle.
    question = home.root / "question.txt"
    question.write_text("starting\n")
    home.write(".config/muse/auth.json", {"providers": {"meta": {"api_key": "acme-key"}}})
    now = time.time()
    meters = [
        {"name": "window", "used": 10, "window_secs": 18000, "resets_at": now + 10800},
        {"name": "weekly", "used": 20, "window_secs": 604800, "resets_at": now + 3 * 86400},
    ]
    reading = {"provider": "meta", "meters": meters, "error": None, "fetched_at": now}
    home.write(".agentkit/state/usage-meta-probe.json", reading)
    home.write(".agentkit/state/usage.json", {
        "fetched_at": now, "reset_checked_at": now, "providers": {"meta": reading}})
    home.write(".agentkit/state/gc.json", {"started_at": now})
    argv = home.root / f"argv-{name}.json"
    term = Terminal(home, "orch", name, "--model", "spark", "--workers", "spark", size=(120, 40))
    deadline = time.monotonic() + 60
    while not argv.exists() or not argv.read_text().endswith("]"):
        if time.monotonic() > deadline:
            raise AssertionError(f"no muse started for {name}:\n{term.screen()}")
        time.sleep(0.05)
    while True:
        shown = home.tmux(
            "display-message", "-p", "-t", f"={name}:",
            "#{session_attached}\t#{pane_width}\t#{pane_height}\t#{@ak_input_tty}")
        parts = shown.out.rstrip("\n").split("\t") if shown.code == 0 else []
        if (len(parts) == 4 and parts[0] == "1" and parts[1] == "120"
                and _tty_size(parts[3]) == (int(parts[1]), int(parts[2]))):
            break
        if time.monotonic() > deadline:
            raise AssertionError(
                f"{name} never attached and resized ({shown.out!r}):\n{term.screen()}")
        time.sleep(0.05)
    prompt = (FIXTURES / "muse-prompt-pane.txt").read_bytes()
    before = question.stat().st_mtime_ns
    swap = home.root / "question.swap"
    swap.write_bytes(prompt)
    swap.replace(question)
    if question.stat().st_mtime_ns == before:
        os.utime(question, ns=(before + 1, before + 1))
    want_title = frame_stamp(prompt, 0)
    seat = home.path / f".agentkit/state/seat-{name}.json"
    while True:
        try:
            seen = json.loads(seat.read_text())
        except (OSError, ValueError):
            seen = {}
        title = home.tmux("display-message", "-p", "-t", f"={name}:", "#{pane_title}").out.strip()
        if title == want_title and seen.get("word_from") == ["at_prompt", "prompt.composer", ""]:
            break
        if time.monotonic() > deadline:
            raise AssertionError(
                f"{name} never settled its first look ({title!r}, {seen}):\n{term.screen()}")
        time.sleep(0.05)
    return settings(json.loads(argv.read_text())), term


def fire(home, hooks, payload):
    """Run each command the launch gave Muse for the event, waiting for its look to end."""
    end, held = os.pipe()
    try:
        for group in hooks[payload["hook_event_name"]]:
            for hook in group["hooks"]:
                done = home.run("sh", "-c", hook["command"], input=json.dumps(payload),
                                keep=(held,))
                assert done.code == 0, done.err
    finally:
        os.close(held)
    _drained(end)


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class MuseTellsAkOfAFailedTurn(unittest.TestCase):
    def why(self, home, name="acme"):
        done = home.ak("orch", "why", name)
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def parked(self, home):
        done = home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        return json.loads(done.out)["providers"]["meta"]["exhausted"]

    def test_stop_failure_parks_the_login_and_reads_out_of_usage_before_and_after_a_tick(self):
        with Home() as home:
            hooks, _ = open_seat(home)
            fire(home, hooks, refusal(time.time() + 3600))
            for stage in ("before a tick", "after a tick"):
                with self.subTest(stage=stage):
                    out = self.why(home)
                    self.assertEqual(out.splitlines()[0].split(None, 1)[1], "out of usage", out)
                    self.assertTrue(self.parked(home))
                if stage == "before a tick":
                    tick = home.tick(env={"AK_HOST_READINGS": json.dumps(FINE)})
                    self.assertEqual(tick.code, 0, tick.out + tick.err)

    def test_stop_of_an_answered_turn_parks_no_login(self):
        with Home() as home:
            hooks, _ = open_seat(home)
            fire(home, hooks, STOPPED)
            self.assertFalse(self.parked(home))
            self.assertNotEqual(self.why(home).splitlines()[0].split(None, 1)[1], "out of usage")
            tick = home.tick(env={"AK_HOST_READINGS": json.dumps(FINE)})
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            self.assertFalse(self.parked(home))
            self.assertNotEqual(self.why(home).splitlines()[0].split(None, 1)[1], "out of usage")

    def test_prompt_stamped_after_stop_failure_keeps_the_stale_fact_from_parking(self):
        with Home() as home:
            hooks, _ = open_seat(home)
            payload = refusal(time.time() + 3600)
            # Record the StopFailure fact without running a look, then stamp a newer prompt.
            done = adapter(home, "muse", "hook", payload=payload, seat="acme")
            self.assertEqual(done.code, 0, done.err)
            fire(home, hooks, {**payload, "hook_event_name": "UserPromptSubmit", "prompt": "go"})
            tick = home.tick(env={"AK_HOST_READINGS": json.dumps(FINE)})
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            self.assertFalse(self.parked(home))
            self.assertNotEqual(self.why(home).splitlines()[0].split(None, 1)[1], "out of usage")

    def test_launch_line_and_settings_follow_the_schema(self):
        for schema, has_failure, has_stop in (
                (WITH_FAILURE, True, True), (SCHEMA, False, True),
                (NO_NOTIFICATION, False, False)):
            with self.subTest(schema=schema), Home() as home:
                install_fake(home, schema)
                rules = home.write("rules.md", "rules\n")
                line = adapter(home, "muse", "interactive", "muse-spark-1.3", "minimal",
                               seat="beta", env={"AGENTKIT_RULEBOOK": str(rules)})
                self.assertEqual(line.code, 0, line.err)
                launched = settings(shlex.split(line.out))
                self.assertEqual(("StopFailure" in launched, "Stop" in launched),
                                 (has_failure, has_stop))
                if has_failure:
                    self.assertNotIn("async", launched["StopFailure"][0]["hooks"][0])
                path = home.path / FILE
                for verb in ("interactive", "hooks"):
                    if verb == "hooks":
                        path.unlink(missing_ok=True)
                        done = adapter(home, "muse", "hooks", seat=None)
                        self.assertEqual(done.code, 0, done.err)
                    if has_stop:
                        written = json.loads(path.read_text())["hooks"]
                        self.assertEqual(
                            ("Stop" in written, written.get("StopFailure")),
                            (True, [ours("StopFailure")] if has_failure else None), verb)
                    else:
                        self.assertFalse(path.exists(), verb)


if __name__ == "__main__":
    unittest.main()
