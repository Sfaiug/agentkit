"""Compare a draft with current sessions for the inline count, its words and the writer."""

from dataclasses import dataclass, field

from . import config, role_choices, session_rosters

_WORKER_ROLES = (("executor", "workers"), ("reviewer", "reviewers"))
_LISTS = {"orchestrator": "orchestrator", **dict(_WORKER_ROLES)}    # each role's key in continue_with
# On a session's record: the marks new seats' settings gave it that it has held since, a builder or reviewer
# as [role, model, effort], a model to continue with as [role, model].  Its others were made on its own page.
# A record without it has had neither a press there nor an Apply: all it holds was given.
GIVEN = "given"


@dataclass(frozen=True)
class SessionChanges:
    roles: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    switch_orchestrator: bool = False
    preserve_reviewers: dict[str, list[str]] | None = None
    continues: dict[str, list[str]] = field(default_factory=dict)
    drop_back_to: bool = False
    given: list = field(default_factory=list, compare=False)    # the session's GIVEN once it is applied
    # What it takes out of each role and what it adds, for the panel's words; an orchestrator's, the
    # pair it runs and the pool it moves to.  Words alone: no Enter is asked again over them.
    marks: dict[str, tuple[dict[str, list[str]], dict[str, list[str]]]] = field(
        default_factory=dict, compare=False)

    def __bool__(self):
        return bool(self.roles or self.switch_orchestrator or self.continues or self.drop_back_to)

    def with_workers(self, cfg, session):
        """Return `session` with this change's builder and reviewer updates applied sparsely."""
        updates = [(role, key, self.roles[role]) for role, key in _WORKER_ROLES if role in self.roles]
        if not updates and self.preserve_reviewers is None and not self.continues and not self.drop_back_to:
            return session
        if not isinstance(session, dict):
            raise config.Error("session must be a table")
        updated = {**session, **({"continue_with": {**(session.get("continue_with") or {}), **self.continues}}
                                 if self.continues else {})}
        changed = updated != session
        if self.drop_back_to:
            changed |= updated.pop("back_to", None) is not None
        for role, key, target in updates:
            changed |= _apply_role(cfg, session, updated, role, key, target)
        if "reviewer" not in self.roles and self.preserve_reviewers is not None:
            drifted = role_choices.implicit_reviewers(updated) and updated.get("workers") != session.get("workers")
            if drifted or set(_pairs(role_choices.marked(cfg, updated, "reviewer"))) != set(
                    _pairs(self.preserve_reviewers)):
                changed |= _apply_role(cfg, session, updated, "reviewer", "reviewers",
                                       self.preserve_reviewers, force_key=drifted)
        if changed and updated.get("workers") == [] and "reviewers" not in updated:
            # Empty builders are valid only once reviewers is explicit on the record.
            updated["reviewers"] = []
        return {**updated, GIVEN: self.given} if changed else session


def _merged(held, original, target):
    """`held` less what the draft dropped, then what it adds: one in neither is its own page's."""
    dropped = set(original).difference(target)
    return [one for one in held if one not in dropped] + [one for one in target if one not in held]


def _apply_role(cfg, session, record, role, key, target, *, force_key=False):
    before = role_choices.marked(cfg, session, role)
    changed = False
    if force_key or set(role_choices.marked(cfg, record, role)) != set(target):
        kept = list(dict.fromkeys(n for n in role_choices.names(session, role) if n in target))
        record[key] = kept + [n for n in target if n not in kept]
        changed = True
    raw_table = record.get(role_choices.FIELD)
    table = raw_table if isinstance(raw_table, dict) else {}
    old_choices = table[role] if isinstance(table.get(role), dict) else {}
    choices = dict(old_choices)
    for model, efforts in target.items():
        levels = list(dict.fromkeys(efforts))
        if model in before and set(before[model]) == set(levels):
            continue
        scalar = role_choices.scalar_effort(cfg, session, role, model)
        if scalar is not None and levels == [scalar]:
            choices.pop(model, None)
        else:
            choices[model] = levels
    if choices != old_choices:
        new_table = {**table, role: choices} if choices else {k: v for k, v in table.items() if k != role}
        if new_table:
            record[role_choices.FIELD] = new_table
        else:
            record.pop(role_choices.FIELD, None)
        changed = True
    return changed


def _targets(cfg, draft, selected):
    if isinstance(selected, (str, bytes)):
        raise config.Error(f"selected roles must be a collection of role names, not {selected!r}")
    chosen = set()
    for role in selected:
        if not isinstance(role, str) or role not in config.ROLE_EFFORTS:
            raise config.Error(f"unknown role {role!r}")
        chosen.add(role)
    targets = {role: _pairs(role_choices.marked(cfg, draft, role))
               for role in config.ROLE_EFFORTS if role in chosen}
    if targets.get("orchestrator") == []:
        raise config.Error("selected orchestrator pool must not be empty")
    return targets


def _pairs(marked):
    return [(model, effort) for model, efforts in marked.items() for effort in efforts]


