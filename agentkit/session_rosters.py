"""Inline Choose sessions dropdown lines and targets for the config screen.

Hides the two-level grouping of listed sessions: first by each seat's actual
running orchestrator model (keeping unreadable records apart from real models),
then by effective roster (running effort when it varies inside the group, plus
marked builds and reviews via role_choices.marked).
"""

from . import config, matrix, role_choices, terminal


def _running_effort(cfg, record, model):
    for table in (record.get("efforts"), cfg.get("models")):
        entry = table.get(model) if isinstance(table, dict) else None
        if isinstance(entry, dict) and isinstance(word := entry.get("effort"), str):
            return word.strip()
    return ""


def _sorted_efforts(levels):
    return tuple(sorted(levels, key=lambda w: (matrix.effort_rank(w), w)))


def _format_role(cfg, choices):
    parts = []
    for name, levels in choices.items():
        label = terminal.plain(config.model_name(cfg, name), spaced=True).strip() or name
        shown = [w for w in _sorted_efforts(levels) if w and (w != "none" or len(levels) > 1)]
        parts.append(f"{label} {' + '.join(shown)}" if shown else label)
    return ", ".join(parts) if parts else "none"


def _mark(on, total):
    g = ("■", "−", "□") if terminal.utf8() else ("#", "-", ".")
    return terminal.styled(g[2 if on <= 0 else 0 if on >= total else 1], "dim" if on <= 0 else "accent")


def _lit(text, active):
    return terminal.selected(text, 1, terminal.cells(text)) if active else text


def render(cfg, sessions, checked, *, at=None, width=None):
    """Return `(lines, places, targets)` for the inline Choose sessions dropdown.

    `sessions` is an ordered dict or `(name, record)` sequence of listed seats;
    `checked` holds ticked session names.  `places` maps line indices to
    `(None, [(first, last, 0, target), ...])` for menu's matrix helpers, and
    `targets` lists distinct stable identities in order: `("all",)`,
    `("group", key)`, `("only", key)` and `("session", name)`.
    """
    room = terminal.layout_width(width)
    records = {}
    for name, record in (sessions.items() if isinstance(sessions, dict) else sessions):
        records.setdefault(name, record)
    items, ticked = list(records), {name for name in checked if name in records}
    lines, places, targets = [], {}, []

    def add(text, spans=()):
        if spans:
            places[len(lines)] = (None, list(spans))
        lines.append(text.rstrip())

    def emit(lead, hang, chip, text, style, target, mark=None):
        if len(lead) + terminal.cells(chip) <= room:
            first = len(lead) + 1
            return add(lead + _lit(chip, at == target), [(first, first + terminal.cells(chip) - 1, 0, target)])
        for i, part in enumerate(terminal.wrap(text, max(1, room - len(hang))) or [text]):
            styled = terminal.styled(part, style) if style else part
            piece = (f"{mark} {styled}" if styled else mark) if i == 0 and mark is not None else styled
            prefix = lead if i == 0 else hang
            first = len(prefix) + 1
            add(prefix + _lit(piece, at == target), [(first, first + terminal.cells(piece) - 1, 0, target)])

    all_target, all_mark = ("all",), _mark(len(ticked), len(items))
    targets.append(all_target)
    all_chip = f"{all_mark} {terminal.styled('All', 'bold')} {terminal.styled(f'({len(items)})', 'muted')}"
    emit("  ", "    ", all_chip, f"All ({len(items)})", "bold", all_target, all_mark)

    groups = {}
    for name in items:
        record = records[name]
        orch_key = record.get("orchestrator") if isinstance(record, dict) else None
        if isinstance(orch_key, str) and orch_key.strip():
            groups.setdefault(("model", orch_key), []).append((
                name, _running_effort(cfg, record, orch_key),
                role_choices.marked(cfg, record, "executor"), role_choices.marked(cfg, record, "reviewer")))
        else:
            groups.setdefault(("unreadable",), []).append((name, "", None, None))

    sep, inner = (" · " if terminal.utf8() else "  "), max(1, room - 4)
    canon = lambda ch: tuple(sorted((m, _sorted_efforts(es)) for m, es in ch.items()))
    for gkey, members in groups.items():
        is_model, gnames = gkey[0] == "model", [name for name, *_ in members]
        gtarget, otarget = ("group", gkey), ("only", gkey)
        targets.extend((gtarget, otarget))
        label = (terminal.plain(config.model_name(cfg, gkey[1]), spaced=True).strip() or gkey[1]
                 if is_model else "Unreadable")
        efforts = {effort for _, effort, _, _ in members} if is_model else set()
        shared = next(iter(efforts)) if len(efforts) == 1 else ""
        tail = f" {shared} ({len(gnames)})" if shared and shared != "none" else f" ({len(gnames)})"
        head_mark = _mark(sum(n in ticked for n in gnames), len(gnames))
        head_chip = f"{head_mark} {terminal.styled(label, 'bold')}{terminal.styled(tail, 'muted')}"
        only_plain = f"Only {label}"
        only_chip = terminal.styled(only_plain, "muted")
        gw, ow = terminal.cells(head_chip), terminal.cells(only_chip)
        if 2 + gw + 2 + ow <= room:
            add(f"  {_lit(head_chip, at == gtarget)}  {_lit(only_chip, at == otarget)}",
                [(3, 2 + gw, 0, gtarget), (5 + gw, 4 + gw + ow, 0, otarget)])
        else:
            emit("  ", "    ", head_chip, f"{label}{tail}", "bold", gtarget, head_mark)
            emit("    ", "    ", only_chip, only_plain, "muted", otarget)

        rosters = {}
        for name, effort, builds, reviews in members:
            rkey = (effort, canon(builds), canon(reviews)) if is_model else None
            rosters.setdefault(rkey, [effort, builds, reviews, []])[3].append(name)
        for effort, builds, reviews, rnames in rosters.values():
            if is_model:
                clauses = ([f"effort: {effort or 'default'}"] if len(efforts) > 1 else []) + [
                    f"builds: {_format_role(cfg, builds)}", f"reviews: {_format_role(cfg, reviews)}"]
                joined = sep.join(clauses)
                for text in ([joined] if terminal.cells(joined) <= inner
                             else [p for c in clauses for p in (terminal.wrap(c, inner) or [c])]):
                    add("    " + terminal.styled(text, "muted"))
            parts, spans, used = [], [], 0
            for name in rnames:
                starget, shown = ("session", name), terminal.plain(name, spaced=True).strip()
                targets.append(starget)
                mark = _mark(int(name in ticked), 1)
                chip = f"{mark} {shown}" if shown else mark
                w = terminal.cells(chip)
                if parts and (w > inner or used + 2 + w > inner):
                    add("    " + "".join(parts), spans)
                    parts, spans, used = [], [], 0
                if w > inner:
                    emit("    ", "      ", chip, shown, None, starget, mark)
                    continue
                gap = 2 if used else 0
                first = 4 + used + gap + 1
                parts.append((" " * gap) + _lit(chip, at == starget))
                spans.append((first, first + w - 1, 0, starget))
                used += gap + w
            if parts:
                add("    " + "".join(parts), spans)
    return lines, places, targets
