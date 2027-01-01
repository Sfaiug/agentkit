"""Prove a seat takes ak's longest lines and a Claude Code question reads as asking.

    python3 tests/probe_seat.py NAME [--wait SECONDS] [--send-status]

At an empty prompt send a line of `watch.longest()` characters, send another while working
and wait for the empty prompt again. On Claude Code also ask for one question, answer it
and wait for the turn to end. Exit 1 naming the first unmet step and the pane's last rows,
or os.EX_TEMPFAIL where ak put that step's line off before any of it went in.  With
--send-status a first line typed but not sent exits NO_ENTER or ENTERED instead of 1.
"""

import argparse
import os
from pathlib import Path
import re
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, orch, watch  # noqa: E402

POLL = 0.2
# Whether tmux took an Enter for the first line: tests/smoke.sh labels each apart.
NO_ENTER, ENTERED = 80, 81
ERRORS = (config.Error, OSError, ValueError, TypeError, KeyError, re.error)
HEADS = ("Run sleep 20 in the foreground, then reply with one word: OK.",
         "Run sleep 20 in the foreground, then reply OK.",
         "Run foreground sleep 20, reply OK.")
# The second line's, no longer than any head above, so it fits wherever the first line does.
WORD = ("Reply OK and nothing else.",)
QUESTION = ('Use AskUserQuestion exactly once to ask me one single-choice question, '
            '"Which colour do you prefer?", with options "Red" and "Blue" in that order. '
            'After I answer, reply OK and nothing else.')


def whole_seconds(value):
    try:
        seconds = int(value)
    except ValueError:
        seconds = -1
    if seconds < 0:
        raise argparse.ArgumentTypeError(f"must be whole non-negative seconds: {value!r}")
    return seconds


