"""Compare a draft with current sessions for both the inline count and the writer."""

from dataclasses import dataclass

from . import config, role_choices, session_rosters


@dataclass(frozen=True)
class SessionChanges:
    roles: dict[str, dict[str, list[str]]]
    switch_orchestrator: bool = False
    preserve_reviewers: dict[str, list[str]] | None = None

    def __bool__(self):
        return bool(self.roles)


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


def _running_orchestrator(cfg, session):
    model = session.get("orchestrator") if isinstance(session, dict) else None
    if not isinstance(model, str) or not model:
        return None
    for table in (session.get("efforts"), cfg.get("models") if isinstance(cfg, dict) else None):
        entry = table.get(model) if isinstance(table, dict) else None
        if isinstance(entry, dict) and isinstance(effort := entry.get("effort"), str):
            return model, effort
    return None


def changes(cfg, session, original, draft, selected):
    """Report changed marks, whether to switch orchestrators and which reviewers to keep."""
    return _changes(cfg, session, original, _targets(cfg, draft, selected))


def _changes(cfg, session, original, targets):
    roles, switch_orchestrator = {}, False
    for role, target in targets.items():
        current = _pairs(role_choices.marked(cfg, session, role))
        if role == "orchestrator":
            target_set = set(target)
            switch_orchestrator = _running_orchestrator(cfg, session) not in target_set
            if set(current) != target_set or switch_orchestrator:
                roles[role] = _grouped(target)
            continue
        # A pair absent from both drafts belongs to the session.
        removed = set(_pairs(role_choices.marked(cfg, original, role))).difference(target)
        current_set = set(current)
        merged = [pair for pair in current if pair not in removed]
        merged.extend(pair for pair in target if pair not in current_set)
        if set(merged) != current_set:
            roles[role] = _grouped(merged)
    preserve = (role_choices.marked(cfg, session, "reviewer")
                if "executor" in roles and "reviewer" not in roles
                and role_choices.implicit_reviewers(session) else None)
    return SessionChanges(roles=roles, switch_orchestrator=switch_orchestrator,
                          preserve_reviewers=preserve)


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
        elif change := _changes(cfg, session, original, targets):
            proposed[name] = change
    return proposed, refused