def _grouped(pairs):
    out = {}
    for model, effort in pairs:
        out.setdefault(model, []).append(effort)
    return out


def _running_orchestrator(cfg, session, key="orchestrator"):
    """The pair the seat runs, or `key="back_to"` the one an automatic return would run."""
    model = session.get(key) if isinstance(session, dict) else None
    if not isinstance(model, str) or not model:
        return None
    for table in (session.get("efforts"), cfg.get("models") if isinstance(cfg, dict) else None):
        entry = table.get(model) if isinstance(table, dict) else None
        if isinstance(entry, dict) and isinstance(effort := entry.get("effort"), str):
            return model, effort
    return None


def _shown(cfg, record, role):
    """What the grid shows of `role` in `record`: its marked pairs, and what it continues with."""
    return (_pairs(role_choices.marked(cfg, record, role)),
            (record.get("continue_with") or {}).get(_LISTS[role]) or [])


def _marks(cfg, record):
    """What `record` holds of what GIVEN lists, as it lists them, a model gone from config.toml too."""
    out = []
    for role, _ in _WORKER_ROLES:
        ticks = role_choices.ticks(record, role)
        out += [[role, name, effort] for name in role_choices.names(record, role)
                for effort in ticks.get(name) or [role_choices.scalar_effort(cfg, record, role, name)]]
    return out + [[role, name] for role in _LISTS for name in _shown(cfg, record, role)[1]]


def _given(cfg, record):
    given, held = record.get(GIVEN), _marks(cfg, record)
    if not isinstance(given, list):
        return held
    # None stands for the effort of a model gone at that save, whatever its entry said before or says since
    return [one for one in held if one in given or [*one[:-1], None] in given or one[-1] is None
            and any(isinstance(was, list) and was[:-1] == one[:-1] for was in given)]


def noted(cfg, before, after):
    """`after`, what a save makes of a session's record `before`, with GIVEN less what it took out:
    put back later, that is its own.  An Apply has said what it gave, but sees no model gone from
    config.toml: one the record still names stays given, for when it is back."""
    had, held = _given(cfg, before), _marks(cfg, after)
    if held == _marks(cfg, before) and after.get(GIVEN) == before.get(GIVEN):
        return after
    given = had if after.get(GIVEN) == before.get(GIVEN) else after[GIVEN]
    gone = [one for one in had if one[1] not in config.offered(cfg)]
    return {**after, GIVEN: [one for one in held if one in given or one in gone]}


def roles_shown(cfg, record=None):
    """What `record`, or new seats' settings, show of each role, in no order: a mark taken off and put back
    goes last.  A model continued with is still named once marked or taken out, but shown as that no more;
    one a seat runs away from its main (`back_to`) is shown as continued with (orch.role_texts)."""
    record = cfg["defaults"] if record is None else record
    offered, shown = set(config.offered(cfg)), {}
    for role in config.ROLE_EFFORTS:
        pairs, names = _shown(cfg, record, role)
        if role == "orchestrator" and record.get("back_to"):
            names = [*names, record["orchestrator"]]
        shown[role] = {*pairs, *offered.intersection(names).difference(name for name, _ in pairs)}
    return shown


def differing(cfg, one, other):
    """The roles two drafts show differently."""
    return {role for role in config.ROLE_EFFORTS if _shown(cfg, one, role) != _shown(cfg, other, role)}


def either(cfg, original, draft, selected, after=None):
    """`original` with what `draft` shows of the `selected` roles too, once that is applied: a
    later draft without it takes it out again, as it does what new seats started with.  Given
    `after`, the draft next, with only the marks it takes out, not one changed for another."""
    out = {**original, "reviewers": list(role_choices.reviewers(original) or ()),
           "continue_with": dict(original.get("continue_with") or {}),
           role_choices.FIELD: dict(original.get(role_choices.FIELD) or {})}
    for role in selected:
        (pairs, names), (more, others) = (_shown(cfg, one, role) for one in (original, draft))
        if after is not None:
            left = _pairs(role_choices.marked(cfg, after, role))
            changed = {m for m, _ in set(left).difference(more)}
            more, others = [(m, e) for m, e in more if (m, e) not in left and m not in changed], []
        marks = _grouped(dict.fromkeys([*pairs, *more]))
        out[role_choices.FIELD][role] = marks
        out["continue_with"][_LISTS[role]] = list(dict.fromkeys([*names, *others]))
        if role != "orchestrator":
            out[_LISTS[role]] = list(marks)
    return out


def changes(cfg, session, original, draft, selected):
    """Report changed marks, whether to switch orchestrators and which reviewers to keep."""
    return _changes(cfg, session, original, draft, _targets(cfg, draft, selected))


