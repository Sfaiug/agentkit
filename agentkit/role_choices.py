"""Hide the extra effort lists behind a role's marks. Builders and reviewers still take
their names from the record. An explicit orchestrator pool stands on its own because a
seat runs just one model at one effort, possibly outside that pool.
"""

from . import config

FIELD = "role_choices"


def review_group(workers, reviewers):
    return workers if reviewers is None else reviewers


def reviewers(record):
    return record["reviewers"] if "reviewers" in record else record.get("workers")


def _list(value):
    return [name for name in value if isinstance(name, str)] if isinstance(value, list) else []


def _choices(record, role):
    table = record.get(FIELD) if isinstance(record, dict) else None
    choices = table.get(role) if isinstance(table, dict) else None
    if not isinstance(choices, dict):
        return {}
    return {name: list(dict.fromkeys(levels)) for name, levels in choices.items()
            if isinstance(name, str) and isinstance(levels, list) and levels
            and all(isinstance(word, str) and word.strip() for word in levels)}


def _effort(entry, role):
    if not isinstance(entry, dict):
        return None
    for key in (config.ROLE_EFFORTS[role], "effort"):
        if isinstance(word := entry.get(key), str):
            return word
    return None


def names(record, role, offered=None):
    """Reports also read the orchestrator marks of unvalidated seat records."""
    if role not in config.ROLE_EFFORTS:
        raise config.Error(f"{FIELD} has unknown role {role!r}")
    if not isinstance(record, dict):
        return []
    if role == "orchestrator":
        pool = _choices(record, role)
        if pool and (chosen := [n for n in pool if offered is None or n in offered]):
            return chosen
        main = record.get("back_to")
        chosen = main if isinstance(main, str) and main else record.get(role)
        return [chosen] if isinstance(chosen, str) and chosen else []
    if role == "executor":
        return _list(record.get("workers"))
    return _list(reviewers(record))


def marked(cfg, record, role):
    """Model name to marked efforts, for [defaults] or a seat, before any eligibility check."""
    choices = _choices(record, role)
    offered = set(config.offered(cfg))
    held = record.get("efforts") if isinstance(record, dict) else None
    out = {}
    for name in names(record, role, offered):
        if name not in offered or name in out:
            continue
        if name in choices:
            out[name] = list(choices[name])
        else:
            effort = _effort(held.get(name) if isinstance(held, dict) else None, role)
            if effort is None:
                effort = _effort(cfg["models"][name], role)
            if effort is not None:
                out[name] = [effort]
    return out
