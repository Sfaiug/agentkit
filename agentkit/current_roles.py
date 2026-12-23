"""Compare a draft with current sessions for both the inline count and the writer."""

from dataclasses import dataclass, field

from . import config, role_choices, session_rosters

_WORKER_ROLES = (("executor", "workers"), ("reviewer", "reviewers"))
_LISTS = {"orchestrator": "orchestrator", **dict(_WORKER_ROLES)}    # each role's key in continue_with


@dataclass(frozen=True)
class SessionChanges:
    roles: dict[str, dict[str, list[str]]]
    switch_orchestrator: bool = False
    preserve_reviewers: dict[str, list[str]] | None = None
    continues: dict[str, list[str]] = field(default_factory=dict)

    def __bool__(self):
        return bool(self.roles or self.continues)

    def _continued(self, session, *keys):
        """A copy of `session` with this change's continue-with lists under `keys`."""
        lists = {key: self.continues[key] for key in keys if key in self.continues}
        return {**session, **({"continue_with": {**(session.get("continue_with") or {}), **lists}}
                              if lists else {})}

    def with_workers(self, cfg, session):
        """Return `session` with this change's builder and reviewer updates applied sparsely."""
        updates = [(role, key, self.roles[role]) for role, key in _WORKER_ROLES if role in self.roles]
        if not updates and self.preserve_reviewers is None and not self.continues:
            return session
        if not isinstance(session, dict):
            raise config.Error("session must be a table")
        updated = self._continued(session, "workers", "reviewers")
        changed = updated != session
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
        return updated if changed else session

    def applied(self, cfg, session):
        """Return `session` with this whole change on it, the orchestrator pool exactly as
        proposed.  Moving the seat into that pool is orch.switch_orchestrator's: this refuses a
        seat not yet running one of its pairs, as a record claiming a failed move would hide it."""
        updated = self._continued(self.with_workers(cfg, session), "orchestrator")
        pool = self.roles.get("orchestrator")
        if pool is None:
            return updated
        if _running_orchestrator(cfg, session) not in _pairs(pool):
            raise config.Error("the session runs no pair of the proposed orchestrator pool yet")
        updated = dict(updated)
        table = updated.get(role_choices.FIELD)
        updated[role_choices.FIELD] = {**(table if isinstance(table, dict) else {}),
                                       "orchestrator": {m: list(e) for m, e in pool.items()}}
        if _running_orchestrator(cfg, session, "back_to") not in _pairs(pool):
            # an automatic return to a main outside the pool would undo the owner's choice
            updated.pop("back_to", None)
        return updated


def _merged(held, original, target):
    """`held` less what the draft dropped, then what it adds: one in neither draft is the session's."""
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


def changes(cfg, session, original, draft, selected):
    """Report changed marks, whether to switch orchestrators and which reviewers to keep."""
    return _changes(cfg, session, original, draft, _targets(cfg, draft, selected))


def _changes(cfg, session, original, draft, targets):
    roles, switch_orchestrator, continues = {}, False, {}
    for role, target in targets.items():
        # A marked model may stay in this list: readers let the mark win, and a seat moved off its
        # main returns there only while the model it runs is in it (watch.continue_marks).
        lists = [(one.get("continue_with") or {}).get(_LISTS[role], []) for one in (session, original, draft)]
        if (names := _merged(*lists)) != lists[0]:
            continues[_LISTS[role]] = names
        current = _pairs(role_choices.marked(cfg, session, role))
        if role == "orchestrator":
            target_set = set(target)
            switch_orchestrator = _running_orchestrator(cfg, session) not in target_set
            if set(current) != target_set or switch_orchestrator:
                roles[role] = _grouped(target)
            continue
        merged = _merged(current, _pairs(role_choices.marked(cfg, original, role)), target)
        if set(merged) != set(current):
            roles[role] = _grouped(merged)
    preserve = (role_choices.marked(cfg, session, "reviewer")
                if "executor" in roles and "reviewer" not in roles
                and role_choices.implicit_reviewers(session) else None)
    return SessionChanges(roles=roles, switch_orchestrator=switch_orchestrator,
                          preserve_reviewers=preserve, continues=continues)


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
