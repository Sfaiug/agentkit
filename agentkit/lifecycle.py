"""Recorded lifecycle events and their meaning, without screen or notification machinery.

A callback and the watcher read the same facts and manifest. Keeping that read here lets a
completed tool check whether it answered a question without starting the watcher's imports.
"""
import json
import math

from . import config

LIVE = ("asking", "working", "at_prompt", "draft")


def facts(name):
    """The last lifecycle event that seat's own harness reported, or {}."""
    try:
        data = json.loads(config.hook_facts_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError, config.Error):
        return {}
    return data if isinstance(data, dict) else {}


def handed_over(payload):
    """The background work a Stop hands over, as `background_tasks` or `backgroundTasks` -- an
    empty list when there is none -- or None from a harness whose Stop lists none."""
    found = payload.get("background_tasks")
    found = found if found is not None else payload.get("backgroundTasks")
    return found if isinstance(found, list) else None


# A watch, not work: the comment watch on an artifact a seat published stays in a Stop's list
# for the rest of the session.  Neither a wait (`waits_on`) nor work a dead seat owes.
WATCH = "monitor"


def waits_on(payload):
    """Work this seat started in its own harness that has not reported back yet.

    A harness hands its Stop hook the agents and commands it still has in flight -- the ones
    whose task notification has not arrived.  Each of them wakes the seat again when it settles,
    so a stop on them is a wait.  A watch (`WATCH`), counted, held the seat working for days.
    Nor is a `shell` in `background_tasks`: a background `sleep` or poll loop is no wait, since
    the harness kills it under memory pressure; a seat waits through `ak wait`.  Nor is a
    `terminal` or an `agent` a plugin adds, whose end starts no turn.  The other spelling's
    tasks count as before, their types never captured.
    """
    idle = ((WATCH, "shell", "terminal", "agent") if payload.get("background_tasks") is not None
            else (WATCH,))
    return any(isinstance(task, dict) and task.get("type") not in idle
               for task in handed_over(payload) or ())


def failure_fields(payload, sub=False):
    """The `text` and optional `error` a parent StopFailure carries, kept apart so `watch`
    still matches the transcript on `text` alone.  A sub-agent or ambiguous `agent_type`
    supplies neither, and non-StopFailure payloads supply none."""
    if sub or not isinstance(payload, dict) or payload.get("hook_event_name") != "StopFailure":
        return {"text": ""}
    said = payload.get("last_assistant_message")
    kind = payload.get("error")
    error = kind.strip() if isinstance(kind, str) else ""
    return {"text": said if isinstance(said, str) else "",
            **({"error": error} if error else {})}


def stop_fact(session, payload, at, held=False, sub=False):
    """The Stop or StopFailure of a payload handing over background work, heard `at`, as its one
    writer puts it down: hooks/orchestrator-stop.sh where the harness runs it, hooks/seat-state.sh
    on a harness that is nudged instead (`watch.stop_enforced`) and on StopFailure.  Its kind is
    `held` for a stop sent back and `background` for one waiting on work in flight; beside it,
    `holds` lists the type of each task still in flight, shells and monitors too (`held_work`) --
    empty when the payload listed none, so `merge` clears earlier work and omits the key on
    disk.  A parent StopFailure keeps its `failure_fields`; a successful Stop or sub-agent leaves
    `text` empty and adds no `error`.  A child StopFailure marks itself `child` (`True` when it
    carries no work, `"work"` when it lists tasks) so `config.record_hook_fact` tells blank child
    reports, nonempty child work, and parent facts apart even when holds are inherited."""
    tasks = handed_over(payload)
    holds = [str(task.get("type") or "task") for task in tasks or ()
             if isinstance(task, dict)]
    event = payload.get("hook_event_name")
    name = event if isinstance(event, str) and event else "Stop"
    return {"session": session,
            "event": name,
            "kind": "held" if held else "background" if waits_on(payload) else "",
            **failure_fields(payload, sub=sub), "at": at,
            **({"holds": holds} if holds or tasks is not None else {}),
            **({"child": "work" if holds else True} if sub and name == "StopFailure" else {})}


