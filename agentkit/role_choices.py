"""Hide the extra effort lists behind a role's marks. Builders and reviewers still take
their names from the record. An explicit orchestrator pool stands on its own in [defaults]:
a seat runs one model at one effort, drawn from it, and inherits no pool (inherit).
"""

import secrets

from . import config

FIELD = "role_choices"
REMOVED = "removed_choices"     # beside it in [defaults]: the model each removed name's choices are for


def review_group(workers, reviewers):
    return workers if reviewers is None else reviewers


def reviewers(record):
    return record["reviewers"] if "reviewers" in record else record.get("workers")


def implicit_reviewers(record):
    return isinstance(record, dict) and "reviewers" not in record


def _list(value):
    return [name for name in value if isinstance(name, str)] if isinstance(value, list) else []


def _words(levels):
    return (isinstance(levels, list) and levels
            and all(isinstance(word, str) and word.strip() for word in levels))


def _stored(levels):
    # Seat choices may carry any legacy scalar string effort beside newly ticked nonblank ones.
    return isinstance(levels, list) and bool(levels) and all(isinstance(word, str) for word in levels)


def _valid(levels):
    return _words(levels) and len(set(levels)) == len(levels)


def _table(record, role):
    table = record.get(FIELD) if isinstance(record, dict) else None
    choices = table.get(role) if isinstance(table, dict) else None
    return choices if isinstance(choices, dict) else {}


def ticks(record, role):
    """Model name to the efforts `record` lists for it in `role`, none where it holds a plain one."""
    return {name: list(dict.fromkeys(levels)) for name, levels in _table(record, role).items()
            if isinstance(name, str) and _stored(levels)}


def _effort(entry, role):
    if not isinstance(entry, dict):
        return None
    for key in (config.ROLE_EFFORTS[role], "effort"):
        if isinstance(word := entry.get(key), str):
            return word
    return None


def _check_role(role):
    if not isinstance(role, str) or role not in config.ROLE_EFFORTS:
        raise config.Error(f"{FIELD} has unknown role {role!r}")


def names(record, role, offered=None):
    """Reports also read the orchestrator marks of unvalidated seat records."""
    _check_role(role)
    if not isinstance(record, dict):
        return []
    if role == "orchestrator":
        pool = ticks(record, role)
        if pool and (chosen := [n for n in pool if offered is None or n in offered]):
            return chosen
        main = record.get("back_to")
        chosen = main if isinstance(main, str) and main else record.get(role)
        return [chosen] if isinstance(chosen, str) and chosen else []
    if role == "executor":
        return _list(record.get("workers"))
    return _list(reviewers(record))


def scalar_effort(cfg, record, role, name):
    """The single effort `marked` falls back to for `name` in `role` without a `role_choices` entry."""
    held = record.get("efforts") if isinstance(record, dict) else None
    effort = _effort(held.get(name) if isinstance(held, dict) else None, role)
    if effort is None:
        models = cfg.get("models") if isinstance(cfg, dict) else None
        effort = _effort(models.get(name) if isinstance(models, dict) else None, role)
    return effort


def marked(cfg, record, role):
    """Model name to marked efforts, for [defaults] or a seat, before any eligibility check."""
    choices = ticks(record, role)
    offered = set(config.offered(cfg))
    out = {}
    for name in names(record, role, offered):
        if name not in offered or name in out:
            continue
        if name in choices:
            out[name] = list(choices[name])
        elif (effort := scalar_effort(cfg, record, role, name)) is not None:
            out[name] = [effort]
    return out


def draw(cfg, record, role, name, pick=secrets.choice):
    """One of the efforts `name` is marked at in `role`, each as likely; None where it is not.
    Drawn after the model, so a model marked at more of them is drawn no more often."""
    levels = marked(cfg, record, role).get(name)
    return pick(levels) if levels else None


