"""Hide the extra effort lists behind a role's marks. Builders and reviewers still take
their names from the record. An explicit orchestrator pool stands on its own because a
seat runs just one model at one effort, possibly outside that pool.
"""

from . import config

FIELD = "role_choices"


def review_group(workers, reviewers):
    return workers if reviewers is None else reviewers


def _choices(record, role):
    table = record.get(FIELD)
    choices = table.get(role) if isinstance(table, dict) else None
    if not isinstance(choices, dict):
        return {}
    return {name: levels for name, levels in choices.items()
            if isinstance(name, str) and isinstance(levels, list) and levels
            and all(isinstance(word, str) and word.strip() for word in levels)}


def names(record, role, offered=None):
    """Reports also read the orchestrator marks of unvalidated seat records."""
    if role == "orchestrator":
        pool = _choices(record, role)
        if pool and (chosen := [n for n in pool if offered is None or n in offered]):
            return chosen
        main = record.get("back_to")
        return [main if isinstance(main, str) and main else record.get(role)]
    if role == "executor":
        found = record["workers"]
        return list(found) if isinstance(found, list) else found
    if role == "reviewer":
        found = review_group(record["workers"], record.get("reviewers"))
        return list(found) if isinstance(found, list) else found
    raise config.Error(f"{FIELD} has unknown role {role!r}")


def marked(cfg, record, role):
    """Model name to marked efforts, for [defaults] or a seat, before any eligibility check."""
    choices = _choices(record, role)
    models = config.at_efforts(cfg, record)["models"]
    offered = set(config.offered(cfg))
    return {name: list(choices[name]) if name in choices else [config.role_effort(models[name], role)]
            for name in names(record, role, offered) if name in offered}
