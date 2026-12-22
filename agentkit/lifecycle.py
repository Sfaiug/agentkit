"""Recorded lifecycle events and their meaning, without screen or notification machinery.

A callback and the watcher read the same facts and manifest. Keeping that read here lets a
completed tool check whether it answered a question without starting the watcher's imports.
"""
import json
import math

from . import config

LIVE = ("asking", "working", "at_prompt", "draft")
SUBAGENT_KEYS = ("agent_id", "agentId", "agent_type", "agentType", "subagentType", "subagent_type")


def subagent(event):
    """Is that hook's event a sub-agent's own, by the rule hooks/sub-agent.jq gives the shell
    hooks?"""
    if not isinstance(event, dict):
        return False
    value = None
    for key in SUBAGENT_KEYS:
        if value is None or value is False:
            value = event.get(key)
    return value is not None


def facts(name):
    """The last lifecycle event that seat's own harness reported, or {}."""
    try:
        data = json.loads(config.hook_facts_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError, config.Error):
        return {}
    return data if isinstance(data, dict) else {}


def may_ask(name, harness):
    """Whether that seat's hook fact, read afresh, is a question or cannot rule one out: one its
    manifest gives no state, or a damaged one.  No fact at all is a seat no hook has spoken for."""
    try:
        fact = config._load_json(config.hook_facts_path(name), False)
        return (not isinstance(fact, dict) or not isinstance(fact.get("kind", ""), str)
                or state(harness, fact)[0] in (None, "asking"))
    except FileNotFoundError:
        return False
    except (OSError, OverflowError, config.Error):
        return True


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


def _id(mapping, *keys):
    return next((v for k in keys if isinstance(v := mapping.get(k), str) and v.strip()), None)


def _is_num(val):
    return type(val) in (int, float)


def _anon_owners(tasks, at):
    owners, counts = {}, {}
    for task in tasks if _is_num(at) else ():
        if not isinstance(task, dict):
            continue
        kind = str(task.get("type") or "task")
        tid = _id(task, "id", "task_id", "taskId")
        key = f"t:{tid}" if tid is not None else f"k:{kind}:{counts.setdefault(kind, 0)}"
        if tid is None:
            counts[kind] += 1
        owners[key] = [at, [kind]]
    return owners


def stop_fact(session, payload, at, held=False, sub=False):
    """The Stop or StopFailure of a payload handing over background work, heard `at`, as its one
    writer puts it down: hooks/orchestrator-stop.sh where the harness runs it, hooks/seat-state.sh
    on a harness that is nudged instead (`watch.stop_enforced`) and on StopFailure.  Its kind is
    `held` for a stop sent back and `background` for one waiting on work in flight; beside it,
    `holds` lists the type of each task still in flight, shells and monitors too (`held_work`) --
    empty when the payload listed none, so `merge` clears earlier work and omits the key on
    disk.  A parent StopFailure keeps its `failure_fields`; a successful Stop or sub-agent leaves
    `text` empty and adds no `error`.  A child StopFailure marks itself `child` (`True` when it
    carries no work, `"work"` when it lists tasks) and tracks identified children or anonymous
    task IDs in `child_holds` so `merge` updates only the work that child owns."""
    tasks = handed_over(payload)
    holds = [str(task.get("type") or "task") for task in tasks or ()
             if isinstance(task, dict)]
    event = payload.get("hook_event_name")
    name = event if isinstance(event, str) and event else "Stop"
    owners = {}
    if sub and name == "StopFailure" and tasks is not None:
        if (cid := _id(payload, "agent_id", "agentId")) is not None:
            owners = {f"c:{cid}": [at, holds]}
        else:
            owners = _anon_owners(tasks, at)
            holds = [h for k in sorted(owners) for h in owners[k][1]]
    return {"session": session,
            "event": name,
            "kind": "held" if held else "background" if waits_on(payload) else "",
            **failure_fields(payload, sub=sub), "at": at,
            **({"holds": holds} if holds or tasks is not None else {}),
            **({"child": "work" if holds else True} if sub and name == "StopFailure" else {}),
            **({"child_holds": {"owners": owners}} if owners else {})}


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


def _newer(at, previous):
    return not _is_num(previous) or at > previous


def _work_state(standing):
    ch = standing.get("child_holds")
    if isinstance(ch, dict):
        raw_parent = ch.get("parent")
        parent = [str(h) for h in raw_parent] if isinstance(raw_parent, list) else []
        owners = {k: [v[0], [str(h) for h in v[1]]]
                  for k, v in (ch.get("owners") or {}).items()
                  if isinstance(v, list) and len(v) == 2
                  and _is_num(v[0]) and isinstance(v[1], list)}
        return parent, owners
    holds = held_work(standing)
    if standing.get("child") is not None:
        at = standing["child"] if _is_num(standing.get("child")) else standing.get("at")
        return [], _anon_owners(({"type": h} for h in holds), at)
    if _is_num(standing.get("child_work_at")):
        return [], _anon_owners(({"type": h} for h in holds), standing["child_work_at"])
    return holds, {}


def _apply_work(written, parent, owners):
    holds = [*parent, *(h for k in sorted(owners) for h in owners[k][1])]
    written.pop("holds", None)
    written.pop("child_holds", None)
    written.pop("child_work_at", None)
    if holds:
        written["holds"] = holds
    if owners:
        written["child_holds"] = {**({"parent": parent} if parent else {}), "owners": owners}


def merge(standing, fact, keep):
    """Keep the newest parent event, newest parent list, and per-child work independently, or
    return None to leave the record alone.  A child StopFailure supplies work only, never a
    parent's event, words, error, state or timestamp; an authoritative parent inventory
    supersedes earlier work and retains later child work."""
    is_child = fact.get("child") is not None
    standing_child = standing.get("child") is not None
    standing_parent = bool(standing) and not standing_child
    holds_at = _holds_at(standing)
    parent, owners = _work_state(standing)
    if is_child:
        if keep(standing):
            return
        ch = fact.get("child_holds")
        incoming = (ch.get("owners") if isinstance(ch, dict)
                    else _anon_owners(({"type": h} for h in held_work(fact)), fact["at"])
                    if fact.get("holds") else {})
        changed = False
        if _newer(fact["at"], holds_at):
            for key, (cat, kinds) in (incoming or {}).items():
                if key not in owners or _newer(cat, owners[key][0]):
                    owners[key] = [cat, list(kinds)]
                    changed = True
        late = standing_parent or (_is_num(standing.get("at")) and standing["at"] > fact["at"])
        if late and not changed:
            return
        written = dict(standing if late else fact)
    else:
        late = standing_parent and _is_num(standing.get("at")) and standing["at"] > fact["at"]
        event = fact.get("event")
        listed = event in ("Stop", "StopFailure") and isinstance(fact.get("holds"), list)
        newer_list = (listed or (event == "Stop" and not late)) and _newer(fact["at"], holds_at)
        if (late and not newer_list) or keep({} if standing_child else standing):
            return
        written = dict(standing if late else fact)
        if newer_list:
            holds_at = fact["at"]
            parent = held_work(fact)
            owners = {k: v for k, v in owners.items() if _newer(v[0], holds_at)}
    if holds_at is not None:
        written["holds_at"] = holds_at
    _apply_work(written, parent, owners)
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