def inherit(cfg, record, explicit):
    """Add active default lists to a new seat after its own choices have been checked.
    Even an empty explicit role replaces that whole role. Scalars stay in efforts.
    Never the orchestrators: nothing draws from them once the seat runs its pair, and its page
    would mark models it neither runs nor falls back to."""
    defaults = checked(cfg.get("defaults", {}), "[defaults]")
    for role, choices in defaults.get(FIELD, {}).items():
        if role == "orchestrator" or role in explicit:
            continue
        active = marked(cfg, defaults, role).keys() & names(record, role)
        if taken := {name: levels for name, levels in choices.items() if name in active}:
            record.setdefault(FIELD, {})[role] = taken


def plain(record, models=None):
    """A seat's `record` with a builder or reviewer ticked at one effort held at it as its plain one,
    which a step on its page moves: ticks are for several.  A model it holds no efforts for starts
    from its entry's in `models`, the config's as it stands unless given."""
    held = record.get("efforts", {})
    for role in ("executor", "reviewer"):
        for name, levels in ticks(record, role).items():
            if len(levels) != 1 or not isinstance(held, dict):
                continue
            if name not in held and models is None:
                models = config.load()["models"]
            own = held[name] if name in held else models.get(name)
            if not isinstance(own, dict):
                continue
            held = {**held, name: {**config.efforts_of(own), config.ROLE_EFFORTS[role]: levels[0]}}
            table = dict(record[FIELD])
            table[role] = {other: kept for other, kept in table[role].items() if other != name}
            record = {**record, "efforts": held,
                      FIELD: {each: kept for each, kept in table.items() if kept or each != role}}
    return record if record.get(FIELD) != {} else {k: v for k, v in record.items() if k != FIELD}


def _check_efforts(cfg, name, levels, prior, path):
    if added := [word for word in levels if word not in prior]:
        # words accepted once stay accepted when a later listing drops them
        entry = config.launch_model(cfg, name)
        allowed = config.efforts(entry["harness"], entry["model"],
                                 lambda harness: config.catalog_held(harness, cfg))
        for word in added:
            if word not in allowed:
                raise config.Error(f"{path}: unknown effort {word!r}, "
                                   f"expected one of {', '.join(allowed)}")


def has_choices(record):
    return any(_table(record, role) for role in config.ROLE_EFFORTS)


def _models(cfg):
    """The model each offered name runs, None where its entry names none."""
    if not all(isinstance(cfg.get(key), dict) for key in ("models", "providers")):
        return {}
    entries = {name: cfg["models"][name] for name in config.offered(cfg)}
    # model_id also returns None for malformed ids, which cannot stand for the harness default.
    return {name: [entry["provider"], entry["harness"], config.model_id(entry) or ""]
            if isinstance(entry.get("model"), str) else None for name, entry in entries.items()}


def _bindings(cfg):
    """Keep unresolved names so an unchanged broken entry is distinct from an addition."""
    bindings = _models(cfg)
    for name in bindings:
        try:
            config.model(cfg, name)
        except config.Error:
            bindings[name] = None
    return bindings


def _removed(record):
    held = record.get(REMOVED) if isinstance(record, dict) else None
    return held if isinstance(held, dict) else {}


def _taken(removed, models):
    """The removed names another model has now. An entry naming no model is not known to be one."""
    return {name for name, was in removed.items() if models.get(name) not in (None, was)}


def settled(cfg, defaults):
    """`defaults` read against the models `cfg` has: a removed name configured again since gives
    its choices back to the same model only. `checked` does so for a name a save brings back."""
    if not (removed := _removed(defaults)):
        return defaults
    models = _models(cfg)
    taken = _taken(removed, models)
    defaults = {**defaults, REMOVED: {n: was for n, was in removed.items() if models.get(n) is None}}
    if not defaults[REMOVED]:
        del defaults[REMOVED]
    if taken and isinstance(table := defaults.get(FIELD), dict):
        defaults[FIELD] = {role: {n: levels for n, levels in choices.items() if n not in taken}
                           if isinstance(choices, dict) else choices for role, choices in table.items()}
    return defaults


