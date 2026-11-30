"""A running Codex turn unparks the login it ran on: a Stop judges the turn it ends by the later
of its start and the last tool result (`custom_tool_call_output`, `function_call_output`) on its
rollout where none of the owner's words (`UserMessage`) stand after it, `task_complete` written
yet or not.  A refusal made after the prompt and before that result goes; one made after it, with
no tool result on the rollout, after later owner words, on a failed turn, or with a line the read
cannot follow stays (falling back to turn start so a pre-prompt refusal still clears).

The Home, its seat, its hooks and its refusals are tests/fixtures/unparking.py's; the Codex seat's
rollout and launch receipt are built as tests/test_seat_error_record.py builds them.
"""

from datetime import datetime, timezone
import json, sys, time, unittest, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akseat import Seat
from fixtures.unparking import LOGINS, Unparking

BEFORE, MARKED, AFTER, SAID, ANSWERED = 1, 2, 3, 4, 5     # seconds past the prompt hook
WORDS = "The api is fixed and its tests pass."


def stamp(at):
    """A moment as Codex 0.172.0's rollout writes `timestamp`."""
    return datetime.fromtimestamp(at, timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def entry(at, kind, **payload):
    return {"timestamp": stamp(at), "type": kind, "payload": payload}


def said(at, text="and the docs"):
    return entry(at, "event_msg", type="item_completed", thread_id="thread-acme", turn_id="turn-1",
                 item={"type": "UserMessage", "id": "msg-acme",
                       "content": [{"type": "text", "text": text}]})


def result(at, kind="custom_tool_call_output"):
    return entry(at, "response_item", type=kind, call_id="call-acme",
                 output=[] if kind == "custom_tool_call_output" else "tests pass")


def complete(at, error=None):
    return entry(at, "event_msg", type="task_complete", turn_id="turn-1", last_agent_message=WORDS,
                 **({"error": error} if error else {}),
                 started_at=int(at), completed_at=int(at), duration_ms=0)


class ARunningCodexTurnUnparksItsLogin(Unparking):
    HARNESS, PROVIDER, MODEL, SCREEN = "codex", "openai", "astra", "codex-prompt-pane.txt"

    def bind(self, name):
        """A Codex seat on the second login whose rollout its launch receipt proves."""
        token = uuid.uuid4().hex
        thread = f"019a0000-0000-7000-8000-{token[:12]}"
        seat = Seat(self.home, name, model=self.MODEL, screen=self.SCREEN,
                    record={"account": "second", "codex_launch": token, "conversation": None,
                            "id_source": None, "resumable": False}, planned=True)
        rollout = self.home.path / f"rollout-{thread}.jsonl"
        rollout.write_text(json.dumps(entry(
            time.time(), "session_meta", session_id=thread, id=thread, cwd=str(seat.cwd),
            originator="codex_cli_rs", cli_version="0.172.0", thread_source="user")) + "\n")
        self.home.write(f".agentkit/state/codex-launch-{token}.json", {
            "launch": token, "cwd": str(seat.cwd), "expected": None, "remote": uuid.uuid4().hex,
            "event": {"hook_event_name": "SessionStart", "source": "startup", "session_id": thread,
                      "transcript_path": str(rollout), "cwd": str(seat.cwd)}})
        return seat, rollout

    def ran(self, *record, name="acme", marked=MARKED):
        """A turn of Codex seat `name` on the second login, both logins refused at `marked`
        seconds past its prompt where not None; its rollout then holds `record` before Stop."""
        seat, rollout = self.bind(name)
        self.prompt(seat)
        heard = time.time()     # the prompt hook dated the turn before this
        if marked is not None:
            for login in LOGINS:
                self.mark(login, heard + marked)
            self.assertEqual(self.parked(), {"default": True, "second": True})
        started = lambda at: entry(at, "event_msg", type="task_started", turn_id="turn-1",
                                   started_at=int(at))
        record = record or ((started, BEFORE), (lambda at: said(at, "fix the api"), BEFORE),
                            (result, AFTER), (complete, ANSWERED))
        with rollout.open("ab") as kept:
            kept.write(b"".join(
                (line if isinstance(line, bytes) else json.dumps(line).encode()) + b"\n"
                for build, at in record for line in (build(heard + at),)))
        return self.stop(seat, last_assistant_message=WORDS, background_tasks=[],
                         transcript_path=str(rollout))

    def test_a_custom_tool_result_after_the_refusals_unparks_that_login_alone(self):
        self.ran()
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_function_tool_result_after_the_refusals_does_the_same(self):
        self.ran((lambda at: result(at, "function_call_output"), AFTER), (complete, ANSWERED))
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_result_before_task_complete_is_written_does_the_same(self):
        self.ran((result, AFTER))
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_result_before_the_refusals_leaves_them(self):
        self.ran((result, BEFORE), (complete, ANSWERED))
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_no_tool_result_on_the_rollout_leaves_them(self):
        call = lambda at: entry(at, "response_item", type="custom_tool_call", call_id="call-acme",
                                status="completed", name="exec", input="true")
        self.ran((call, AFTER), (complete, ANSWERED))
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_the_owners_words_after_the_result_leave_them(self):
        self.ran((result, AFTER), (said, SAID), (complete, ANSWERED))
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_a_failed_turn_after_a_result_leaves_them(self):
        failed = lambda at: complete(at, error={"message": "You've hit your usage limit.",
                                                "codex_error_info": "usage_limit_exceeded"})
        self.ran((result, AFTER), (failed, ANSWERED))
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_a_line_the_read_cannot_follow_falls_back_to_turn_start(self):
        deep = lambda _at: b"[" * 100000 + b"]" * 100000
        record = (result, AFTER), (deep, AFTER), (complete, ANSWERED)
        unmarked = self.ran(*record, name="plain", marked=None)
        marked = self.ran(*record)
        self.assertEqual(self.parked(), {"default": True, "second": True})
        self.assertEqual(marked.out, unmarked.out)

    def test_a_line_the_read_cannot_follow_still_clears_a_pre_prompt_refusal(self):
        deep = lambda _at: b"[" * 100000 + b"]" * 100000
        self.ran((said, BEFORE), (deep, AFTER), (complete, ANSWERED), marked=-60)
        self.assertEqual(self.parked(), {"default": True, "second": False})


if __name__ == "__main__":
    unittest.main()
