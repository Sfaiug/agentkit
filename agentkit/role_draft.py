"""Pure role-choice edits on an in-memory defaults, seat, or Apply draft."""

from . import config, role_choices


def _role_edit(record, role):
    raw_table = record.get(role_choices.FIELD)
    table = raw_table if isinstance(raw_table, dict) else {}
    raw_role = table.get(role)
    return table, raw_role if isinstance(raw_role, dict) else {}


def _with_role(record, table, role, choices):
    return {**record, role_choices.FIELD: {**table, role: choices}}


def _stored_levels(levels):
    return isinstance(levels, list) and bool(levels) and all(isinstance(word, str) for word in levels)


def _starting_effort(cfg, record, model):
    held = record.get("efforts")
    if isinstance(held, dict) and model in held:
        override = held[model]
        if not isinstance(override, dict):
            raise config.Error(f"{model!r} has no usable orchestration effort")
        entry = config.at_efforts(cfg, {"efforts": {model: override}})["models"][model]
    else:
        entry = cfg["models"][model]
    effort = entry.get(config.ROLE_EFFORTS["orchestrator"])
    if not isinstance(effort, str) or not effort.strip():
        raise config.Error(f"{model!r} has no usable orchestration effort")
    return effort


def toggle(cfg, record, role, model, word, offered):
    """Return `record` with `word` toggled for `model` in `role`, or `record` unchanged on its
    last remaining effort.

    Reads the model's current efforts through `role_choices.marked` and copies only the path to
    that model's entry under `role_choices.FIELD`, preserving unrelated fields, dormant choices,
    scalar efforts, and implicit reviews without mutating inputs.
    """
    current = role_choices.marked(cfg, record, role)
    if not isinstance(model, str) or model not in current:
        raise config.Error(f"{model!r} is not marked for {role}")
    if not isinstance(word, str):
        raise config.Error(f"effort must be text, got {word!r}")
    levels = current[model]
    if word in levels:
        if len(levels) == 1:
            return record
        updated = [item for item in levels if item != word]
    else:
        if not word.strip():
            raise config.Error("effort must not be blank")
        if isinstance(offered, (str, bytes)):
            raise config.Error("offered efforts must be a sequence of effort names")
        try:
            available = {item for item in offered if isinstance(item, str) and item.strip()}
        except TypeError as exc:
            raise config.Error("offered efforts must be iterable") from exc
        if word not in available:
            raise config.Error(f"effort {word!r} is not offered for {model}")
        updated = [*levels, word]
    table, choices = _role_edit(record, role)
    return _with_role(record, table, role, {**choices, model: updated})


def toggle_orchestrator(cfg, record, model):
    """Return `record` with `model` toggled in the orchestrator pool, or `record` unchanged on
    its last effective orchestrator.

    Reads the effective pool through `role_choices.marked` and edits only the orchestrator table
    under `role_choices.FIELD`, seeding legacy records from `marked` and keeping running/back_to
    fields, untouched lists, stored order, dormant or unavailable entries, and other roles intact.
    """
    if not isinstance(record, dict):
        raise config.Error("record must be a table")
    if not isinstance(model, str):
        raise config.Error(f"model must be text, got {model!r}")
    role = "orchestrator"
    current = role_choices.marked(cfg, record, role)
    table, choices = _role_edit(record, role)
    if model in current:
        if len(current) == 1:
            return record
        return _with_role(record, table, role, {name: levels for name, levels in choices.items()
                                                if name != model})
    if model not in config.offered(cfg):
        raise config.Error(f"{model!r} is not a configured model")
    effort = _starting_effort(cfg, record, model)
    seeded = {name: efforts for name, efforts in current.items()
              if not _stored_levels(choices.get(name))}
    return _with_role(record, table, role, {**choices, **seeded, model: [effort]})
