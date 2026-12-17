"""A notice with no manifest state leaves the last turn fact and typing gate alone.

Both hooks run against a temporary HOME, with real captured panes and no live seat.
A paused notice also proves it cannot put an earlier fact, or itself, back over either hook's
Stop or a prompt.
"""

from datetime import datetime
from itertools import product
import json
import os
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch


from fixtures.sandbox import REPO, Sandbox
from agentkit import config, watch

SEAT = "fix-api"
FIX = REPO / "tests/fixtures"
PROMPT = (FIX / "claude-prompt-pane.txt").read_text(encoding="utf-8")
QUESTION = (FIX / "claude-question-pane.txt").read_text(encoding="utf-8")
PASSIVE = ("agent_completed", "push_notification", "elicitation_complete",
           "elicitation_response", "auth_success", "computer_use_exit")


class PassiveNotices(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        home = self.root / ".agentkit"
        home.mkdir()
        (home / "state").symlink_to(config.STATE)
        self.seat = {"name": SEAT, "attached": False}
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.root),
                    "AGENTKIT_SESSION": SEAT, "AK_RUN_ROLE": "orchestrator"}

    def hook(self, event, script="seat-state.sh", env=None, **payload):
        done = subprocess.run(
            ["bash", str(REPO / "hooks" / script)], text=True, capture_output=True,
            input=json.dumps({"hook_event_name": event, **payload}),
            env=self.env if env is None else env, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, "")
        path = config.hook_facts_path(self.seat["name"])
        return path.read_bytes() if path.exists() else None

    def asked(self):
        """The question this turn ends on, asked as a seat must: `ak notify needs`, recorded."""
        # the hook reads the real clock; this sandbox's time.time() is a fixed fake
        config.notify_path(SEAT).write_text(json.dumps({
            "session": SEAT, "kind": "needs", "time": datetime.now().timestamp(),
            "text": "Which schema should acme use?"}))

    def looked(self, pane=PROMPT):
        live = watch.live_state(self.seat, "claude", pane=pane, cfg=self.cfg)
        word = watch.session_state(
            self.seat["name"], session=self.seat, cfg=self.cfg, records=[], live=live,
            harness="claude", auth_out={}, gh_out={}, token_out={}, previous={})["word"]
        with patch.object(watch, "pane_text", return_value=pane):
            return word, watch.at_prompt(self.seat, cfg=self.cfg)

    def unchanged(self, before, answer, pane=PROMPT):
        for kind in PASSIVE:
            with self.subTest(kind=kind):
                self.assertEqual(self.hook("Notification", notification_type=kind,
                                           message="A background notice."), before)
                self.assertEqual(self.looked(pane), answer)

    def test_a_running_turn_survives_every_passive_notice(self):
        before = self.hook("UserPromptSubmit", prompt="Build the parser.")
        self.assertEqual(self.looked(), ("working", False))
        self.unchanged(before, ("working", False))

    def test_a_question_and_its_answered_turn_survive_notices(self):
        self.hook("UserPromptSubmit", prompt="Build the parser.")
        before = self.hook("Notification", notification_type="permission_prompt")
        self.unchanged(before, ("needs you", False), QUESTION)
        self.unchanged(before, ("working", False))

    def test_both_hooks_stops_and_an_idle_prompt_stay_free(self):
        for script in ("seat-state.sh", "orchestrator-stop.sh"):
            with self.subTest(script=script):
                self.hook("UserPromptSubmit", prompt="Build the parser.")
                self.asked()
                payload = {"background_tasks": []} if script == "orchestrator-stop.sh" else {}
                before = self.hook("Stop", script=script,
                                   last_assistant_message="Which schema should acme use?", **payload)
                fact = json.loads(before)
                self.assertEqual(fact.pop("holds_at"), fact["at"])
                self.assertEqual(set(fact), {"session", "event", "kind", "text", "at"})
                self.unchanged(before, ("needs you", True))
        self.hook("UserPromptSubmit", prompt="Build the parser.")
        before = self.hook("Notification", notification_type="idle_prompt")
        self.unchanged(before, ("needs you", True))

    def test_a_notice_needs_neither_a_prior_record_nor_a_known_event_name(self):
        self.assertIsNone(self.hook("Notification", notification_type=PASSIVE[0]))
        self.assertIsNone(self.hook("UnmappedEvent"))
        before = self.hook("UserPromptSubmit")
        self.assertEqual(self.hook("UnmappedEvent"), before)
        self.assertEqual(self.looked(), ("working", False))

    def test_a_seat_with_no_record_still_writes_its_notices(self):
        config.session_path(SEAT).unlink()
        for kind in ("permission_prompt", PASSIVE[0]):
            with self.subTest(kind=kind):
                fact = json.loads(self.hook("Notification", notification_type=kind))
                self.assertEqual((fact["event"], fact["kind"]), ("Notification", kind))

    def test_an_unreadable_manifest_still_writes_the_notice(self):
        adapters = self.root / "adapters"
        adapters.mkdir()
        (adapters / "claude.toml").write_text("[hooks\n")
        fact = json.loads(self.hook(
            "Notification", notification_type=PASSIVE[0],
            env={**self.env, config.ADAPTER_DIR_ENV: str(adapters)}))
        self.assertEqual((fact["event"], fact["kind"]), ("Notification", PASSIVE[0]))

    def test_a_failed_classifier_still_writes_the_notice(self):
        adapters, bindir = self.root / "adapters", self.root / "bin"
        adapters.mkdir()
        bindir.mkdir()
        # the manifest made unreadable as the writer judges the fact standing by it
        (bindir / "python3").write_text('''#!/bin/bash
if [[ ${1:-} = */agentkit/looker.py ]]; then
  exec "$REAL_PYTHON" -c 'import os, runpy, sys
from pathlib import Path
look = sys.argv.pop(1)
sys.path.insert(0, str(Path(look).resolve().parents[1]))
from agentkit import config
write = config.record_hook_fact
def broken(*args, **kwargs):
    Path(os.environ["AGENTKIT_ADAPTER_DIR"], "claude.toml").write_text("[hooks\\n")
    write(*args, **kwargs)
config.record_hook_fact = broken
runpy.run_path(look, run_name="__main__")' "$@"
fi
exec "$REAL_PYTHON" "$@"
''')
        (bindir / "python3").chmod(0o755)
        shipped = (REPO / "adapters/claude.toml").read_text()
        settings = self.root / ".agentkit/config.toml"
        env = {**self.env, config.ADAPTER_DIR_ENV: str(adapters)}
        later = datetime.now().timestamp() + 3600     # the hook reads the real clock
        for failure, unreadable, manifest, hooked in (
                ("an unreadable config", "[models\n", shipped, env),
                ("a malformed manifest", None, "[hooks]\nevent = 1\n", env),
                ("a manifest unreadable under the writer", None, shipped,
                 {**env, "PATH": f"{bindir}:{env['PATH']}", "REAL_PYTHON": shutil.which("python3")})):
            with self.subTest(failure):
                if unreadable:
                    settings.write_text(unreadable)
                else:
                    settings.unlink(missing_ok=True)

                def notice(kind):
                    (adapters / "claude.toml").write_text(manifest)
                    return self.hook("Notification", notification_type=kind, env=hooked)
                self.hook("UserPromptSubmit")
                fact = json.loads(notice(PASSIVE[0]))
                self.assertEqual((fact["event"], fact["kind"]), ("Notification", PASSIVE[0]))
                # by the one writer still: a fact heard later outlasts any notice, and a Stop on
                # background work an idle prompt
                for standing, kind in (({"event": "UserPromptSubmit", "kind": "", "at": later},
                                        PASSIVE[0]),
                                       ({"event": "Stop", "kind": "background", "at": 1.0},
                                        "idle_prompt")):
                    before = json.dumps(standing).encode()
                    config.hook_facts_path(SEAT).write_bytes(before)
                    self.assertEqual(notice(kind), before)

    def test_a_renamed_seat_keeps_its_launch_names_hook_fact(self):
        self.hook("UserPromptSubmit")
        config.rename_session(SEAT, "acme")
        self.seat["name"] = "acme"
        before = config.hook_facts_path("acme").read_bytes()
        self.unchanged(before, ("working", False))
        self.assertFalse((config.STATE / f"hook-{SEAT}.json").exists())

    def test_the_manifest_alone_decides_whether_a_notice_is_passive(self):
        before = self.hook("UserPromptSubmit")
        self.assertEqual(self.hook("Notification", notification_type=PASSIVE[0]), before)
        adapters = self.root / "adapters"
        adapters.mkdir()
        (adapters / "claude.toml").write_text(
            (REPO / "adapters/claude.toml").read_text() +
            '\n[[hooks.event]]\nname = "Notification"\nstate = "at_prompt"\n'
            'kinds = ["agent_completed"]\n')
        with patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}):
            after = self.hook("Notification", notification_type=PASSIVE[0],
                              env={**self.env, config.ADAPTER_DIR_ENV: str(adapters)})
            self.assertNotEqual(after, before)
            self.assertEqual(self.looked(), ("idle", True))

    def test_a_paused_notice_never_lands_over_a_new_stop_or_prompt(self):
        bindir = self.root / "bin"
        bindir.mkdir()
        ready, release = self.root / "ready", self.root / "release"
        python = bindir / "python3"
        # the notice heard, its moment taken, and held as its classifier is imported until released
        python.write_text('''#!/bin/bash
if [[ ${1:-} = */agentkit/looker.py ]]; then
  exec "$REAL_PYTHON" -c 'import os, runpy, sys, time
from pathlib import Path
def held(event, args):
    if event == "import" and args[0] == "agentkit.watch":
        Path(os.environ["QUERY_READY"]).touch()
        for _ in range(500):
            if Path(os.environ["QUERY_RELEASE"]).exists():
                break
            time.sleep(0.01)
sys.addaudithook(held)
runpy.run_path(sys.argv.pop(1), run_name="__main__")' "$@"
fi
exec "$REAL_PYTHON" "$@"
''')
        python.chmod(0o755)
        env = {**self.env, "PATH": f"{bindir}:{self.env['PATH']}",
               "REAL_PYTHON": shutil.which("python3"),
               "QUERY_READY": str(ready), "QUERY_RELEASE": str(release)}
        newer = (("Stop", "seat-state.sh"), ("Stop", "orchestrator-stop.sh"),
                 ("UserPromptSubmit", "seat-state.sh"))
        for notice, (event, script) in product((PASSIVE[0], "permission_prompt"), newer):
            with self.subTest(notice=notice, event=event, script=script):
                ready.unlink(missing_ok=True)
                release.unlink(missing_ok=True)
                config.notify_path(SEAT).unlink(missing_ok=True)    # no question standing yet
                self.hook("UserPromptSubmit")
                proc = subprocess.Popen(
                    ["bash", str(REPO / "hooks/seat-state.sh")], env=env, text=True,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    proc.stdin.write(json.dumps({"hook_event_name": "Notification",
                                                 "notification_type": notice}))
                    proc.stdin.close()
                    proc.stdin = None
                    deadline = time.monotonic() + 10
                    while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(ready.exists(), "the notice was never heard")
                    if event == "Stop":
                        self.asked()    # a newer prompt asks nothing: it would be his answer
                    payload = {"background_tasks": []} if script == "orchestrator-stop.sh" else {}
                    newer = self.hook(event, script=script,
                                      last_assistant_message="Which schema should acme use?", **payload)
                finally:
                    release.touch()
                    out, err = proc.communicate(timeout=20)
                self.assertEqual((proc.returncode, out, err), (0, "", ""))
                self.assertEqual(config.hook_facts_path(SEAT).read_bytes(), newer)
                self.assertEqual(self.looked(), ("needs you", True) if event == "Stop"
                                 else ("working", False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
