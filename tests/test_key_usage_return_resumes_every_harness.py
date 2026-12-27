"""One usage refresh reopens all six parked seats and publishes their words in the same tick."""

import json
import shlex
import sqlite3
import sys
import time
import unittest
from contextlib import closing
from urllib.parse import quote

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, PANE, Seat, codex_command
from fixtures.hookdrive import conversation
from test_key_a_launch_carries_its_opencode_sessions_newest_copy_losing_none import SCHEMA
from test_key_a_refill_resumes_waiting_seats_in_the_same_tick import reading

MODELS = {"claude": "opus", "codex": "astra", "antigravity": "gemini",
          "opencode": "mimo", "muse": "spark", "grokbuild": "grok"}
ACCOUNT_LINE = ("Your turn was cut off when its usage ran out, and there is usage again. "
                "Continue that turn and finish it; do not start over.")


def opencode_session(path, sid, cwd):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO session_v2 VALUES (?, NULL, ?, 1, 2)", (sid, str(cwd)))


def parked(home, harness, now, continuing=True):
    name = f"fix-api-{harness}"
    cwd = home.path / "code" / name
    sid = "ses_acme" if harness == "opencode" else f"conv-{name}"
    record = {"conversation": sid}
    if harness == "codex":
        launch, remote = "a" * 32, "b" * 32
        rollout = home.write(f".codex/agentkit-seats/{remote}/sessions/rollout-{sid}.jsonl", json.dumps({
            "type": "session_meta", "payload": {"id": sid, "cwd": str(cwd)}}) + "\n")
        record["codex_launch"] = launch
        home.write(f".agentkit/state/codex-launch-{launch}.json", {
            "launch": launch, "cwd": str(cwd), "remote": remote, "event": {
                "hook_event_name": "SessionStart", "source": "startup", "session_id": sid,
                "cwd": str(cwd), "transcript_path": str(rollout)}})
        home.write(".codex/session_index.jsonl",
                   json.dumps({"id": sid, "thread_name": name}) + "\n")
    elif harness == "muse":
        record["id_source"] = "muse-hook"
        home.write(f".local/share/muse/sessions/2026/12/08/{sid}/session.jsonl", "")
    screen = "grok" if harness == "grokbuild" else harness
    seat = Seat(home, name, model=MODELS[harness], screen=f"{screen}-prompt-pane.txt", record=record)
    if harness == "claude":
        home.write(conversation(home, seat),
                   '{"type":"user","message":{"role":"user","content":"fix the api"}}\n')
    elif harness == "grokbuild":
        home.write(f".grok/sessions/{quote(str(cwd), safe='')}/{sid}/chat_history.jsonl", "")
    elif harness == "antigravity":
        home.write(f".gemini/antigravity-cli/conversations/{sid}.db", "")
    elif harness == "opencode":
        opencode_session(home.path / ".local/share/opencode/opencode.db", sid, cwd)
    usage_wait(home, seat, harness, now, continuing)
    return seat


def usage_wait(home, seat, harness, now, continuing, state="at_prompt"):
    provider = akconfig.PROVIDER[harness]
    return home.write(f".agentkit/state/seat-{seat.name}.json", {
        "session": seat.name, "word": "out of usage", "state": state,
        "began": now - 700, "since": now - 700, "usage_wait": {
            "reason": f"{provider} out of usage", "continue": continuing,
            "since": now - 600, "until": now + 10800}})


def refill(home, fakes, now):
    spent = {}
    for harness, adapter in fakes.items():
        adapter.answer("usage", json.dumps(reading(now, 10)))
        provider = akconfig.PROVIDER[harness]
        spent[provider] = {**reading(now, 100), "provider": provider, "resets": 0,
                           "probed_at": now - 3600}
        home.write(f".agentkit/state/{provider}-probe.lock", repr(now - 3600))
    home.write(".agentkit/state/usage.json", {"providers": spent, "fetched_at": now,
                                              "reset_checked_at": now})
    return home.tick()


