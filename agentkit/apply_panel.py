"""Apply controls and optional session roster under the config grid."""

from unicodedata import normalize

from . import config, orch, session_rosters, terminal


class SessionSelection:
    """Live session ticks for the apply panel, kept by seat identity across refreshes.

    Exclusions are stored with their records so a renamed exclusion stays unticked while a
    newly listed seat (or a replacement under an old name) starts ticked.  Enter resolves the
    shown ticked seats against live records with the same matching rule, so an unseen arrival
    or replacement is never included.
    """

    def __init__(self, seats=()):
        self.seats = dict(seats)
        self.kept = {}

    @staticmethod
    def seat_token(record):
        """What a seat keeps through a rename, and one made later under its name never has."""
        created = record.get("created")
        return (record.get("cwd"), record.get("session_title")) if created is None else created

    @staticmethod
    def namer(records, aliases=None):
        """Resolve names in `records`, reading `config.session_aliases()` at most once."""
        def name_of(name):
            nonlocal aliases
            if name in records:
                return name
            if aliases is None:
                aliases = config.session_aliases()
            return aliases.get(name, name)
        return name_of

    @classmethod
    def named(cls, name, records, aliases=None):
        """What the seat `name` goes by in `records`: only a rename's pointer is followed, as a
        tmux session of no record may have any name, and none left since they were read."""
        return cls.namer(records, aliases)(name)

    @classmethod
    def _match(cls, pairs, records, name_of):
        if not pairs or not records:
            return []
        return [(now, records[now]) for name, was in pairs
                if (now := name_of(name)) in records
                and cls.seat_token(records[now]) == cls.seat_token(was)]

    @classmethod
    def same(cls, pairs, records, aliases=None):
        """Match `(name, record)` pairs to `records` by rename alias and seat token."""
        return cls._match(pairs, records, cls.namer(records, aliases))

    def refresh(self, seats, records=None, here=None):
        """Update displayed `seats`, carrying exclusions and `here` across renames."""
        self.seats = dict(seats)
        scope = self.seats if records is None else records
        name_of = self.namer(scope)
        self.kept = dict(self._match(self.kept.items(), scope, name_of))
        if here is not None and here[0] == "session":
            return ("session", name_of(here[1]))
        return here

    @property
    def checked(self):
        """Currently ticked session names among the displayed seats."""
        return self.seats.keys() - self.kept.keys()

    def selected(self, live=None):
        """Checked `(name, record)` pairs as last shown, or matched against `live` for Enter."""
        ticked = [(name, record) for name, record in self.seats.items() if name not in self.kept]
        return ticked if live is None else self.same(ticked, live)

    def mark(self, target, targets=()):
        """Apply a selection button (`all`, `group`, `only`, `session`).  Return whether handled."""
        if not isinstance(target, tuple) or not target:
            return False
        kind = target[0]
        if kind == "all":
            names = list(self.seats)
        elif kind == "session" and len(target) == 2:
            names = [target[1]] if target[1] in self.seats else []
        elif kind in ("group", "only") and len(target) == 2:
            names = session_rosters.members(targets, target[1])
        else:
            return False
        if kind == "only":
            self.kept = {name: seat for name, seat in self.seats.items() if name not in names}
        else:
            known = [name for name in names if name in self.seats]
            if self.kept.keys().isdisjoint(known):
                self.kept.update((name, self.seats[name]) for name in known)
            else:
                for name in known:
                    self.kept.pop(name, None)
        return True


def _groups(cfg, records):
    groups = {}
    for name, selection in config.session_selections(cfg, records).items():
        key = session_rosters._group_key(cfg, selection)
        groups.setdefault(key[1] if key[0] == "model" else None, set()).add(name)
    return groups


def _only(groups, checked, labels, room):
    models = groups.keys() - {None}
    if len(models) < 2:
        return None

    model = next((name for name in models if groups[name] == checked), None)
    if model is None:
        return None
    if not terminal.utf8() and not session_rosters._model_label(labels, model).isascii():
        return None

    def label(name):
        shown = session_rosters._display(session_rosters._model_label(labels, name))
        return normalize("NFC", terminal.plain(shown))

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
        summary = terminal.plain(next(iter(checked)), spaced=True).strip()
    elif count == total:
        return f"All {total} selected"
    else:
        summary = f"{count} of {total} selected"
    if only := _only(groups, checked, labels, room):
        summary += (" · " if terminal.utf8() else "  ") + f"{only} only"
    return summary


def first_names(names, fits):
    """Every one of `names` where that `fits`, else the first ones, at least one, and how many more."""
    for count in range(len(names), 0, -1):
        lead = ", ".join(names[:count]) + (f" and {len(names) - count} more"
                                           if count < len(names) else "")
        if count == 1 or fits(lead):
            return lead