def held_work(fact):
    """The type of each background task the seat's harness listed in flight at its last Stop
    (`stop_fact`), or [] -- as for a harness whose Stop lists none.  No move off an account
    with usage left cuts that work off."""
    holds = fact.get("holds") if isinstance(fact, dict) else None
    return [str(task) for task in holds] if isinstance(holds, list) else []


def _holds_at(standing):
    """Before holds_at, only a Stop or a parent failure waiting on background work proves
    when the list was heard. Even a failure with holds could have inherited them."""
    if "holds_at" in standing or standing.get("child") is not None:
        return standing.get("holds_at")
    event = standing.get("event")
    if event == "Stop" or (event == "StopFailure" and standing.get("kind") == "background"):
        return standing.get("at")


def _child_work_at(standing):
    """A bare child carries the work time in its marker. A parent carrying that same
    work must drop the marker and still distinguish its time from the last parent list."""
    child = standing.get("child")
    if child == "work":
        return standing.get("at")
    if type(child) in (int, float):
        return child
    return standing.get("child_work_at")


def _newer(at, previous):
    return type(previous) not in (int, float) or at > previous


def merge(standing, fact, keep):
    """Keep the newest event and the newest parent list independently, or return None to
    leave the record alone. Even an empty list keeps its time so late work cannot reappear."""
    child = fact.get("child")
    sc = standing.get("child")
    if child is True and standing and sc is None:
        return
    # A blank child yields to the parent, but work it inherited still has its own time.
    parent_over_blank = child is None and (sc is True or type(sc) in (int, float))
    at = sc if parent_over_blank else standing.get("at")
    late = type(at) in (int, float) and at > fact["at"]

    event = fact.get("event")
    listed = event in ("Stop", "StopFailure") and isinstance(fact.get("holds"), list)
    holds_at = _holds_at(standing)
    parent_list = child is None and (listed or event == "Stop" and not late)
    newer_list = parent_list and _newer(fact["at"], holds_at)
    if (late and not newer_list) or keep({} if parent_over_blank else standing):
        return

    written = dict(standing if late else fact)
    # Newer child work can outlive a parent list. Once it ends, the list's time must
    # still prevent an older parent report from bringing back work.
    if newer_list:
        holds_at = fact["at"]
    if holds_at is not None:
        written["holds_at"] = holds_at

    child_at = _child_work_at(standing)
    replace_work = listed if child is not None else newer_list and _newer(holds_at, child_at)
    if replace_work:
        work = held_work(fact)
        written.pop("child_work_at", None)
    elif late:
        return written
    else:
        work = held_work(standing)
        if type(child_at) in (int, float):
            written["child" if child is True else "child_work_at"] = child_at
    if work:
        written["holds"] = work
    else:
        written.pop("holds", None)
    return written


def state(harness, fact):
    """(state, event, evidence, when) the manifest maps that fact to, or (None, "", "", None).

    The hook records the event and its payload; which state it means is the manifest's to say,
    so no harness's vocabulary is spelled out here.
    """
    if not isinstance(fact, dict):
        return None, "", "", None
    event, kind, when = fact.get("event"), fact.get("kind") or "", fact.get("at")
    if (not isinstance(event, str) or not isinstance(when, (int, float))
            or isinstance(when, bool) or not math.isfinite(when)):
        return None, "", "", None
    hooks = config.manifest(harness).get("hooks")
    for entry in (hooks or {}).get("event") or ():
        if not isinstance(entry, dict) or entry.get("name") != event:
            continue
        kinds = entry.get("kinds")
        if isinstance(kinds, list) and kind not in kinds:
            continue
        if entry.get("state") in LIVE:
            text = str(fact.get("text") or "").strip()
            return (entry["state"], f"{event}/{kind}" if kind else event,
                    " ".join((text or event).split()), float(when))
    return None, "", "", None
