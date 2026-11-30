"""Probe a seat to prove ak's longest line is sent, its turn reads as working, and a second is sent.

    python3 tests/probe_seat.py NAME [--wait SECONDS]

Reads and types only through `watch` (`screen_state`, `composer_draft`, `type_checked`), looking
in order for: (1) `at_prompt` with an empty composer, (2) `watch.type_checked` returning True for
one line of `watch.longest()` characters asking for a foreground `sleep 20` and a one-word reply,
(3) `working`, (4) `watch.type_checked` returning True, the moment (3) is read, for a second line
of `watch.longest()` characters asking for one word and nothing else, and (5) `at_prompt` with an
empty composer again. Exits 0 if all five are seen in order, else 1 naming on stderr the first
unmet step and the last rows of the screen as ak read them.
"""

import argparse
from pathlib import Path
import re
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, orch, watch  # noqa: E402

POLL = 0.2
ERRORS = (config.Error, OSError, ValueError, TypeError, KeyError, re.error)
HEADS = ("Run sleep 20 in the foreground, then reply with one word: OK.",
         "Run sleep 20 in the foreground, then reply OK.",
         "Run foreground sleep 20, reply OK.")
# The second line's, no longer than any head above, so it fits wherever the first line does.
WORD = ("Reply OK and nothing else.",)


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


def probe(name, wait):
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

    def at_empty(pane):
        return watch.screen_state(harness, pane)[0] == "at_prompt" and watch.composer_draft(harness, pane) == ""

    def wait_step(step, check, label):
        try:
            ok, pane = wait_for(wait, check, read_pane)
            if ok:
                return None
            pane = pane if pane is not None else (seen[0] or "")
            state, rule, _ = watch.screen_state(harness, pane)
            draft = watch.composer_draft(harness, pane)
        except ERRORS as exc:
            return fail(step, str(exc), seen[0] if seen[0] is not None else fresh_pane())
        shown = draft[:60] + "..." if isinstance(draft, str) and len(draft) > 60 else draft
        return fail(step, f"did not read {label} (state={state!r}, rule={rule!r}, draft={shown!r})", pane)

    def send_step(step, heads):
        logs = []
        try:
            line = probe_line(watch.longest(), heads)
            sent = watch.type_checked(session, line, logs.append, harness=harness)
        except ERRORS as exc:
            return fail(step, str(exc), fresh_pane(), logs)
        return None if sent is True else fail(step, f"type_checked returned {sent!r}", fresh_pane(), logs)

    def working(pane):
        return watch.screen_state(harness, pane)[0] == "working"

    steps = (lambda: wait_step(1, at_empty, "at_prompt with an empty composer"),
             lambda: send_step(2, HEADS),
             lambda: wait_step(3, working, "working"),
             # Unjudged whether the turn still runs as this goes in: the first line's `sleep 20`
             # keeps a real seat's running, while a composer holding text hides Claude's working
             # hint and a turn may end between the text and its Enter, which fails nothing.
             lambda: send_step(4, WORD),
             lambda: wait_step(5, at_empty, "at_prompt with an empty composer again"))
    for step in steps:
        if (code := step()) is not None:
            return code
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Probe a seat through watch.")
    parser.add_argument("name", help="seat name")
    parser.add_argument("--wait", type=whole_seconds, default=120, metavar="SECONDS")
    args = parser.parse_args(argv)
    return probe(args.name, args.wait)


if __name__ == "__main__":
    sys.exit(main())