def checked(record, where, cfg=None, *, marks=None, previous=None, prior_record=None,
            prior_cfg=None, explicit=()):
    """`record` with its choices' shape checked and empty roles dropped, read as written: a
    model unmarked since keeps its choices for when it is marked again.  Written over `cfg`,
    a new or changed pair, or any in an `explicit` role, also needs a model `marks` give that
    role. Efforts need that model's kept listing unless `previous` held them or `prior_record`
    showed them without a pair. Both count only for the same model across configs. REMOVED
    names the model of each pair whose name `cfg` lacks: another model taking that name gets
    none of them."""
    if FIELD not in record:
        return record
    record, where = dict(record), f"{where}.{FIELD}"
    table = record.pop(FIELD)
    if not isinstance(table, dict):
        raise config.Error(f"{where} must be a table of roles")
    marks = record if marks is None else marks
    if prior_cfg is None:
        offered = same = set(config.offered(cfg)) if cfg is not None else set()
        replaced = taken = set()
    else:
        old, new = _bindings(prior_cfg), _bindings(cfg)
        offered = new.keys()
        same = {name for name, binding in new.items() if binding is not None and old.get(name) == binding}
        replaced = {name for name in new if name not in old or old[name] != new[name]}
        removed, models = _removed(previous), _models(cfg)
        taken = _taken(removed, models)
    inherited = previous is None and prior_cfg is not None
    if inherited:
        previous = prior_cfg.get("defaults")
    kept = {}
    for role, choices in table.items():
        _check_role(role)
        if not isinstance(choices, dict):
            raise config.Error(f"{where}.{role} must be a table of models")
        raw_prior = _table(previous, role)
        shown = marked(prior_cfg or cfg, prior_record, role) if prior_record is not None else {}
        for name, levels in choices.items():
            path = f"{where}.{role}.{name}"
            if not _valid(levels):
                raise config.Error(f"{path} must list distinct nonblank efforts")
            if name not in taken or role in explicit or levels != raw_prior.get(name):
                kept.setdefault(role, {})[name] = list(levels)
            if cfg is None:
                continue
            if role in explicit or levels != raw_prior.get(name) or (inherited and name not in same):
                if name not in offered or (role != "orchestrator" and name not in names(marks, role)):
                    raise config.Error(f"{path} needs a configured model marked for that role")
            elif name not in replaced:
                continue
            # A replacement must support even a dormant pair, but need not be marked for it.
            accepted = raw_prior.get(name, shown.get(name))
            _check_efforts(cfg, name, levels, accepted if name in same and _valid(accepted) else (), path)
    if prior_cfg is not None:
        record.pop(REMOVED, None)
        before = {**_models(prior_cfg), **removed}
        # a removed entry that named no model is no later one's: []
        if gone := {name: before[name] or [] for choices in kept.values() for name in choices
                    if name in before and (name not in models or name in removed and models[name] is None)}:
            record[REMOVED] = gone
    return {**record, FIELD: kept} if kept else record


def set_choices(role, choices):
    """Replace one role's choices for new seats, an empty table clearing them, and return the
    defaults that result.  Clearing a role that holds none writes nothing."""
    _check_role(role)

    def cleared(cfg):   # cfg's defaults as load() gives them, where clearing changes nothing
        table = cfg["defaults"].get(FIELD)
        if choices == {} and (table.get(role, {}) if isinstance(table, dict) else {}) == {}:
            return checked(config._effective(cfg["defaults"], config.offered(cfg), "[defaults]"),
                           "[defaults]")

    # one read, as stored, decides and answers: this edit may repair the role it replaces
    if not config.HOME.exists() and (defaults := cleared(config._load(check_defaults=False))) is not None:
        return defaults     # no lock directory for a write that never comes
    config.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)  # the lock's alone: save makes the rest
    with config._config_lock():     # another writer may have cleared it while this waited
        if (defaults := cleared(cfg := config._load(check_defaults=False))) is None:
            config.save(cfg, {FIELD: {role: choices}})
            defaults = config.load()["defaults"]
        return defaults
