"""Apply controls and optional session roster under the config grid."""

from unicodedata import normalize

from . import config, orch, session_rosters, terminal


def _only(cfg, records, checked, labels):
    groups = {}
    for name, selection in config.session_selections(cfg, records).items():
        key = session_rosters._group_key(cfg, selection)
        groups.setdefault(key[1] if key[0] == "model" else None, set()).add(name)
    unreadable = groups.pop(None, None)
    if len(groups) < 2:
        return None

    def label(model):
        return normalize("NFC", terminal.plain(session_rosters._model_label(labels, model)))

    model = next((name for name, members in groups.items() if members == checked), None)
    if model is None:
        return None
    shown = label(model)
    if unreadable and shown == "Unreadable record":
        return None
    if all(label(other) != shown for other in (groups.keys() | labels.keys()) - {model}):
        return shown


def _selection(checked, total, only):
    count = len(checked)
    if not count:
        return "None selected"
    if count == 1:
        return terminal.plain(next(iter(checked)), spaced=True).strip()
    if count == total:
        return f"All {total} selected"
    summary = f"{count} of {total} selected"
    if only:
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


def _controls(included, total, checked, changes, expanded=False, *, only=None, at=None, width=None):
    """Return lines, matrix_key places, ordered targets and the roster insertion index.

    `included` holds config role names, `checked` the selected session names.
    The roster goes before the status when expanded, after all panel targets.
    """
    room = terminal.layout_width(width)
    lines, places, targets = [], {}, []
    on, off, closed, opened = ("■", "□", "▸", "↓") if terminal.utf8() else ("#", ".", ">", "v")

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
    summary = _selection(checked, total, only)
    if terminal.cells(lines[-1]) + 2 + terminal.cells(summary) <= room:
        lines[-1] += "  " + terminal.styled(summary, "muted")
    else:
        lines.extend("    " + terminal.styled(part, "muted")
                     for part in terminal.wrap(summary, room - 4, spaced=True))

    insert = len(lines)
    status = _status(included, len(checked), changes)
    lines.extend("  " + terminal.styled(part, "muted") for part in terminal.wrap(status, room - 2))
    return lines, places, targets, insert


def render(cfg, included, records, checked, changes, expanded=False, *, labels, at=None, width=None):
    """Return matrix lines, places and ordered targets for the listed raw session records."""
    checked = records.keys() & checked
    only = _only(cfg, records, checked, labels) if 1 < len(checked) < len(records) else None
    lines, places, targets, insert = _controls(
        included, len(records), checked, changes, expanded, only=only, at=at, width=width)
    if expanded:
        roster, spans, buttons = session_rosters.render(
            cfg, records, checked, labels=labels, at=at, width=width)
        lines[insert:insert] = roster
        places.update((insert + row, place) for row, place in spans.items())
        targets.extend(buttons)
    return lines, places, targets
