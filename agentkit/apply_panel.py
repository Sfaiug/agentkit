"""Controls above the optional session roster on the config screen."""

from . import config, orch, terminal


def _selection(checked, total):
    count = len(checked)
    if not count:
        return "None selected"
    if count == 1:
        return terminal.plain(next(iter(checked)), spaced=True).strip()
    if count == total:
        return f"All {total} selected"
    return f"{count} of {total} selected"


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


def render(included, total, checked, changes, expanded=False, *, at=None, width=None):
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
    summary = _selection(checked, total)
    if terminal.cells(lines[-1]) + 2 + terminal.cells(summary) <= room:
        lines[-1] += "  " + terminal.styled(summary, "muted")
    else:
        lines.extend("    " + terminal.styled(part, "muted")
                     for part in terminal.wrap(summary, room - 4, spaced=True))

    insert = len(lines)
    status = _status(included, len(checked), changes)
    lines.extend("  " + terminal.styled(part, "muted") for part in terminal.wrap(status, room - 2))
    return lines, places, targets, insert
