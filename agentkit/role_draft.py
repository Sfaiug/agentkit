"""Pure effort-checklist edits on an in-memory defaults, seat, or Apply draft."""

from . import config, role_choices


def toggle_effort(cfg, record, role, model, word, offered):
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
    raw_table = record.get(role_choices.FIELD)
    table = raw_table if isinstance(raw_table, dict) else {}
    raw_role = table.get(role)
    choices = raw_role if isinstance(raw_role, dict) else {}
    return {**record, role_choices.FIELD: {**table, role: {**choices, model: updated}}}
