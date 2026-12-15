"""After-merge alerts ak accepted, each kept beside the episode that owns it in the watcher's state.

`state["release_alerts"]` maps each alert's id to its record, in the one dictionary
`watch.after_merge_checks` already saves: a save writes a pending notice and its record
together or neither, and the next save carries both after one was lost.  A record's fields:

- `alert_id`: one per accepted episode, carried as `alert` by its pending notice; two episodes
  of one run and merge commit are two alerts.
- `run_id`, `merge_sha`: the run handed back and the merge commit its notice names.
- `detected_at`: when the watcher accepted the episode as pending.
- `handback_recorded_at`: when ak marked that episode notified, its line entered at a seat's
  prompt, not that anyone read it; None while it waits, and for good once superseded first.
- `deployment_at_detection`: the run record's last `deployed_passed` at acceptance where the run
  declares `deployed:` and holds a Boolean reading, else None.  Not what was deployed at the
  failed check, nor at the handback.

A pending notice from before these records carries no `alert` and stays unattributed.
"""

import uuid

from . import history

STORE = "release_alerts"
FIELDS = ("alert_id", "run_id", "merge_sha", "detected_at", "handback_recorded_at",
          "deployment_at_detection")


def accept(state, pending, st, at):
    """Give the `pending` notice just accepted a new alert detected `at`; `st` is its run's
    record as read then, None where it could not be."""
    st = st or {}
    reading = st.get("deployed_passed")
    alert_id = pending["alert"] = uuid.uuid4().hex
    if not isinstance(state.get(STORE), dict):
        state[STORE] = {}
    state[STORE][alert_id] = {
        "alert_id": alert_id, "run_id": pending["run"], "merge_sha": pending["sha"],
        "detected_at": at, "handback_recorded_at": None,
        "deployment_at_detection": reading if st.get("deployed") and isinstance(reading, bool) else None}


def handed_back(state, pending, at):
    """Mark the alert `pending` carries handed back `at`, never before its detection; the first
    mark stands."""
    entry = _owned(state, pending)
    if entry and entry["handback_recorded_at"] is None:
        entry["handback_recorded_at"] = max(at, entry["detected_at"])


def prune(state, now):
    """Keep each record a pending notice carries, and any other whole one detected or handed
    back within `history.REWRITE_WINDOW` of `now`."""
    episodes = state.get("after_merge")
    owned = (_owned(state, episode.get("pending"))
             for episode in (episodes.values() if isinstance(episodes, dict) else ())
             if isinstance(episode, dict))
    carried = {entry["alert_id"] for entry in owned if entry}
    records = state.get(STORE)
    for alert_id, entry in list(records.items() if isinstance(records, dict) else ()):
        if alert_id not in carried and not (_whole(alert_id, entry) and now - max(
                entry["detected_at"], entry["handback_recorded_at"] or 0) < history.REWRITE_WINDOW):
            del records[alert_id]


def alerts(state, run_id):
    """Run `run_id`'s whole records, earliest detection first, whatever order the mapping came
    back in from JSON."""
    records = state.get(STORE) if isinstance(state, dict) else None
    found = [{field: entry[field] for field in FIELDS}
             for alert_id, entry in (records.items() if isinstance(records, dict) else ())
             if _whole(alert_id, entry) and entry["run_id"] == run_id]
    return sorted(found, key=lambda entry: (entry["detected_at"], entry["alert_id"]))


def _owned(state, pending):
    """The whole record `pending` carries, where it names that notice's own run and merge commit."""
    records = state.get(STORE)
    alert_id = pending.get("alert") if isinstance(pending, dict) else None
    entry = records.get(alert_id) if isinstance(records, dict) and isinstance(alert_id, str) else None
    if _whole(alert_id, entry) and (entry["run_id"], entry["merge_sha"]) == (pending.get("run"), pending.get("sha")):
        return entry
    return None


def _time(value):
    # Seconds before the year 2286: a larger JSON integer would overflow the float sums that age it.
    return type(value) in (int, float) and 0 <= value < 1e10


def _whole(alert_id, entry):
    """Whether `entry` holds every field, filed under its own id, handed back no earlier than detected."""
    if not (isinstance(entry, dict) and set(FIELDS) <= entry.keys() and isinstance(alert_id, str)
            and entry["alert_id"] == alert_id):
        return False
    handback = entry["handback_recorded_at"]
    return (all(isinstance(entry[field], str) and entry[field] for field in ("run_id", "merge_sha"))
            and _time(entry["detected_at"])
            and (handback is None or _time(handback) and handback >= entry["detected_at"])
            and type(entry["deployment_at_detection"]) in (bool, type(None)))
