"""The config.toml an answer-key Home's ak reads: the models it may run, each on a harness and a
provider, and which of them orchestrate and work.

A Home starts with the shipped config.default.toml.  `write` replaces it with one naming only
the models a test gives, so ak can pick no other.  A model the shipped config names keeps its
entry there, a test's keys over it; any other name is its own model id on the harness given,
at effort `high`, on that harness's shipped provider.  Each provider named gets its shipped
table, less a `usage_model` naming a model left out (as config.remove_model drops it), else
`mode = "subscription"`.  `audit` is `[audit] on`, false unless given: on, a tick opens an audit
seat by itself.  None writes no `[audit]` table, as a home that never set it.

    from fixtures.akbin import Home
    from fixtures import akconfig
    with Home() as home:
        akconfig.write(home, {"opus": "claude", "beta": {"harness": "codex", "effort": "low"}},
                       workers=["beta"], providers={"openai": {"mode": "payg"}})
        assert akconfig.read(home)["models"]["beta"]["provider"] == "openai"
"""

import json
from pathlib import Path
import sys
import tomllib

SHIPPED_CONFIG = Path(__file__).resolve().parents[2] / "config.default.toml"
_SHIPPED = tomllib.loads(SHIPPED_CONFIG.read_text())
SHIPPED = _SHIPPED["models"]               # name -> its [models.<name>] table as shipped
PROVIDER = {entry["harness"]: entry["provider"] for entry in reversed(SHIPPED.values())}


def write(home, models, *, workers=None, orchestrator=None, reviewers=None, providers=None,
          settings=None, audit=False, extra=""):
    """Write HOME/.agentkit/config.toml and return its path.  `models` maps a name to its
    harness or to keys of its table, or is a list of shipped names; `workers` (all of them
    unless given), `orchestrator` (the first unless given) and `reviewers` (the workers unless
    given) are [defaults]; `providers` maps a provider to its table's keys; `settings` are
    top-level keys; `extra` is TOML appended."""
    models = {name: {} for name in models} if isinstance(models, (list, tuple)) else models
    tables = {}
    for name, spec in models.items():
        entry = {**SHIPPED.get(name, {}), **({"harness": spec} if isinstance(spec, str) else spec)}
        entry.setdefault("model", name)
        entry.setdefault("effort", "high")
        entry.setdefault("provider", PROVIDER.get(entry["harness"], "acme"))
        tables[f"models.{json.dumps(name)}"] = entry
    named = {entry["provider"]: None for entry in tables.values()} | dict(providers or {})
    for provider, keys in named.items():
        if keys is None:
            keys = {key: value for key, value in
                    _SHIPPED["providers"].get(provider, {"mode": "subscription"}).items()
                    if key != "usage_model" or value in models}
        tables[f"providers.{json.dumps(provider)}"] = keys
    if audit is not None:
        tables["audit"] = {"on": audit}
    defaults = {"orchestrator": orchestrator or next(iter(models)),
                "workers": list(models) if workers is None else workers,
                **({"reviewers": reviewers} if reviewers else {})}
    text = _keys(settings or {}) + "\n[defaults]\n" + _keys(defaults)
    for table, keys in tables.items():
        text += f"\n[{table}]\n" + _keys(keys)
    path = home.path / ".agentkit" / "config.toml"
    new = path.with_name("config.new")      # swapped whole, as an ak that is up may read it now
    new.write_text(text + (f"\n{extra.strip()}\n" if extra else ""))
    return new.replace(path)


def read(home):
    """The config ak reads now, parsed."""
    return tomllib.loads((home.path / ".agentkit" / "config.toml").read_text())


def _keys(table):
    return "".join(f"{key} = {_value(value)}\n" for key, value in table.items())


def _value(value):
    # A JSON string, number, boolean or list of them is the same value written in TOML; a dict
    # is an inline table.  A number past the digits every Python writes and reads in decimal,
    # whatever limit it holds (str_digits_check_threshold, the lowest one), is TOML's hex: this
    # process and ak's may hold different ones.
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(key)} = {_value(item)}"
                               for key, item in value.items()) + "}"
    if type(value) is int and value >= 10 ** sys.int_info.str_digits_check_threshold:
        return hex(value)
    return json.dumps(value)
