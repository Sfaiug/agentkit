"""Hide the extra effort lists behind a role's marks. Builders and reviewers still take
their names from the record. An explicit orchestrator pool stands on its own because a
seat runs just one model at one effort, possibly outside that pool.
"""

from . import config

FIELD = "role_choices"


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


def _choices(record, role):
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
        pool = _choices(record, role)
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
    choices = _choices(record, role)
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


def _check_new(cfg, marks, role, name, levels, prior, path):
    offered = config.offered(cfg)
    if name not in (offered if role == "orchestrator" else set(offered) & set(names(marks, role))):
        raise config.Error(f"{path} needs a configured model marked for that role")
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


def _bindings(cfg):
    bindings = {}
    for name in config.offered(cfg):
        try:
            entry = config.model(cfg, name)
        except config.Error:
            continue
        # model_id also returns None for malformed ids, which cannot stand for the harness default.
        if isinstance(entry["model"], str):
            bindings[name] = entry["provider"], entry["harness"], config.model_id(entry)
    return bindings


def _same(source, cfg):
    """Keys that still run the same model."""
    old = _bindings(source)
    return {name for name, binding in _bindings(cfg).items() if old.get(name) == binding}


def inherited(source, cfg):
    """Previous choices for keys that still run the same model on a first personal save."""
    if not all(isinstance(source.get(key), dict) for key in ("models", "providers")):
        return None
    same = _same(source, cfg)
    defaults = source.get("defaults")
    return {FIELD: {role: {name: levels for name, levels in _table(defaults, role).items() if name in same}
                    for role in config.ROLE_EFFORTS}}


def checked(record, where, cfg=None, *, marks=None, previous=None, prior_record=None,
            prior_cfg=None, explicit=()):
    """`record` with its choices' shape checked and empty roles dropped, read as written: a
    model unmarked since keeps its choices for when it is marked again.  Written over `cfg`,
    a pair differing from `previous`, or any in an `explicit` role, also needs a model `marks`
    give that role, and an effort it adds needs that model's kept listing, short of the one
    `prior_record` ran it at in that role with no pair, over `prior_cfg` while it runs the
    same model there, else over `cfg`."""
    if FIELD not in record:
        return record
    record, where = dict(record), f"{where}.{FIELD}"
    table = record.pop(FIELD)
    if not isinstance(table, dict):
        raise config.Error(f"{where} must be a table of roles")
    marks = record if marks is None else marks
    offered = set(config.offered(cfg)) if cfg is not None else None
    # a scalar read off another config was accepted for the model it ran there, not its key
    source, ran = (cfg, offered) if prior_cfg is None else (prior_cfg, _same(prior_cfg, cfg))
    kept = {}
    for role, choices in table.items():
        _check_role(role)
        if not isinstance(choices, dict):
            raise config.Error(f"{where}.{role} must be a table of models")
        raw_prior = _table(previous, role)
        # only a pair valid as stored was accepted: one mended from a malformed pair is new
        prior = {name: levels for name, levels in raw_prior.items() if _valid(levels)}
        prior_names = set(names(prior_record, role, offered)) if prior_record is not None else set()
        for name, levels in choices.items():
            path = f"{where}.{role}.{name}"
            if not _valid(levels):
                raise config.Error(f"{path} must list distinct nonblank efforts")
            if cfg is not None and (role in explicit or levels != prior.get(name)):
                accepted = prior.get(name, ())
                if not accepted and name not in raw_prior and name in prior_names and name in ran:
                    if (scalar := scalar_effort(source, prior_record, role, name)) is not None:
                        accepted = (scalar,)
                _check_new(cfg, marks, role, name, levels, accepted, path)
            kept.setdefault(role, {})[name] = list(levels)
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