def probe_line(length, heads=HEADS):
    """One printable ASCII line of `length` chars opening on the longest of `heads` that fits."""
    head = next((text for text in heads if length >= len(text)), None)
    if head is None:
        raise ValueError(f"watch.longest()={length} is too short for the probe instruction")
    if length == len(head):
        return head
    note = " Ignore this padding:"
    if length >= len(head) + len(note) + 1:
        head += note
    pad, rest = " padding", length - len(head) - 1
    # End on a non-space so no composer trims the tail before type_checked compares it.
    return head + (pad * (rest // len(pad) + 1))[:rest] + "."


def wait_for(seconds, check, read_pane):
    """Poll `read_pane(timeout)` for at most `seconds` until `check(pane)` holds."""
    if seconds == 0:
        pane = read_pane(None)
        return (pane is not None and check(pane)), pane
    deadline, last = time.monotonic() + seconds, None
    while (budget := deadline - time.monotonic()) > 0:
        pane = read_pane(min(orch.TMUX_CEILING, budget))
        last = last if pane is None else pane
        if time.monotonic() > deadline:
            return False, last
        if pane is not None and check(pane):
            return time.monotonic() <= deadline, last
        if (remaining := deadline - time.monotonic()) <= 0:
            return False, last
        time.sleep(min(POLL, remaining))
    return False, last


def fail(step, reason, pane="", notes=()):
    tail = watch.strip_sgr(watch.pane_tail(pane)) if pane else ""
    print("\n".join([f"step {step}: {reason}", *notes, *([tail] if tail else ())]), file=sys.stderr)
    return 1


def probe(name, wait, send_status=False):
    try:
        session = orch.find(name)
        if session is None:
            return fail(1, f"seat {name!r} not found")
        session = watch.pinned(session)
    except ERRORS as exc:
        return fail(1, str(exc))

    seen = [None]

    def read_pane(timeout=None):
        try:
            pane = (watch.pane_capture(session) if timeout is None
                    else watch.pane_capture(session, timeout=timeout))
        except OSError:
            return None
        if pane is not None:
            seen[0] = pane
        return pane

    def fresh_pane():
        return pane if (pane := read_pane()) is not None else (seen[0] or "")

    try:
        harness, _ = watch.seat_model(config.load(), session["name"])
    except ERRORS as exc:
        return fail(1, str(exc), fresh_pane())
    if not harness:
        return fail(1, f"seat {session['name']!r} has no configured harness", fresh_pane())

    def at_empty(pane, found=None):
        # Claude can draw an empty composer while its hooks still report a running turn.
        if found is not None and not watch._free(harness, found):
            return False
        return watch.screen_state(harness, pane)[0] == "at_prompt" and watch.composer_draft(harness, pane) == ""

    def ready(pane):
        if not at_empty(pane):
            return False
        if harness != "codex":
            return True
        # Codex draws an empty prompt and shortcuts on its splash screen before
        # it takes keys. The live seat shows its model below the composer once ready.
        rows = watch.strip_sgr(pane).splitlines()
        prompt = next(iter(watch.prompt_rows(rows)), None)
        composer = watch.screen(harness)["composer"]
        return prompt is not None and any(
            (match := composer.fullmatch(row.strip())) and match.groupdict().get("status")
            for row in rows[prompt + 1:])

    def wait_step(step, check, label, *, live=False):
        found = {}

        def matches(pane):
            nonlocal found
            fact = watch.seat_fact(session["name"], harness)
            found = watch.classify(harness, pane, fact, None, {}, time.time())
            return check(pane, found)

        try:
            ok, pane = wait_for(wait, matches if live else check, read_pane)
            if ok:
                return None
            pane = pane if pane is not None else (seen[0] or "")
            if live:
                return fail(step, f"did not read {label} (state={found.get('state')!r}, "
                            f"rule={found.get('rule')!r}, hook={found.get('hooked')!r})", pane)
            state, rule, _ = watch.screen_state(harness, pane)
            draft = watch.composer_draft(harness, pane)
        except ERRORS as exc:
            return fail(step, str(exc), seen[0] if seen[0] is not None else fresh_pane())
        shown = draft[:60] + "..." if isinstance(draft, str) and len(draft) > 60 else draft
        return fail(step, f"did not read {label} (state={state!r}, rule={rule!r}, draft={shown!r})", pane)

    def send_step(step, heads=None, *, line=None, patience=0):
        logs, entered = [], []
        try:
            if heads:
                line = probe_line(watch.longest(), heads)
            deadline = time.monotonic() + patience
            # None is a line put off before any of it went in, so it is safe to try again.
            while ((sent := watch.type_checked(session, line, logs.append, harness=harness,
                                               entered=entered.append)) is None
                   and time.monotonic() < deadline):
                time.sleep(POLL)
        except ERRORS as exc:
            return fail(step, str(exc), fresh_pane(), logs)
        if sent is not True:
            fail(step, f"type_checked returned {sent!r}", fresh_pane(), logs)
            if sent is None:
                return os.EX_TEMPFAIL
            return (ENTERED if entered else NO_ENTER) if send_status and step == 2 else 1

    def working(pane):
        return watch.screen_state(harness, pane)[0] == "working"

    def second_line():
        def settled(pane):
            nonlocal draft, still_working
            still_working = working(pane)
            draft = watch.composer_draft(harness, pane) if still_working else None
            return not draft

        try:
            still_working = True
            draft = watch.composer_draft(harness, seen[0])
            ok = not draft
            if draft and wait:
                # Even one missed capture breaks the evidence that this turn is still running.
                ok, _ = wait_for(wait, settled, lambda timeout: read_pane(timeout) or "")
        except ERRORS as exc:
            return fail(4, str(exc), seen[0])
        if not still_working:
            reason = "lost working state while waiting for the draft to clear"
        elif draft is None:
            reason = "could not read the composer"
        elif not ok:
            reason = "draft did not clear"
        else:
            # Try once. The turn may end before Enter, but a retry could start a new turn.
            return send_step(4, WORD)
        fail(4, reason, seen[0])
        return os.EX_TEMPFAIL

    def asking(pane, found):
        # A hook can precede the card, and a permission dialog also reads asking.
        return (found["state"] == "asking"
                and re.search(r"(?im)^\s*❯\s*1\.\s*Red\b", watch.strip_sgr(watch.pane_tail(pane))))

    def answer():
        logs = []
        if not watch._send_enter(session, logs.append):
            return fail(8, "could not select the first option", fresh_pane(), logs)

    claude = harness == "claude"
    steps = (lambda: wait_step(1, ready, "at_prompt with an empty composer"
                               + (" and model status" if harness == "codex" else "")),
             # ak puts a line off in a start's first moments, and its own passes try it again.
             lambda: send_step(2, HEADS, patience=wait),
             lambda: wait_step(3, working, "working"),
             second_line,
             lambda: wait_step(5, at_empty, "at_prompt with an empty composer again", live=claude))
    if claude:
        steps += (lambda: send_step(6, line=QUESTION),
                  lambda: wait_step(7, asking, "asking with the first option selected", live=True),
                  answer,
                  lambda: wait_step(9, at_empty, "at_prompt after the answer", live=True))
    for step in steps:
        if (code := step()) is not None:
            return code
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Probe a seat through watch.")
    parser.add_argument("name", help="seat name")
    parser.add_argument("--wait", type=whole_seconds, default=120, metavar="SECONDS")
    parser.add_argument("--send-status", action="store_true",
                        help=f"exit {NO_ENTER} where step 2 fails with no Enter, {ENTERED} after one")
    args = parser.parse_args(argv)
    return probe(args.name, args.wait, args.send_status)


if __name__ == "__main__":
    sys.exit(main())
