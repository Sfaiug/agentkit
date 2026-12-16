"""Inline Choose sessions dropdown lines and targets for the config screen.

Hides the two-level grouping of listed sessions: first by each seat's actual
running orchestrator model (keeping unreadable records apart from real models),
then by effective roster (running effort when it varies inside the group, plus
marked builds and reviews via role_choices.marked).
"""

import re

from . import config, matrix, role_choices, terminal


def _model_label(cfg, name):
    # Read only from cfg so rendering never stats adapter manifests on disk.
    entry = (cfg.get("models") or {}).get(name)
    if isinstance(entry, dict):
        label = entry.get("label")
        text = label if isinstance(label, str) and label.strip() else (
            config.spoken(re.sub(r"-[0-9]{8}$", "", model.rsplit("/", 1)[-1]), ())
            if (model := config.model_id(entry)) is not None else name)
        if clean := terminal.plain(text, spaced=True).strip():
            return clean
    return terminal.plain(name, spaced=True).strip() or "-"


def _running_effort(cfg, record, model):
    for table in (record.get("efforts"), cfg.get("models")):
        entry = table.get(model) if isinstance(table, dict) else None
        if isinstance(entry, dict) and isinstance(word := entry.get("effort"), str):
            return terminal.plain(word)
    return ""


def _sorted_efforts(levels):
    return tuple(sorted(levels, key=lambda w: (matrix.effort_rank(w), w)))


def _format_role(cfg, choices):
    parts = [f"{_model_label(cfg, n)} {' + '.join(shown)}" if (shown := [
        c for w in _sorted_efforts(es) if (c := terminal.plain(w)) and (c != "none" or len(es) > 1)])
        else _model_label(cfg, n) for n, es in choices.items()]
    return ", ".join(parts) or "none"


def _mark(on, total):
    g = ("■", "−", "□") if terminal.utf8() else ("#", "-", ".")
    return terminal.styled(g[2 if on <= 0 else 0 if on >= total else 1], "dim" if on <= 0 else "accent")


def _lit(text, active):
    return terminal.selected(text, 1, terminal.cells(text)) if active else text


def render(cfg, sessions, checked, *, at=None, width=None):
    """Return `(lines, places, targets)` for the inline Choose sessions dropdown.

    `sessions` is an ordered dict or `(name, record)` sequence of listed seats;
    `checked` holds ticked session names.  `places` maps line indices to
    `(row, cells)` for menu's matrix helpers, and `targets` lists distinct
    stable identities: `("all",)`, `("group", key)`, `("only", key)`, `("session", name)`.
    """
    room, records = terminal.layout_width(width), {}
    for name, record in (sessions.items() if isinstance(sessions, dict) else sessions):
        records.setdefault(name, record)
    items, ticked, lines, places, targets = list(records), {n for n in checked if n in records}, [], {}, []

    def add(text, spans=()):
        if spans:
            places[len(lines)] = ((spans[0][3], [spans[0][:3]]) if len(spans) == 1 else (None, list(spans)))
        lines.append(text.rstrip())

    def emit(lead, hang, chip, text, style, target, mark=None):
        if len(lead) + terminal.cells(chip) <= room:
            return add(lead + _lit(chip, at == target), [(len(lead) + 1, len(lead) + terminal.cells(chip), 0, target)])
        for i, part in enumerate(terminal.wrap(text, max(1, room - len(hang))) or [text]):
            s = terminal.styled(part, style) if style else part
            piece = (f"{mark} {s}" if s else mark) if i == 0 and mark is not None else s
            p = lead if i == 0 else hang
            add(p + _lit(piece, at == target), [(len(p) + 1, len(p) + terminal.cells(piece), 0, target)])

    all_mark = _mark(len(ticked), len(items))
    targets.append(("all",))
    all_chip = f"{all_mark} {terminal.styled('All', 'bold')} {terminal.styled(f'({len(items)})', 'muted')}"
    emit("  ", "    ", all_chip, f"All ({len(items)})", "bold", ("all",), all_mark)

    groups = {}
    for name in items:
        rec = records[name]
        orch = rec.get("orchestrator") if isinstance(rec, dict) else None
        ok = isinstance(orch, str) and orch.strip()
        groups.setdefault(("model", orch) if ok else ("unreadable",), []).append((
            name, _running_effort(cfg, rec, orch) if ok else "",
            role_choices.marked(cfg, rec, "executor") if ok else None,
            role_choices.marked(cfg, rec, "reviewer") if ok else None))

    sep, inner = (" · " if terminal.utf8() else "  "), max(1, room - 4)
    canon = lambda ch: tuple(sorted((m, _sorted_efforts(es)) for m, es in ch.items()))
    for gkey, members in groups.items():
        is_model, gnames, gtarget, otarget = gkey[0] == "model", [n for n, *_ in members], ("group", gkey), ("only", gkey)
        targets.extend((gtarget, otarget))
        label = _model_label(cfg, gkey[1]) if is_model else "Unreadable"
        efforts = {e for _, e, _, _ in members} if is_model else set()
        shared = next(iter(efforts)) if len(efforts) == 1 else ""
        tail = f" {shared} ({len(gnames)})" if shared and shared != "none" else f" ({len(gnames)})"
        head_mark = _mark(sum(n in ticked for n in gnames), len(gnames))
        head = f"{head_mark} {terminal.styled(label, 'bold')}{terminal.styled(tail, 'muted')}"
        only_plain, only = f"Only {label}", terminal.styled(f"Only {label}", "muted")
        gw, ow = terminal.cells(head), terminal.cells(only)
        if 2 + gw + 2 + ow <= room:
            add(f"  {_lit(head, at == gtarget)}  {_lit(only, at == otarget)}",
                [(3, 2 + gw, 0, gtarget), (5 + gw, 4 + gw + ow, 0, otarget)])
        else:
            emit("  ", "    ", head, f"{label}{tail}", "bold", gtarget, head_mark)
            emit("    ", "    ", only, only_plain, "muted", otarget)
        rosters = {}
        for name, effort, builds, reviews in members:
            rosters.setdefault((effort, canon(builds), canon(reviews)) if is_model else None,
                               [effort, builds, reviews, []])[3].append(name)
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
                else:
                    gap = 2 if used else 0
                    parts.append(" " * gap + _lit(chip, at == starget))
                    spans.append((5 + used + gap, 4 + used + gap + w, 0, starget))
                    used += gap + w
            if parts:
                add("    " + "".join(parts), spans)
    return lines, places, targets