def change(proposed, labels, rest=(), own=None):
    """The one change all of `proposed` (current_roles.SessionChanges) make, in the roster's words;
    "" where two differ, one does more than its marks say or what goes reads as what comes.
    Where no ticked role changes a session, `rest` are the others that would, and `own` the
    sessions that differ in another (current_roles.own_marks)."""
    heads = lambda roles: " and ".join(
        head for role, head in zip(config.ROLE_EFFORTS, orch.ROLE_HEADS) if role in roles)
    parts = [heads(rest)] if rest else []
    for roles, names in (own or {}).items():
        what = f"{heads(roles)} marked in " if roles else "unreadable record in "
        parts.append(what + first_names(
            [terminal.plain(name, spaced=True).strip() for name in names],
            lambda lead: terminal.cells(what + lead) <= terminal.layout_width() - 2))
    if parts:
        return "Up to date except " + "; ".join(parts)
    moves = [(role == "orchestrator", *marks) for one in proposed for role, marks in one.marks.items()]
    if not moves or any(one.continues or one.drop_back_to for one in proposed):
        return ""
    _, gone, new = moves[0]
    words = lambda marks: normalize("NFC", session_rosters._display(session_rosters._format_role(labels, marks)))
    arrow, minus = ("→", "−") if terminal.utf8() else ("->", "-")
    same = all(one == moves[0] for one in moves)
    if same and gone and words(gone) == words(new):
        return ""
    if all(one[0] for one in moves):       # each to the same pool, from whatever it runs
        return f"{words(gone)} {arrow} {words(new)}" if same and gone else f"{arrow} {words(new)}"
    if not same:
        return ""
    return "  ".join(f"{sign} {words(marks)}" for sign, marks in (("+", new), (minus, gone)) if marks)


def _status(included, count, changes, what, room):
    """What stands under the controls: how many of `count` sessions change, and `what` in them
    (change) where one line of `room` holds both."""
    if not count:
        return "Choose sessions"
    if not included:
        return "Select a role"
    if not changes:
        return what or "Already up to date"
    who = "1 session" if count == 1 else f"{changes} of {count} sessions"
    named = f"{f'{count} sessions' if 1 < count == changes else who}  {what}"
    return named if what and terminal.cells(named) <= room else f"{who} will change"


def render(cfg, included, records, checked, changes=None, expanded=False, *, labels, what="", at=None,
           width=None):
    """Return matrix lines, places and ordered targets for the listed raw session records.

    With `included` None there are no roles to pick: the disclosure and its roster alone.
    """
    room = terminal.layout_width(width)
    checked = records.keys() & checked
    utf8 = terminal.utf8()
    groups = _groups(cfg, records) if 0 < len(checked) < len(records) else {}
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
            size = terminal.cells(text)
            if spans and terminal.cells(lead) + 3 + size > room:
                places[len(lines)] = (None, spans)
                lines.append(lead)
                lead, spans = "  ", []
            elif spans:
                lead += " "
            first = terminal.cells(lead) + 3
            spans.append((first, first + size - 1, 0, target))
            targets.append(target)
            if target == at:
                lead += terminal.highlight("  " + terminal.selected(text, 1, size), band=False)
            else:
                lead += "  " + text
        places[len(lines)] = (None, spans)
        lines.append(lead)

    if included is not None:
        roles = []
        for role, label in zip(config.ROLE_EFFORTS, orch.ROLE_HEADS):
            mark = terminal.styled(on, "accent") if role in included else terminal.styled(off, "dim")
            roles.append((("role", role), f"{mark} {label}"))
        row(roles, "  " + terminal.styled("Apply to current sessions", "bold"))

    arrow = terminal.styled(opened if expanded else closed, "accent")
    row([(("choose",), f"{arrow} Choose sessions")])

    def under(text):        # the lines `text` takes under the disclosure, none where it fits beside it
        return ([] if terminal.cells(lines[-1]) + 2 + terminal.cells(text) <= room
                else terminal.wrap(text, room - 4, spaced=True))
    summary = _selection(checked, len(records), groups, labels, room - 4)
    if len(checked) == 1:       # its name alone where its model would take another line
        summary = min(summary, _selection(checked, len(records), {}, labels, room - 4),
                      key=lambda text: len(under(text)))
    if parts := under(summary):
        lines.extend("    " + terminal.styled(part, "muted") for part in parts)
    else:
        lines[-1] += "  " + terminal.styled(summary, "muted")

    if expanded:
        roster, spans, buttons = session_rosters.render(
            cfg, records, checked, labels=labels, at=at, width=room)
        places.update((len(lines) + row, place) for row, place in spans.items())
        lines.extend(roster)
        targets.extend(buttons)

    if included is not None:
        status = _status(included, len(checked), changes, what, room - 2)
        lines.extend("  " + terminal.styled(part, "muted")
                     for part in terminal.wrap(status, room - 2, spaced=True))
    return lines, places, targets
