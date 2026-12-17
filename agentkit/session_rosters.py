"""Current sessions selector lines and targets for the config screen.

Hides the two-level grouping of listed sessions: first by each seat's actual
running orchestrator model (keeping records the config reader rejects apart from real models),
then by effective roster (running effort when it varies inside the group, plus
marked builds and reviews via role_choices.marked).
"""

from collections import Counter
from unicodedata import normalize

from . import config, matrix, role_choices, terminal


def model_labels(cfg):
    """Read names once so a redraw never opens a manifest. Compare them as the terminal
    shows them, including equivalent spellings of accented letters."""
    return {key: normalize("NFC", terminal.plain(config.model_name(cfg, key)))
            for key in cfg.get("models", {})}


def _model_label(labels, name):
    return terminal.plain(labels.get(name, ""), spaced=True).strip() or terminal.plain(name) or "-"


def _group_key(cfg, selection):
    name = selection["orchestrator"] if selection else None
    if isinstance(name, str) and (name.strip() or name in cfg.get("models", {})):
        return "model", name
    return ("unreadable",)


def members(targets, key):
    """The seats `render`'s `targets` list under group `key`: a button takes the seats its page
    showed, whatever the records read by the time it is pressed."""
    names, inside = set(), False
    for target in targets:
        if target[0] == "group":
            inside = target[1] == key
        elif inside and target[0] == "session":
            names.add(target[1])
    return names


def _headings(groups, labels, room):
    # A running model can outlive its catalog entry. Compare its displayed name
    # and disambiguating alias after escaping, keeping the raw key for selection.
    def display(text):
        return text if terminal.utf8() else text.encode("ascii", "backslashreplace").decode()

    # Compare both buttons as wrapped, including the effort on the group toggle.
    def captions(label, tail):
        return [normalize("NFC", " ".join(terminal.wrap(text, room)))
                for text in (label + tail, f"Only {label}")]

    headings, used = {}, Counter()
    for key, members in groups.items():
        label = display(_model_label(labels, key[1])) if key[0] == "model" else "Unreadable record"
        efforts = {effort for _, effort, *_ in members}
        shared = next(iter(efforts)) if len(efforts) == 1 else ""
        tail = (f" {shared}" if shared and shared != "none" else "") + f" ({len(members)})"
        headings[key] = label, tail, len(efforts) > 1
        used.update(captions(label, tail))
    for key, (label, tail, varies) in sorted(headings.items()):
        if key[0] == "model" and any(used[text] > 1 for text in captions(label, tail)):
            base = f"{label} [{display(terminal.plain(key[1], spaced=True))}]"
            candidate, number = base, 1
            while any(text in used for text in captions(candidate, tail)):
                number += 1
                candidate = f"{base} #{number}"
            used.update(captions(candidate, tail))
            headings[key] = candidate, tail, varies
    return headings


def _running_effort(cfg, record, model):
    for table in (record.get("efforts"), cfg.get("models")):
        entry = table.get(model) if isinstance(table, dict) else None
        if isinstance(entry, dict) and isinstance(word := entry.get("effort"), str):
            return terminal.plain(word)
    return ""


def _sorted_efforts(levels):
    return tuple(sorted(levels, key=lambda w: (matrix.effort_rank(w), w)))


def _format_role(labels, choices):
    parts = [f"{_model_label(labels, n)} {' + '.join(shown)}" if (shown := [
        c for w in _sorted_efforts(es) if (c := terminal.plain(w)) and (c != "none" or len(es) > 1)])
        else _model_label(labels, n) for n, es in choices.items()]
    return ", ".join(parts) or "none"


def _mark(on, total):
    g = ("■", "−", "□") if terminal.utf8() else ("#", "-", ".")
    return terminal.styled(g[2 if on <= 0 else 0 if on >= total else 1], "dim" if on <= 0 else "accent")


def _lit(text, active, lead="  "):
    if active and not terminal.colour_depth():
        return lead[:-2] + terminal.highlight("  " + text, band=False)
    return lead + (terminal.selected(text, 1, terminal.cells(text)) if active else text)


def adjacent(places, here, step):
    """Move between buttons sharing a line, stopping at either end."""
    for row, cells in places.values():
        if row is None:
            for i, cell in enumerate(cells):
                if cell[3] == here and 0 <= i + step < len(cells):
                    return cells[i + step][3]
    return here