def _changes(cfg, session, original, draft, targets):
    roles, switch_orchestrator, drop_back_to, continues, marks = {}, False, False, {}, {}
    had = _given(cfg, session)
    given = [one for one in had if one[0] not in targets]
    for role, target in targets.items():
        # A marked model may stay in this list: readers let the mark win, and a seat moved off its
        # main returns there only while the model it runs is in it (watch.continue_marks).
        lists = [(one.get("continue_with") or {}).get(_LISTS[role], []) for one in (session, original, draft)]
        gave = [name for name in lists[0] if [role, name] in had]
        if (names := _merged(lists[0], [*lists[1], *gave], lists[2])) != lists[0]:
            continues[_LISTS[role]] = names
        given += [[role, name] for name in lists[2]]
        if role == "orchestrator":
            target_set, running = set(target), _running_orchestrator(cfg, session)
            has_back = isinstance(session.get("back_to"), str) and bool(session["back_to"])
            if (_running_orchestrator(cfg, session, "back_to") if has_back else running) not in target_set:
                drop_back_to = has_back and running in target_set
                switch_orchestrator = not drop_back_to
                if switch_orchestrator:
                    marks[role] = _grouped([running] if running else []), _grouped(target)
            continue
        current = _pairs(role_choices.marked(cfg, session, role))
        was = role_choices.marked(cfg, original, role)
        gone = was.keys() - {m for m, _ in target}       # models dropped whole leave at every effort
        gave = [(m, e) for m, e in current if [role, m, e] in had]
        merged = _merged([(m, e) for m, e in current if m not in gone], _pairs(was) + gave, target)
        given += [[role, m, e] for m, e in target]
        if set(merged) != set(current):
            roles[role] = _grouped(merged)
            marks[role] = (_grouped(one for one in current if one not in merged),
                           _grouped(one for one in merged if one not in current))
    preserve = (role_choices.marked(cfg, session, "reviewer")
                if "executor" in roles and "reviewer" not in roles
                and role_choices.implicit_reviewers(session) else None)
    return SessionChanges(roles=roles, switch_orchestrator=switch_orchestrator,
                          preserve_reviewers=preserve, continues=continues,
                          drop_back_to=drop_back_to, given=given, marks=marks)


def batch(cfg, records, checked, original, draft, selected):
    """Return proposed changes by name and refused names, both in listed order."""
    targets = _targets(cfg, draft, selected)
    if not targets:
        return {}, []
    checked = set(checked)
    ticked = {name: record for name, record in records.items() if name in checked}
    proposed, refused = {}, []
    for name, session in config.session_selections(cfg, ticked).items():
        if session_rosters._group_key(cfg, session)[0] != "model":
            refused.append(name)
        elif change := _changes(cfg, session, original, draft, targets):
            proposed[name] = change
    return proposed, refused


def unticked(cfg, records, original, draft, selected):
    """The roles not `selected` in which some of `records` would change; none for a pool left empty."""
    return [role for role in config.ROLE_EFFORTS if role not in selected
            and (role != "orchestrator" or role_choices.marked(cfg, draft, role))
            and batch(cfg, records, records, original, draft, {role})[0]]


def own_marks(cfg, records, original, draft, rest):
    """{roles: names} of the `records`, by the roles in which they would still show what `draft` does not
    once the `rest` are applied too, and under () those whose record cannot be read."""
    def shown(one):     # a model continued with at the effort beside its mark
        return {role: {mark if isinstance(mark, tuple) else (mark, role_choices.scalar_effort(cfg, one, role, mark), None)
                       for mark in marks} for role, marks in roles_shown(cfg, one).items()}
    own, given = {}, shown(draft)
    for name, one in config.session_selections(cfg, records).items():
        roles = ()
        if session_rosters._group_key(cfg, one)[0] == "model":
            one = changes(cfg, one, original, draft, rest).with_workers(cfg, one)
            held = shown(one)
            # its main orchestrator is no mark of its own: outside the pool it would change
            held["orchestrator"].discard(
                _running_orchestrator(cfg, one, "back_to" if one.get("back_to") else "orchestrator"))
            if not (roles := tuple(role for role in held if held[role] - given[role])):
                continue
        own.setdefault(roles, []).append(name)
    return own


def kept(cfg, records, proposed, role):
    """{model: efforts} that some of `records` mark in `role` once `proposed` is applied."""
    return _grouped(dict.fromkeys(
        pair for name, one in config.session_selections(cfg, records).items() for pair in _pairs((
            proposed[name].roles if name in proposed else {}).get(role, role_choices.marked(cfg, one, role)))))


def given_models(cfg, records, proposed, pool=()):
    """Model names `proposed` actually adds to `records` (or moves any of them to from `pool`)."""
    out = set(pool) if any(c.switch_orchestrator for c in proposed.values()) else set()
    for name, session in config.session_selections(cfg, {n: records[n] for n in proposed}).items():
        if not session:
            continue
        change = proposed[name]
        for role, target in change.roles.items():
            before = set(_pairs(role_choices.marked(cfg, session, role)))
            out.update(m for m, _ in set(_pairs(target)) - before)
        held = session.get("continue_with") or {}
        for key, names in change.continues.items():
            out.update(set(names) - set(held.get(key) or ()))
    return out