def resume_pane(home, seat, harness, adapter):
    pane = [seat.screen_file, seat.typed_file]
    if harness in ("codex", "muse", "opencode"):
        # Their prompts turn into a working screen only after Enter lands.
        working = (FIXTURES / f"{harness}-working-pane.txt").read_text()
        composer = {"codex": "›", "muse": "❯", "opencode": "┃  Ask anything…"}[harness]
        pane.extend([composer, home.write(f"acme-{harness}-screens.json", {ACCOUNT_LINE: working})])
    adapter.answer("interactive", codex_command(home, seat.record["conversation"], PANE, *pane)
                   if harness == "codex" else shlex.join([sys.executable, str(PANE), *map(str, pane)]))


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class UsageReturnResumesEveryHarness(unittest.TestCase):
    def test_each_seat_publishes_and_continues_on_the_refresh(self):
        with Home() as home:
            akconfig.write(home, list(MODELS.values()))
            fakes = fakeadapter.install(home, **dict.fromkeys(MODELS, "pass"))
            now = time.time()
            seats = {}
            for harness, adapter in fakes.items():
                seat = seats[harness] = parked(home, harness, now)
                resume_pane(home, seat, harness, adapter)

            tick = refill(home, fakes, now)
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            for harness, seat in seats.items():
                with self.subTest(harness=harness):
                    path = home.path / f".agentkit/state/seat-{seat.name}.json"
                    state = json.loads(path.read_text())
                    self.assertIsNone(state["usage_wait"], tick.out + tick.err)
                    self.assertEqual(state["word"], "working")
                    self.assertTrue(fakes[harness].calls("usage"))
                    launch, = fakes[harness].calls("interactive")
                    self.assertIn(seat.record["conversation"], launch["argv"])
                    if harness in ("codex", "muse", "opencode"):
                        self.assertFalse(launch["env"].get("AGENTKIT_FIRST_PROMPT"))
                        self.assertEqual(seat.lines(), [ACCOUNT_LINE])
                        self.assertIn({"codex": "esc to interrupt", "muse": "Thinking",
                                       "opencode": "esc interrupt"}[harness], seat.capture())
                    else:
                        self.assertEqual(launch["env"]["AGENTKIT_FIRST_PROMPT"], ACCOUNT_LINE)
                        self.assertEqual(seat.lines(), [])

            # A Stop after the first prompt ends the turn before the next tick.
            name = seats["claude"].name
            home.write(f".agentkit/state/hook-{name}.json", {
                "session": name, "event": "Stop", "at": time.time()})
            why = home.ak("orch", "why", name)
            self.assertEqual(why.code, 0, why.err)
            self.assertEqual(why.out.splitlines()[0].split()[-1], "idle")

    def test_idle_seats_stay_idle_while_their_relaunched_panes_are_loading(self):
        with Home() as home:
            harnesses = ("muse", "antigravity")
            akconfig.write(home, [MODELS[harness] for harness in harnesses])
            fakes = fakeadapter.install(home, **dict.fromkeys(harnesses, "pass"))
            now = time.time()
            loading = home.write("acme-startup.txt", "Starting session\n")
            seats = {}
            for harness, adapter in fakes.items():
                seat = seats[harness] = parked(home, harness, now, continuing=False)
                adapter.answer("interactive", shlex.join(
                    [sys.executable, str(PANE), str(loading), str(seat.typed_file)]))

            tick = refill(home, fakes, now)
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            for harness, seat in seats.items():
                with self.subTest(harness=harness):
                    launch, = fakes[harness].calls("interactive")
                    self.assertFalse(launch["env"].get("AGENTKIT_FIRST_PROMPT"))
                    self.assertEqual(seat.lines(), [])
                    path = home.path / f".agentkit/state/seat-{seat.name}.json"
                    state = json.loads(path.read_text())
                    self.assertIsNone(state["usage_wait"])
                    self.assertEqual(state["word"], "idle")

    def test_a_turn_continued_in_its_existing_pane_publishes_working(self):
        with Home() as home:
            akconfig.write(home, ["spark"])
            fakes = fakeadapter.install(home, muse="pass")
            now = time.time()
            seat = Seat(home, "fix-api", model="spark", screen="muse-prompt-pane.txt",
                        asks={"continue": "muse-working-pane.txt"})
            path = usage_wait(home, seat, "muse", now, continuing=True)
            tick = refill(home, fakes, now)
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            self.assertEqual(fakes["muse"].calls("interactive"), [])
            self.assertEqual(seat.lines(), ["continue"])
            self.assertIn("Thinking", seat.capture())
            state = json.loads(path.read_text())
            self.assertIsNone(state["usage_wait"])
            self.assertEqual(state["word"], "working")

    def test_an_owned_seat_explains_its_wait_for_an_empty_field_once(self):
        with Home() as home:
            akconfig.write(home, ["opus"])
            adapter = fakeadapter.install(home, claude="pass")["claude"]
            now = time.time()
            seat = parked(home, "claude", now)
            seat.show("claude-draft-pane.txt")
            adapter.answer("usage", json.dumps(reading(now, 10)))

            # Both health and the usage refresh see room on both ticks.
            messages = []
            for _ in range(2):
                tick = home.tick()
                self.assertEqual(tick.code, 0, tick.out + tick.err)
                messages.extend(line for line in tick.out.splitlines() if seat.name in line
                                and "empty input field" in line)
            self.assertEqual(len(messages), 1, messages)
            self.assertEqual(adapter.calls("interactive"), [])
            self.assertIn("Fix the login redirect", seat.capture())
            self.assertEqual(seat.typed(), "")

    def test_usage_return_reads_the_tracked_harness_pane_with_another_window_selected(self):
        with Home() as home:
            akconfig.write(home, ["grok", "spark", "opus"])
            fakes = fakeadapter.install(home, grokbuild="pass", muse="pass", claude="pass")
            now = time.time()
            owned = parked(home, "grokbuild", now)
            resume_pane(home, owned, "grokbuild", fakes["grokbuild"])
            in_place = Seat(home, "fix-api-unowned", model="spark", screen="muse-prompt-pane.txt",
                            asks={"continue": "muse-working-pane.txt"})
            usage_wait(home, in_place, "muse", now, continuing=True)
            drafted = parked(home, "claude", now)
            drafted.show("claude-draft-pane.txt")
            # Select another window on each seat: shell windows on the empty seats, and an empty
            # prompt window on the drafted seat so reading the selected window would get it wrong.
            for seat, cmd, wait_for in (
                (owned, "sleep 120", None),
                (in_place, "sleep 120", None),
                (drafted, shlex.join([sys.executable, str(PANE),
                                      str(FIXTURES / "claude-prompt-pane.txt"),
                                      str(home.root / "other-typed")]), "❯"),
            ):
                other = home.tmux("new-window", "-t", f"={seat.name}:", "-P", "-F", "#{pane_id}", cmd)
                self.assertEqual(other.code, 0, other.err)
                other_pane = other.out.strip()
                self.assertNotEqual(other_pane, seat.pane)
                if wait_for:
                    deadline = time.monotonic() + 30
                    while wait_for not in home.tmux("capture-pane", "-p", "-t", other_pane).out:
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.05)

            tick = refill(home, fakes, now)
            self.assertEqual(tick.code, 0, tick.out + tick.err)

            owned_state = json.loads((home.path / f".agentkit/state/seat-{owned.name}.json").read_text())
            self.assertIsNone(owned_state["usage_wait"], owned_state)
            self.assertEqual(owned_state["word"], "working")
            launch, = fakes["grokbuild"].calls("interactive")
            self.assertIn(owned.record["conversation"], launch["argv"])
            self.assertEqual(launch["env"]["AGENTKIT_FIRST_PROMPT"], ACCOUNT_LINE)

            in_place_state = json.loads((home.path / f".agentkit/state/seat-{in_place.name}.json").read_text())
            self.assertIsNone(in_place_state["usage_wait"], in_place_state)
            self.assertEqual(in_place_state["word"], "working")
            self.assertEqual(in_place.lines(), ["continue"])
            self.assertIn("Thinking", in_place.capture())

            drafted_state = json.loads((home.path / f".agentkit/state/seat-{drafted.name}.json").read_text())
            self.assertTrue((drafted_state["usage_wait"] or {}).get("field_deferred"), drafted_state)
            self.assertIn("empty the input field", drafted_state["usage_wait"]["reason"])
            self.assertEqual(fakes["claude"].calls("interactive"), [])
            self.assertIn("Fix the login redirect", drafted.capture())


if __name__ == "__main__":
    unittest.main()