def render(cfg, sessions, checked, *, labels=None, at=None, width=None):
    """Return `(lines, places, targets)` for the current sessions selector.

    `sessions` holds each listed seat's record (config.session_records), read here as the
    config reader reads it; `checked` holds ticked session names.  `places` maps line indices to
    `(row, cells)` for menu's matrix helpers, and `targets` lists distinct
    stable identities: `("all",)`, `("group", key)`, `("only", key)`, `("session", name)`,
    each group's seats after its two buttons (members).
    `labels` defaults to model_labels(cfg) read now; a redrawing screen passes the ones it read once.
    """
    labels = model_labels(cfg) if labels is None else labels
    room, records = terminal.layout_width(width), {}
    for name, record in (sessions.items() if isinstance(sessions, dict) else sessions):
        records.setdefault(name, record)
    records = config.session_selections(cfg, records)
    items, ticked, lines, places, targets = list(records), {n for n in checked if n in records}, [], {}, []

    def add(text, spans=()):
        if spans:
            places[len(lines)] = ((spans[0][3], [spans[0][:3]]) if len(spans) == 1 else (None, list(spans)))
        lines.append(text.rstrip())

    def emit(lead, hang, chip, text, style, target, mark=None):
        if len(lead) + terminal.cells(chip) <= room:
            return add(_lit(chip, at == target, lead), [(len(lead) + 1, len(lead) + terminal.cells(chip), 0, target)])
        for i, part in enumerate(terminal.wrap(text, max(1, room - len(hang))) or [text]):
            s = terminal.styled(part, style) if style else part
            piece = (f"{mark} {s}" if s else mark) if i == 0 and mark is not None else s
            p = lead if i == 0 else hang
            add(_lit(piece, at == target, p), [(len(p) + 1, len(p) + terminal.cells(piece), 0, target)])

    all_mark = _mark(len(ticked), len(items))
    targets.append(("all",))
    emit("  ", "    ", f"{all_mark} {terminal.styled('All', 'bold')} {terminal.styled(f'({len(items)})', 'muted')}",
         f"All ({len(items)})", "bold", ("all",), all_mark)

    groups = {}
    for name in items:
        rec = records[name]
        key = _group_key(cfg, rec)
        ok = key[0] == "model"
        groups.setdefault(key, []).append((
            name, _running_effort(cfg, rec, key[1]) if ok else "",
            role_choices.marked(cfg, rec, "executor") if ok else None,
            role_choices.marked(cfg, rec, "reviewer") if ok else None))

    sep, inner = (" · " if terminal.utf8() else "  "), max(1, room - 4)
    canon = lambda ch: tuple(sorted((m, _sorted_efforts(es)) for m, es in ch.items()))
    headings = _headings(groups, labels, inner)
    for gkey, members in groups.items():
        is_model, gnames, gtarget, otarget = gkey[0] == "model", [n for n, *_ in members], ("group", gkey), ("only", gkey)
        targets.extend((gtarget, otarget))
        label, tail, varies = headings[gkey]
        head_mark = _mark(sum(n in ticked for n in gnames), len(gnames))
        head = f"{head_mark} {terminal.styled(label, 'bold')}{terminal.styled(tail, 'muted')}"
        only_plain, only = f"Only {label}", terminal.styled(f"Only {label}", "muted")
        gw, ow = terminal.cells(head), terminal.cells(only)
        if 2 + gw + 2 + ow <= room:
            add(_lit(head, at == gtarget) + _lit(only, at == otarget),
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
                clauses = ([f"effort: {effort or 'default'}"] if varies else []) + [
                    f"builds: {_format_role(labels, builds)}", f"reviews: {_format_role(labels, reviews)}"]
                joined = sep.join(clauses)
                for text in ([joined] if terminal.cells(joined) <= inner
                             else [p for c in clauses for p in (terminal.wrap(c, inner) or [c])]):
                    add("    " + terminal.styled(text, "muted"))
            parts, spans, used = [], [], 0
            for name in rnames:
                starget, shown, mark = ("session", name), terminal.plain(name, spaced=True).strip(), _mark(int(name in ticked), 1)
                targets.append(starget)
                chip = f"{mark} {shown}" if shown else mark
                w = terminal.cells(chip)
                if parts and (w > inner or used + 2 + w > inner):
                    add("  " + "".join(parts), spans)
                    parts, spans, used = [], [], 0
                if w > inner:
                    emit("    ", "      ", chip, shown, None, starget, mark)
                else:
                    gap = 2 if used else 0
                    parts.append(_lit(chip, at == starget))
                    spans.append((5 + used + gap, 4 + used + gap + w, 0, starget))
                    used += gap + w
            if parts:
                add("  " + "".join(parts), spans)
    return lines, places, targets
