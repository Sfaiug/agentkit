"""Apply controls and optional session roster under the config grid."""

from unicodedata import normalize

from . import config, orch, session_rosters, terminal


def _groups(cfg, records):
    groups = {}
    for name, selection in config.session_selections(cfg, records).items():
        key = session_rosters._group_key(cfg, selection)
        groups.setdefault(key[1] if key[0] == "model" else None, set()).add(name)
    return groups


def _ascii_label(labels, name):
    return session_rosters._model_label(labels, name).encode("ascii", "backslashreplace").decode()


def _only(groups, checked, labels, room):
    models = groups.keys() - {None}
    if len(models) < 2:
        return None

    model = next((name for name in models if groups[name] == checked), None)
    if model is None:
        return None
    utf8 = terminal.utf8()
    if not utf8 and not session_rosters._model_label(labels, model).isascii():
        return None

    def label(name):
        display = session_rosters._model_label if utf8 else _ascii_label
        return normalize("NFC", terminal.plain(display(labels, name)))

    shown = label(model)
    if None in groups and shown == "Unreadable record":
        return None
    # Escaping a character or breaking a long word can make two labels look alike.
    wrapped = terminal.wrap(shown, room)
    others = (models | labels.keys()) - {model}
    if all(terminal.wrap(label(other), room) != wrapped for other in others):
        return shown


def _selection(checked, total, groups, labels, room):
    count = len(checked)
    if not count:
        return "None selected"
    if count == 1:
        return terminal.plain(next(iter(checked)), spaced=True).strip()
    if count == total:
        return f"All {total} selected"
    summary = f"{count} of {total} selected"
    if only := _only(groups, checked, labels, room):
        summary += (" · " if terminal.utf8() else "  ") + f"{only} only"
    return summary


def _status(included, count, changes):
    if not count:
        return "Choose sessions"
    if not included:
        return "Select a role"
    if not changes:
        return "Already up to date"
    if count == 1:
        return "1 session will change"
    return f"{changes} of {count} sessions will change"


def render(cfg, included, records, checked, changes, expanded=False, *, labels, at=None, width=None):
    """Return matrix lines, places and ordered targets for the listed raw session records."""
    room = terminal.layout_width(width)
    checked = records.keys() & checked
    utf8 = terminal.utf8()
    groups = _groups(cfg, records) if 1 < len(checked) < len(records) or expanded and not utf8 else {}
    lines, places, targets = [], {}, []
    on, off, closed, opened = ("■", "□", "▸", "↓") if utf8 else ("#", ".", ">", "v")

    def row(controls, title=""):
        lead = ""
        if title:
            size = sum(3 + terminal.cells(text) for _, text in controls)
            if terminal.cells(title) + 1 + size > room:
                lines.append(title)
                title = ""
            lead = title + "  "
        spans = []
        for target, text in controls:
            if spans:
                lead += " "
            first = terminal.cells(lead) + 3
            size = terminal.cells(text)
            spans.append((first, first + size - 1, 0, target))
            targets.append(target)
            if target == at:
                lead += terminal.highlight("  " + terminal.selected(text, 1, size), band=False)
            else:
                lead += "  " + text
        places[len(lines)] = (None, spans)
        lines.append(lead)

    roles = []
    for role, label in zip(config.ROLE_EFFORTS, orch.ROLE_HEADS):
        mark = terminal.styled(on, "accent") if role in included else terminal.styled(off, "dim")
        roles.append((("role", role), f"{mark} {label}"))
    row(roles, "  " + terminal.styled("Apply to current sessions", "bold"))

    arrow = terminal.styled(opened if expanded else closed, "accent")
    row([(("choose",), f"{arrow} Choose sessions")])
    summary = _selection(checked, len(records), groups, labels, room - 4)
    if terminal.cells(lines[-1]) + 2 + terminal.cells(summary) <= room:
        lines[-1] += "  " + terminal.styled(summary, "muted")
    else:
        lines.extend("    " + terminal.styled(part, "muted")
                     for part in terminal.wrap(summary, room - 4, spaced=True))

    if expanded:
        if not utf8:
            # Include removed models and escape before the roster measures its buttons.
            labels = {name: _ascii_label(labels, name) for name in (labels.keys() | groups.keys()) - {None}}
        roster, spans, buttons = session_rosters.render(
            cfg, records, checked, labels=labels, at=at, width=room)
        places.update((len(lines) + row, place) for row, place in spans.items())
        lines.extend(roster)
        targets.extend(buttons)

    status = _status(included, len(checked), changes)
    lines.extend("  " + terminal.styled(part, "muted") for part in terminal.wrap(status, room - 2))
    return lines, places, targets
