"""config.toml loading, model resolution, and every agentkit path."""

from contextlib import contextmanager, suppress
import copy
import datetime
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path
from string import Template

from . import host, look, pair_clock, parsed, role_choices

REPO = Path(__file__).resolve().parent.parent
STARTED = time.time()   # when this process read its code: every entry imports this module first
BEGAN = None            # os.stat of the folder bin/ak began in, which bin/ak sets (versions.final)


def code_written():
    """The newest write among the modules next to this one, in nanoseconds."""
    newest = 0
    for path in Path(__file__).resolve().parent.glob("*.py"):
        try:
            newest = max(newest, path.stat().st_mtime_ns)
        except OSError:
            pass
    return newest


CODE_WRITTEN = code_written()   # of the code this process read (`update.code_moved`)
HOME = Path.home() / ".agentkit"
PLACES = {"RUNS": "runs", "WT": "wt", "STATE": "state", "SECRETS": "secrets", "TMP": "tmp",
          "ENV": "env", "WORK": "work", "JOBS": "jobs"}
_self = sys.modules[__name__]   # config.STATE and the rest, as this module reads them too


# Python calls __getattr__ for config.STATE and every other place: each follows HOME wherever
# a test or a checkout moves it, so sandboxing HOME alone keeps the owner's real ~/.agentkit out
# of reach.  A test that moved HOME but not STATE once wrote the shipped config's usage reading
# over the owner's, every subscription's reading gone.  Anything patching a place itself keeps
# working, since it shadows this fallback.
def __getattr__(name):
    if name in PLACES:
        return HOME / PLACES[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def tilde(path):
    """`path` as `~/...` under the home directory: what a typed line names stays short
    however deep that directory is."""
    try:
        return f"~/{Path(path).relative_to(Path.home())}"
    except ValueError:
        return str(path)


JOB_DIR_ENV = "AGENTKIT_JOB_DIR"  # the `ak run --bg` job child this receipt belongs to
KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")
HARNESS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")   # a harness name is one path component
# A turn's folder carries its model's name (`executor-<model>`), a retry of it ends in `-retry<n>`
# and a later attempt in `-attempt<n>`, and turns.py tells them apart by those words alone: a
# model named like one would be read as one, so load refuses the name and short_name makes none
RETRY_OR_ATTEMPT = re.compile(r"(^|-)(retry|attempt[0-9]+\Z)")


RUN_DIR_ENV = "AGENTKIT_RUN_DIR"
ADAPTER_DIR_ENV = "AGENTKIT_ADAPTER_DIR"   # adapters/ elsewhere: the offline smoke checks
SESSION_ENV = "AGENTKIT_SESSION"
RULEBOOK_ENV = "AGENTKIT_RULEBOOK"          # the rulebook a launch has written, for its adapter to take
RULEBOOK_DIR_ENV = "AGENTKIT_RULEBOOK_DIR"  # a dry run's: where rulebook.py writes instead of STATE
# where a seat's project rules are read: the full name, since a branch or tag called
# origin/HEAD would win the short one
RULES_REF = "refs/remotes/origin/HEAD"
ACCOUNT_ENV = "AGENTKIT_ACCOUNT"           # which of a provider's `accounts` an adapter call is for
FIRST_PROMPT_ENV = "AGENTKIT_FIRST_PROMPT"  # ... and the line its harness opens on, where it takes one
LOGIN_MOVE_ENV = "AGENTKIT_LOGIN_MOVE"     # the launch's line to restore if it must copy on this login
PROVIDER_ENV = "AGENTKIT_PROVIDER"         # ... and which providers, where a harness runs several's
REMOTE_CONTROL_ENV = "AGENTKIT_REMOTE_CONTROL"  # ... and `on` or `off`, a seat's (remote_control)
DEFAULT_ACCOUNT = "default"                # ... the login it has when it lists none: the empty name
UNATTENDED_ENV = "AGENTKIT_UNATTENDED"   # set below a run loop: what it starts is machinery
# What keeps each harness from updating itself.  Every `ak` takes them into its own environment as
# it starts (bin/ak), so all it starts inherits them: on 27 Dec 2026 a bare `muse --version` in a
# session's shell installed a release `ak update` had never tried.
PINS = {"DISABLE_AUTOUPDATER": "1", "MUSE_NO_AUTO_UPDATE": "1", "MUSE_LAUNCHER_INSTALL": "0",
        "GROK_DISABLE_AUTOUPDATER": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}   # an older agy ignores `1`
CODE = Path.home() / "code"                # where the checkouts live, and where a new seat opens
RENAME_HOPS = 8                            # how many renames a session name is followed through
DEFAULT_MODEL = "default"                  # config.toml: the harness runs its own model, no -m
SESSION_STALE = 7 * 86400                  # a record whose session has been gone this long goes
WATCH_INTERVAL = 3 * 60                    # install.sh's */3 cron line
CONFIG_NAME = "config.toml"                # the one config file, under HOME: never in the checkout
DEFAULT_CONFIG_NAME = "config.default.toml"   # ... whose shipped default install.sh copies there
# Everything ak keeps at the top of HOME.  Anything else there is a session's own, and the
# collector removes it a week after its last change.  history.db-journal stays: one left by a
# writer that crashed before history.db turned WAL is what puts its file back.  config.tmp stays
# so saves overwrite it under _config_lock without sharing a lock with the collector.
OWN = ("agentkit.git", "bin", CONFIG_NAME, "config.tmp", "env", "history.db", "history.db-journal",
       "history.db-wal", "history.db-shm", "history.lock", "history.log", "jobs", "macbridge",
       "rules.md", "runs", "secrets", "state", "tasks", "tmp", "versions", "work", "wt")
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")   # the effort words for a
                               # harness whose adapter manifest names none of its own
EFFORT_ORDER = ("none", "minimal", *EFFORTS)    # every effort word ak knows, the lowest first
CATALOG_TTL = 60               # seconds a login's listing is reused before it is asked again
CATALOG_WAIT = 15              # seconds catalog() waits on a listing before the one it holds
CATALOG_NOW = 0.05             # seconds catalog_now waits on one before the one it holds
# What a change may spend, each a top-level key of config.toml (`policy`): ak's default, the
# floor and what the number means.
# Owner, 21 Oct 2026: larger first reviews merged less often and broke landing more often,
# with no saving in tokens per merged line (14-21 Oct); seats failed all rounds about twice
# as often as workers from the handoff size up, with mostly unrelated context (14 days).
# Added lines only, generated files and unchanged moves aside (`transitions.diff_lines`,
# `transitions.carried_lines`): past either limit, write a smaller task.
# Owner, 18 Nov 2026: ak "should produce quality, but should do this as efficient as possible",
# and the extra rounds "should also be editable in the config limits section".
# Owner, 20 Nov 2026: yes to two or fewer findings left (`transitions.extra_round`).  A failed
# run costs far more than the 10 M tokens a restart was priced at: on plan lines whose first
# task run failed, delivering the change afterwards took 27 M tokens more and happened for 70%
# of them.  The reviewer changed on 17-18 Nov; on the 339 task runs it reviewed 18-20 Nov, all
# rounds pooled, the next round after one finding left merged 53% and left one or two 43%;
# after two, 16% and 65%; after three, 18% and 56%; after four or more, 3% and 26%.  Played
# forward, extra rounds with exactly one left merge 56% of runs at 31.3 M tokens per merged
# change, with one or two 63% at 30.1 M; on the 2,639 runs of the reviewer before (30 Oct-17
# Nov), 89.7% at 17.1 M against 92.5% at 16.6 M.  Three left gains too little to tell.
# 25 Dec 2026: none left counts too, a change its review passed and its checks then failed: until
# then such a run ended with its extra rounds unspent, 35 of them in a week.
# Owner, 20 Nov 2026: yes to ending a run its review left many blocking findings
# (`transitions.rescope`), "the user can choose how many findings should force a rescope".  On
# those 339 runs, after a review that left six or more, 0 of 69 next rounds merged and 5 got
# down to two or fewer; of 40 builds with six or more at their first review, 2 merged in the
# end, each spending about 10 M tokens on two more rounds first.  Build size adds nothing once
# the count is known.
# 23 Dec 2026, tokens weighed by list price: from 15 Dec a task left six or more could go on while
# its fixes made progress.  After its first review 9 of 85 merged, at 23 M per merged change, after
# its second none of 12; outcomes left five or more and started over merged 89%, at 8.5 M.  So the
# number holds without exceptions, and counts findings: two shared a proof in 3 of 2,721 reviews.
# At four it would save 5% and no time.  Tasks of 200-299 lines merge most lines per token.
POLICY = {
    "review_rounds": (3, 0, "the review rounds a change has before it goes back to its orchestrator "
                      "to split or re-scope"),
    "executor_lines": (300, 0, "the most added lines a first review reads"),
    "orchestrator_lines": (50, 0, "the most added lines an orchestrator builds"),
    "extra_rounds": (2, 0, "the further review rounds a change has while its last review left "
                     "two or fewer blocking findings"),
    "rescope_findings": (6, 0, "the blocking findings in one review that send a change back to "
                         "be split or re-scoped"),
}
POLICY_RENAMES = {"rounds": "review_rounds", "review_lines": "executor_lines",
                  "seat_lines": "orchestrator_lines"}
EXECUTORS_OFF = "Executors are off; the orchestrator builds every change itself."
# How a number of rounds opens a sentence; further up, figures.
ROUNDS_SAID = {1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five"}


class Error(Exception):
    """A user-facing error: printed as `ak: <message>` with no traceback."""


def max_gates(cfg=None):
    """Pinned heavy-suite turns, or None when the config leaves the count derived.

    An explicit `max_gates` in the home config file pins the host-wide count, 0
    still meaning no cap; a missing file or a missing key means the count is
    derived from the slice's live headroom, never a shipped number.  `cfg` is that file read.
    """
    path = HOME / CONFIG_NAME
    data = (_read_toml(path) or {}) if cfg is None else cfg
    if "max_gates" not in data:
        return None
    value = data["max_gates"]
    if type(value) is not int or value < 0:
        raise Error(f"{path}: max_gates must be a non-negative integer")
    return value


def _resource_setting(key, environment, default, cfg=None):
    """Read one host gate setting without requiring the model tables in config.toml, or from
    `cfg`, that file read."""
    override = os.environ.get(environment)
    if override is not None:
        try:
            value = float(override) if "." in override else int(override)
        except ValueError as exc:
            raise Error(f"{environment} must be a non-negative number") from exc
        if isinstance(value, bool) or not math.isfinite(value) or value < 0:
            raise Error(f"{environment} must be a non-negative number")
        return value
    path = HOME / CONFIG_NAME
    value = ((_read_toml(path) or {}) if cfg is None else cfg).get(key, default)
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        raise Error(f"{path}: {key} must be a non-negative number")
    return value


def min_free_mb(mem_total_mb=None, *, fallback=3072, cfg=None):
    """Minimum MemAvailable, defaulting to 20% of RAM or `fallback` when RAM is unknown."""
    if mem_total_mb is None:
        mem_total_mb = host.memory_mb("MemTotal")
    usable = (not isinstance(mem_total_mb, bool)
              and isinstance(mem_total_mb, (int, float))
              and math.isfinite(mem_total_mb)
              and mem_total_mb > 0)
    default = mem_total_mb * 0.20 if usable else fallback
    return _resource_setting("min_free_mb", "AK_MIN_FREE_MB", default, cfg)


def max_load(cpus=None):
    """Maximum one-minute load, defaulting to the host's processor count."""
    cpus = host.cpu_count() if cpus is None else cpus
    default = max(1, cpus or 1)
    return _resource_setting("max_load", "AK_MAX_LOAD", default)


def max_load_is_set():
    """True when the owner pinned the host load gate, in the config or the environment.

    Pinned, the old load check still decides admission, with its old meaning;
    unset, the default above goes unread. A corrupt config answers False here and raises where the
    gate itself reads it, as before.
    """
    if os.environ.get("AK_MAX_LOAD") is not None:
        return True
    try:
        return "max_load" in (_read_toml(HOME / CONFIG_NAME) or {})
    except Error:
        return False


def run_memory_max_mb():
    """The per-run memory cap in MiB, or None when the config leaves it unset.

    Unset is not zero.  The caller then takes 40% of the slice ceiling, or
    4 GB where there is no ceiling to read.  A present value is that cap,
    whatever the ceiling is:
    one leaking run has to be stoppable without waiting to see how large the
    host is.  A bool would pass an ``int`` check, so the type has to be ``int``
    exactly.
    """
    path = HOME / CONFIG_NAME
    data = _read_toml(path) or {}
    if "run_memory_max_mb" not in data:
        return None
    value = data["run_memory_max_mb"]
    if type(value) is not int or value <= 0:
        raise Error(f"{path}: run_memory_max_mb must be a positive integer")
    return value


def json_pages(text):
    """Decode gh api --paginate's consecutive JSON documents, without newer gh flags."""
    decoder, pages = json.JSONDecoder(), []
    rest = text.lstrip()
    while rest:
        page, end = decoder.raw_decode(rest)
        pages.append(page)
        rest = rest[end:].lstrip()
    if not pages:
        raise ValueError("gh printed no JSON pages")
    return pages


def child_env_from(env):
    dropped = {RUN_DIR_ENV, "AK_RUN_SCOPE", ACCOUNT_ENV, *seat_env_names()}
    return {k: v for k, v in env.items() if k not in dropped}


def child_env():
    """The environment for anything a run spawns.

    AGENTKIT_RUN_DIR marks the `ak run --bg` child.  Left in place it reaches every model
    call and done-when command, where a nested `ak run` adopts this run's directory,
    worktree and task file instead of making its own.  A harness's own seat variables and
    AK_RUN_SCOPE go the same way and for the same reason: they are the launch's, not its
    children's -- see `seat_env_names`.  So does AGENTKIT_ACCOUNT: it names the login one
    adapter call is for, and a turn on one account starts nothing that should run on it unasked.
    """
    return child_env_from(os.environ)


def owner_env():
    """`child_env` without the seat's name, for a stop the person at the menu's keys asks for --
    the seat a menu was started in would make every other seat's
    stop a seat's, refused (`check_stop_owner`, the guard for what a seat's own model types) --
    and for a project's features command (`menu.features_run`)."""
    env = child_env()
    env.pop(SESSION_ENV, None)
    return env


def harness_binary(name):
    """The binary the way its adapter finds it: PATH first, its own bin dir as fallback.

    ~/.opencode/bin and ~/.grok/bin are on no fresh shell's PATH, so a lookup by PATH
    alone misses a working install -- the adapter would reinstall over it, and `ak
    update` would call it missing.  The fallback answers only where PATH has none: an
    explicit placement first on PATH -- a test fake, a version manager, /usr/local --
    keeps its precedence and is never shadowed by the installer's own dir.  Every
    adapter does the same check in shell; this is the same answer in Python.  An
    absolute path answers itself when it is executable, and anything unanswered is "",
    the way shutil.which says it with None.
    """
    def runnable(path):
        try:
            return path.is_file() and os.access(path, os.X_OK)
        except OSError:     # past a directory this user may not search: nothing it can run
            return False

    if "/" in name:
        return name if runnable(Path(name)) else ""
    found = shutil.which(name)
    if found:
        return found
    home = Path.home()
    grok_bin = Path(os.environ.get("GROK_BIN_DIR") or home / ".grok/bin")
    for directory in (home / ".opencode/bin", grok_bin,
                      home / ".local/bin", home / ".npm-global/bin"):
        candidate = directory / name
        if runnable(candidate):
            return str(candidate)
    return ""


def harness_present(harness, code=None):
    """Whether that harness is present to run a turn: its adapter in `code` (this checkout unless
    given) and its program found, the one its `[update] version` runs, else the adapter's own
    name, as `orch.agent_programs` reads them.  The one answer for a pick, a seat's move, the
    config screen and `ak models`."""
    try:
        adapter(harness, code)
    except Error:
        return False
    return bool(harness_binary(harness_program(harness, code)))


def harness_program(harness, code=None):
    """The program of that harness `harness_present` finds."""
    block = manifest(harness, code).get("update")
    version = block.get("version") if isinstance(block, dict) else None
    named = isinstance(version, list) and version and isinstance(version[0], str) and version[0]
    return version[0] if named else harness


def seatless_env():
    """child_env() without the seat's name: nothing below the loop speaks for a seat.

    The loop process keeps $AGENTKIT_SESSION, because that is where a run's `launched_session`
    comes from at launch.  A model call and a done-when command below it do not: an `ak run` or
    a smoke suite they start would otherwise count as launched from the seat that launched the
    loop -- reported to it, typed into it, and counted in its row.

    $AGENTKIT_UNATTENDED says what the missing name cannot.  A run launched by hand has no seat
    either, but it has the terminal it was started from, and the menu still offers it; a run
    started below another run has neither, so it is machinery and belongs on no menu at all.
    """
    return {**{k: v for k, v in child_env().items() if k != SESSION_ENV}, UNATTENDED_ENV: "1"}


def unattended():
    """Whether this process was started below a run loop rather than by a person."""
    return bool(os.environ.get(UNATTENDED_ENV))


def repo_env(repo):
    """The KEY=value pairs of ~/.agentkit/env/<repo-basename>.env, or {} if there is none.

    A repo's test secrets live on the machine, never in the repo.  A line the file gets wrong
    ends the run: a typo that silently dropped one variable would surface as a test failure the
    executor cannot fix, so it is reported here, by line number and without its value.
    """
    path = _self.ENV / f"{Path(repo).name}.env"
    try:
        text = path.read_text()
    except FileNotFoundError as exc:
        try:
            if _self.ENV.is_symlink():
                _self.ENV.stat()
        except OSError:
            raise Error(f"cannot read {path}: {exc}") from exc
        try:
            path.lstat()
        except FileNotFoundError:
            return {}
        except OSError:
            pass
        raise Error(f"cannot read {path}: {exc}") from exc
    except OSError as exc:
        raise Error(f"cannot read {path}: {exc}") from exc
    env = {}
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not KEY.match(key):
            raise Error(f"{path}:{n}: not a KEY=value line")
        # a --bg launch has drawn its pick before a run's loop reads this file: set here, the
        # seam would give that run a second draw (`usage.pick_order`)
        if key == "AK_PICK_DRAW":
            raise Error(f"{path}:{n}: AK_PICK_DRAW is ak's tests' own, no repository's")
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        env[key] = value
    return env


class ExactFloat(float):
    """A float carrying the exact TOML literal string it was read from, so range checks, cent
    rounding and config saves never suffer binary float conversion."""
    __slots__ = ("raw",)

    def __new__(cls, raw):
        obj = super().__new__(cls, float(raw))
        obj.raw = raw
        return obj

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


def parse_decimal(value):
    """Exact `(sign, coeff, ndigits, exp10)` for a finite int, float or ExactFloat representing
    `sign * coeff * 10**exp10` with canonical `coeff` (no trailing zeros, `sign = 1` when 0), or
    None when not a finite number."""
    if type(value) is int:
        if value == 0:
            return 1, 0, 1, 0
        sign = -1 if value < 0 else 1
        magnitude = -value if value < 0 else value
        if magnitude >= 10 ** 4000:
            return sign, magnitude, 4001, 0
        digits = str(magnitude)
        trimmed = digits.rstrip("0")
        return sign, int(trimmed), len(trimmed), len(digits) - len(trimmed)
    if isinstance(value, ExactFloat):
        raw = value.raw
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None
        raw = str(value)
    else:
        return None
    text = raw.lower().replace("_", "")
    if "nan" in text or "inf" in text:
        return None
    sign = -1 if text.startswith("-") else 1
    if text[0] in "+-":
        text = text[1:]
    mantissa, _, exponent = text.partition("e")
    whole, _, frac = mantissa.partition(".")
    digits = (whole + frac).lstrip("0")
    if not digits:
        return 1, 0, 1, 0
    trimmed = digits.rstrip("0")
    trailing = len(digits) - len(trimmed)
    coeff = read_whole(trimmed)
    if exponent:
        exp_sign = -1 if exponent.startswith("-") else 1
        exp_digits = exponent[1:] if exponent[0] in "+-" else exponent
        exp_val = exp_sign * read_whole(exp_digits)
    else:
        exp_val = 0
    return sign, coeff, len(trimmed), exp_val - len(frac) + trailing


def in_power10(value, power):
    """Whether `value` is a finite non-boolean number from 0 to `10**power`, judged on its exact
    decimal literal when `ExactFloat`."""
    if type(value) is int:
        return 0 <= value <= 10 ** power
    parsed = parse_decimal(value)
    if parsed is None:
        return False
    sign, coeff, ndigits, exp10 = parsed
    if sign < 0:
        return False
    if coeff == 0:
        return True
    mag = ndigits - 1 + exp10
    return mag < power or (mag == power and coeff == 1)


# Each [money] currency and its table of monthly list prices in a harness manifest.
PLAN_TABLES = {"USD": "plans", "EUR": "plans_eur", "GBP": "plans_gbp"}


def _read_toml(path, read=None):
    """Parse one TOML file, or None when there is no such file."""
    try:
        raw = (read(path) if read else path.read_bytes()).decode("utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Error(f"cannot read {path}: {exc}")
    except UnicodeDecodeError as exc:
        raise Error(f"{path}: {exc}")
    try:
        data = tomllib.loads(raw)
    except (ValueError, RecursionError) as exc:   # bad TOML, or past Python's digit or depth limit
        raise Error(f"{path}: {exc}")
    # Keep `[money] vat`, `[money.paid.<currency>.<provider>]` prices and manifest plan list
    # prices as ExactFloat so binary float conversion never rounds a written rate or price
    # across 0, 100 or a half-cent boundary, or alters it on save.
    money = data.get("money")
    has_vat = isinstance(money, dict) and isinstance(money.get("vat"), float)
    paid = money.get("paid") if isinstance(money, dict) and isinstance(money.get("paid"), dict) else None
    paid_tables = [(code, provider, plans)
                   for code, providers in (paid.items() if paid else ())
                   if isinstance(providers, dict)
                   for provider, plans in providers.items()
                   if isinstance(plans, dict)
                   and any(isinstance(value, float) for value in plans.values())]
    plan_tables = [name for name in PLAN_TABLES.values()
                   if isinstance(data.get(name), dict)
                   and any(isinstance(value, float) for value in data[name].values())]
    if has_vat or paid_tables or plan_tables:
        exact = tomllib.loads(raw, parse_float=ExactFloat)
        if has_vat:
            money["vat"] = exact["money"]["vat"]
        for code, provider, plans in paid_tables:
            for key, value in exact["money"]["paid"][code][provider].items():
                if isinstance(value, ExactFloat):
                    plans[key] = value
        for name in plan_tables:
            for key, value in exact[name].items():
                if isinstance(value, ExactFloat):
                    data[name][key] = value
    return data


def host_policy(table=None, keys=POLICY):
    """The POLICY numbers in force on this host: config.toml's own, or `table`'s as it would
    be saved, else ak's defaults.  Only `keys` are read off it, ak's defaults the rest: a
    number nobody asks for never refuses one that is asked."""
    path = HOME / CONFIG_NAME
    data = (_read_toml(path) or {}) if table is None else table
    return _policy_in(path, {key: value for key, value in data.items()
                             if key in keys or key in POLICY_RENAMES})


def rename_policy(data):
    """Keep old host settings and saved run policies under their current names."""
    for old, new in POLICY_RENAMES.items():
        if old in data:
            data.setdefault(new, data.pop(old))
    return data


_locking = threading.local()      # whether this thread holds the config lock (_config_lock)


@contextmanager
def _config_lock():
    """One writer at a time of the config file, held by each (save) and around a read the write
    follows.  It locks the directory, which survives replacing the file and which no collector
    removes, as it would a lock file of its own.  Its holder takes it again for nothing, as save
    under add_model: a second lock of the directory would wait on the first."""
    if getattr(_locking, "held", False):
        yield
        return
    directory = os.open(HOME, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        _locking.held = True
        yield
    finally:
        _locking.held = False
        os.close(directory)


def migrate_policy():
    """The first command replaces old keys in ak's own file; project files stay theirs."""
    path = HOME / CONFIG_NAME
    try:
        data = _read_toml(path)
    except Error:
        return      # commands reading the config report it; help still opens
    if not data or not POLICY_RENAMES.keys() & data.keys():
        return
    # read again under the lock: another first command may already have migrated it
    with _config_lock():
        data = _read_toml(path) or {}
        if not POLICY_RENAMES.keys() & data.keys():
            return
        chunks, statement, in_table = [], "", False
        # File iteration splits TOML newlines; Unicode separators inside comments stay text.
        with path.open(encoding="utf-8") as source:
            for line in source:
                statement += line
                try:
                    declared = tomllib.loads(statement) if not in_table else {}
                except tomllib.TOMLDecodeError:
                    continue    # a multiline value; only the parser decides where it ends
                in_table = in_table or statement.lstrip().startswith("[")
                for old, new in POLICY_RENAMES.items() if not in_table else ():
                    if old in declared:
                        # Replace the first key component, including quoted or dotted keys.
                        statement = (re.sub(r'''^(\s*)(?:[\w-]+|'[^']*'|"(?:\\.|[^"\\])*")''',
                                            lambda m: m[1] + new, statement, count=1)
                                     if new not in data else "")
                chunks.append(statement)
                statement = ""
        tmp = path.with_suffix(".tmp")
        tmp.write_text("".join(chunks) + statement, encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)


def policy(checkout=None):
    """The POLICY numbers in force for a project: the front matter of AGENTS.md on the default
    branch of its local checkout, else the host's.  A checkout that is None, or whose git does
    not answer at launch, gives the host's numbers, and preflight reports the repository as it
    does today: nothing is cloned or resolved to read a number, so a clone with no origin/HEAD
    yet gives the host's too, never what the branch it stands on says."""
    if checkout is None:
        return host_policy()
    from . import gitcall     # here, not at the top: gitcall imports this module
    try:
        # Ignore an inherited GIT_DIR while keeping the caller's safe.directory settings.
        env = {key: None for key in gitcall.LOCAL_ENV if not key.startswith("GIT_CONFIG")}
        # one read for every number: each prompt of every seat asks (`orch.rulebook_due`), and
        # no fetch can land between reads to mix two commits' numbers
        text = gitcall.git(checkout, "show", f"{RULES_REF}:AGENTS.md", check=False, env=env)
    except Exception:
        text = ""
    return declared_policy(checkout, text)


def declared_policy(checkout, text):
    """The POLICY numbers the front matter of `text`, `checkout`'s AGENTS.md, declares, the
    host's for the rest."""
    from . import gitcall     # here, not at the top: gitcall imports this module
    declared = {key: gitcall.front_value(text, key) for key in (*POLICY, *POLICY_RENAMES)}
    return _policy_in(Path(checkout) / "AGENTS.md", {
        **host_policy(), **{key: int(value) if re.fullmatch("[0-9]+", value) else value
                            for key, value in declared.items() if value is not None}})


def _policy_in(path, data):
    """The POLICY numbers `data` holds, ak's default for one it does not, refused naming `path`,
    the floor and the meaning."""
    for old, new in POLICY_RENAMES.items():
        if old in data:
            raise Error(f"{path}: use {new} instead of {old}")
    numbers = {}
    for key, (default, floor, meaning) in POLICY.items():
        value = numbers[key] = data.get(key, default)
        unlimited = ' or "no limit"' if key.endswith("_lines") and isinstance(value, str) else ""
        if unlimited and value == "no limit":
            continue
        if type(value) is not int or value < floor:
            raise Error(f"{path}: {key} must be a whole number of at least {floor}{unlimited}, {meaning} "
                        f"(got {value!r})")
    if numbers["executor_lines"] == numbers["orchestrator_lines"] == 0:
        raise Error(f"{path}: executor_lines and orchestrator_lines cannot both be 0: nobody could build a change")
    return numbers


def said_policy(table=None):
    """host_policy(table) for words that only say the numbers, ak's defaults where the table is
    one the commands acting on it refuse."""
    try:
        return host_policy(table)
    except Error:
        return host_policy({})


def in_force(text, table=None):
    """ak's own text with POLICY numbers. `$Review_rounds` starts a budget line, replaced
    whole when review is off. Owner and project text stays theirs, dollars included."""
    from . import task
    numbers = said_policy(table)
    rounds = numbers["review_rounds"]
    opening = ROUNDS_SAID.get(rounds, rounds)
    executor, orchestrator = numbers["executor_lines"], numbers["orchestrator_lines"]
    executor_size = ("no limit on added lines, tests included" if executor == "no limit" else
                     f"at most {executor} added lines with its tests; ak refuses more with `split it`")
    orchestrator_size = ("you build with no line limit" if orchestrator == "no limit" else
                         f"you build at most {orchestrator} added lines; anything bigger you write "
                         "as a task and an executor builds it while you write the next. "
                         f"ak refuses your own PR above {orchestrator} lines")
    if executor == 0:
        text = re.sub(r"(?m)^([ \t]*(?:- )?)[^\n]*\$executor_size[^\n]*",
                      lambda line: line[1] + EXECUTORS_OFF, text)
        if orchestrator != "no limit":
            orchestrator_size = f"you build at most {orchestrator} added lines per PR; split larger changes"
    no_review = "No review: a change lands on its checks; no reviewer."
    if rounds == 0:
        text = re.sub(r"(?m)^([ \t]*(?:- )?)\$Review_rounds[^\n]*",
                      lambda line: line[1] + no_review, text)
    run_budget = (no_review if rounds == 0 else
                  f"--rounds sets the round limit, at most {rounds} (default: task rounds or {rounds}).")
    refusal = ("Review is off for this host or project." if rounds == 0 else
               f"a task over {rounds} round{'' if rounds == 1 else 's'} is refused regardless.")
    resume_budget = (no_review if rounds == 0 else
                     f"--rounds raises the round limit, at most {rounds}.")
    return Template(text).safe_substitute(numbers, Review_rounds=opening, max_checks=task.MAX_CHECKS,
                                          executor_size=executor_size, orchestrator_size=orchestrator_size,
                                          run_budget=run_budget, rounds_refusal=refusal, resume_budget=resume_budget,
                                          resume_example="" if rounds == 0 else f" --rounds {rounds}",
                                          pr_delivery=("--review-pr sends a GitHub PR to the landing line on its checks; no reviewer."
                                                       if rounds == 0 else
                                                       "--review-pr reviews a GitHub PR, without an executor: the seat's own merges on\n"
                                                       "PASS with green checks, anyone else's asks the inbox."),
                                          s="" if rounds == 1 else "s")


def _with_models(home, read=None):
    """The path and tables supplying the models, before validation."""
    if home and any(table in home for table in ("defaults", "tiers", "models", "providers")):
        return HOME / CONFIG_NAME, home
    path = REPO / DEFAULT_CONFIG_NAME
    cfg = _read_toml(path, read)
    if cfg is None:
        raise Error(f"missing {path}")
    cfg.update(home or {})
    return path, cfg


def load():
    """The config: ~/.agentkit/config.toml, else the default shipped in the checkout.

    install.sh copies that default to the home file once and never again, so a config the
    owner has edited survives every later install, and a checkout nobody has installed from
    still reads -- silently, because there is nothing to fix.

    An install from before the models moved into it left only host settings there.  A file
    that configures no models at all is not a broken config: what it holds stays the host's,
    and the shipped default answers for the rest.

    Every model is offered as orchestrator and as worker; `[defaults]` names the orchestrator
    and the workers a new seat starts with, the last created seat's (remember_defaults): a
    model removed since is passed over here, and in the file once saved.  A file from before it said
    that with two tier lists, and reads as what they meant outside a session: the first of A
    orchestrating for B without it.  Nothing writes it back until the config is next saved,
    which then writes `[defaults]` and the top-level `pace_margin` in their place.
    """
    return _load()


def _stored_defaults(source, fallback=None):
    """`source`'s [defaults] as written, else its legacy tiers as seats take them: the first of
    A orchestrating for B without it, kept to the models `source` itself offers (_effective).
    Those names are the ones a save writes, so a model reinstalled later does not return.  Each
    role is resolved alone: one _effective refuses stays as written, for load and save to refuse
    until an edit replaces it, and never holds back the other's."""
    if "defaults" not in source and isinstance(tiers := source.get("tiers"), dict):
        first, rest = tiers.get("A"), tiers.get("B")
        if isinstance(first, list) and first and isinstance(rest, list):
            defaults = {"orchestrator": first[0],
                        "workers": [name for name in rest if name != first[0]]}
            if isinstance(source.get("models"), dict) and isinstance(source.get("providers"), dict):
                for key in defaults:
                    with suppress(Error):
                        defaults[key] = _effective({key: defaults[key]}, offered(source),
                                                   "[defaults]")[key]
            return defaults
    return source.get("defaults", fallback)


def _load(check_defaults=True):
    path = HOME / CONFIG_NAME
    home = _read_toml(path)
    _policy_in(path, home or {})    # the home file's, whichever file answers for the models
    path, cfg = _with_models(home)
    _work_in(cfg)
    for key in ("models", "providers"):
        if not isinstance(cfg.get(key), dict):
            raise Error(f"{path}: missing [{key}] table")
    for name, entry in cfg["providers"].items():
        if isinstance(entry, dict) and "price" in entry:
            sep = "·"
            try:
                sep.encode(getattr(sys.stderr, "encoding", None) or "utf-8")
            except UnicodeEncodeError:
                sep = ">"
            raise Error(f"{path}: remove price from [providers.{_toml_key(name)}]. "
                        f"A price is kept per plan on config {sep} subscriptions.")
    drop_bare_free(cfg)     # one an older removal of its last model left behind
    # each table of [models], offered or not, as adding its provider's table offers one that was
    # not; the name's repr, as a quoted key may hold a line break
    for name in model_entries(cfg):
        # turns.py reads a turn's folder (`executor-<model>`) as one path component: a '/' puts
        # it inside another model's, and no path holds a NUL
        if "/" in name or "\0" in name:
            raise Error(f"{path}: [models.{name!r}] needs another name: a name may not hold "
                        "'/' or a NUL")
        if RETRY_OR_ATTEMPT.search(name):
            raise Error(f"{path}: [models.{name!r}] needs another name: a name may not start "
                        "with 'retry' or hold '-retry', nor be 'attempt<n>' or end in "
                        "'-attempt<n>'")
    names = offered(cfg)
    if not names:
        raise Error(f"{path}: no [models.*] entry names a provider with a [providers.*] table")
    defaults = cfg["defaults"] = _stored_defaults(cfg, {})
    tiers = cfg.pop("tiers", None)
    if isinstance(tiers, dict):
        if "pace_margin" in tiers:
            cfg.setdefault("pace_margin", tiers["pace_margin"])
    if not isinstance(defaults, dict):
        raise Error(f"{path}: [defaults] must be a table")

    def held(key):      # a top-level setting's error sends the owner to the file that holds it
        return HOME / CONFIG_NAME if key in (home or ()) else path
    # 9 Dec 2026: [models.*] (via `c`) is the single model switch; leftover companies/models_off keys are ignored.
    # checked here rather than importing money, which usage probes do not carry; no error here
    # prints the value, since a newline would span lines and a huge int has no repr
    if not isinstance(cfg.get("money", {}), dict):
        raise Error(f"{held('money')}: [money] must be a table")
    if cfg.get("money", {}).get("currency", "USD") not in tuple(PLAN_TABLES):
        raise Error(f'{held("money")}: [money] currency must be "USD", "EUR" or "GBP"')
    if "vat" in cfg.get("money", {}) and not in_power10(cfg["money"]["vat"], 2):
        raise Error(f"{held('money')}: [money] vat must be a number from 0 to 100")
    # [defaults] may name a model removed since by hand: passed over here, as a default nobody
    # named is, and the first model takes a place it empties, so a seat can still start with
    # Enter.
    if check_defaults:      # else as stored, for a save to mend
        cfg["defaults"] = _as_loaded(defaults, names, f"{path}: [defaults]")
    hosts = provider_hosts()
    for name, entry in cfg["providers"].items():
        if name in hosts and isinstance(entry, dict):
            # the harness's own provider (listed_providers), whatever an older `+ add` named
            # it: `OpenCode Console` reads `OpenCode`, and the next save writes it so
            entry["name"] = hosts[name]
        listed = entry.get("accounts", []) if isinstance(entry, dict) else []
        # each name is a path component: the adapters keep that account's login under it
        if (not isinstance(listed, list)
                or not all(isinstance(one, str) and HARNESS.fullmatch(one) for one in listed)
                or len(set(listed)) != len(listed)):
            raise Error(f"{path}: [providers.{name}].accounts must list distinct names of "
                        f"letters, digits, '.', '_' and '-' (got {listed!r})")
    return cfg


def _work_in(cfg):
    """Refuse work marks no machine knows, even on a table not used for placement."""
    named = cfg.get("machines")
    tables = named.items() if isinstance(named, dict) else ()
    for where, table in [("", cfg), *((f"[machines.{name}].", table)
                                      for name, table in tables if isinstance(table, dict))]:
        if "work" in table:
            value = table["work"]
            if not isinstance(value, list) or any(word not in ("turns", "tests") for word in value):
                raise Error(f"{HOME / CONFIG_NAME}: {where}work must list only turns and tests")
    if "machine_names" in cfg:
        from . import machines
        machines.validate_names(cfg)


def model_entries(cfg):
    """Every `[models.*]` table in `cfg`, in file order -- skipping non-table keys under
    `[models]`."""
    return {name: entry for name, entry in cfg["models"].items() if isinstance(entry, dict)}


def offered(cfg):
    """Every model the config offers, each under its harness: each one can orchestrate, and
    each can work.

    A `[models.*]` entry is offered once it names a harness and its provider has a
    `[providers.*]` table; any other stays in the file and out of every choice.  Every list of models reads
    this order -- a harness where its first model is in the file, its models in file order
    under it -- so a model added last still sits with its harness's others on every screen.
    """
    names = [name for name, entry in model_entries(cfg).items()
             if isinstance(entry.get("harness"), str)
             and isinstance(entry.get("provider"), str)
             and isinstance(cfg["providers"].get(entry["provider"]), dict)]
    harnesses = dict.fromkeys(cfg["models"][name]["harness"] for name in names)
    return [name for harness in harnesses for name in names
            if cfg["models"][name]["harness"] == harness]


def marked_models(cfg, *, continued=True):
    """Names marked for a role in defaults or a seat, including fallback marks when requested."""
    marked = set()
    available = (set(offered(cfg))
                 if isinstance(cfg.get("models"), dict) and isinstance(cfg.get("providers"), dict)
                 else None)
    for record in (cfg.get("defaults") or {}, *session_records().values()):
        if not isinstance(record, dict):
            continue
        names = role_choices.names(record, "orchestrator", available)
        groups = [record.get("workers"), record.get("reviewers")]
        if continued:
            names.extend((record.get("orchestrator"), record.get("back_to")))
            later = record.get("continue_with")
            if isinstance(later, dict):
                groups.extend(later.get(role) for role in _DEFAULTS_ORDER)
        for group in groups:
            if isinstance(group, list):
                names.extend(group)
        marked.update(name for name in names if isinstance(name, str))
    return marked


def _check_removal(cfg, going, last):
    """A provider or one line of a harness's list can take several marks with it at once."""
    available = offered(cfg)
    if going.issuperset(available):
        raise Error(f"{last}; add another before removing it")
    defaults = _effective(dict(_stored_defaults(cfg, {})), available, "[defaults]")
    for role, marks in (("orchestrator", role_choices.names(defaults, "orchestrator", available)),
                        ("builder", defaults["workers"]),
                        ("reviewer", role_choices.reviewers(defaults))):
        if marks and going.issuperset(marks):
            raise Error(f"{model_name(cfg, marks[0])} is the only {role} marked for new sessions: "
                        "mark another first")


def remove_provider(cfg, name):
    """Take one provider out of `cfg`: its table and its models.

    [defaults] passes over its models (passed_over), in the file too once saved.  The last
    provider cannot go, since a config with no model has nothing to start a seat on.  Its usage
    row goes with its table: the menu and `ak usage` list, and probe, only the providers the
    config has.  The caller saves.
    """
    if name not in cfg["providers"]:
        raise Error(f"no provider {name!r}; the config has {', '.join(cfg['providers'])}")
    going = {model for model, entry in model_entries(cfg).items() if entry.get("provider") == name}
    _check_removal(cfg, going, f"{name} is the last provider with a model")
    del cfg["providers"][name]
    for model in going:
        del cfg["models"][model]
    if "defaults" in cfg:
        cfg["defaults"] = passed_over(cfg["defaults"], cfg)
    return cfg


def remove_model(cfg, name, *others):
    """Take a model and any others on its row out of `cfg`: [defaults]
    passes over it (passed_over), and the last model cannot go.  Its provider stays, settings
    and all, so another of its models can be added, but a free one, which goes with its last
    (drop_bare_free); a `usage_model` naming it goes, and that usage call falls to the
    provider's first model.  The caller saves.
    """
    going = {name, *others}
    _check_removal(cfg, going, f"{name} is the last model")
    for model in going:
        provider = cfg["providers"][cfg["models"].pop(model)["provider"]]
        if provider.get("usage_model") == model:
            del provider["usage_model"]
    drop_bare_free(cfg)
    if "defaults" in cfg:
        cfg["defaults"] = passed_over(cfg["defaults"], cfg)
    return cfg


REMOVED_MODELS = "removed_models"


def _valid_model_name(name):
    return (isinstance(name, str) and "/" not in name and "\0" not in name
            and not RETRY_OR_ATTEMPT.search(name))


def model_identity(entry):
    """[login, harness, id] for a [models.*] entry, or None where it names none."""
    if (isinstance(entry, dict) and isinstance(entry.get("provider"), str)
            and isinstance(entry.get("harness"), str) and isinstance(entry.get("model"), str)):
        return [entry["provider"], entry["harness"], model_id(entry) or ""]
    return None


def _removed_models(cfg):
    """Remembered {name: [login, harness, id]} from `cfg`, seeded by legacy [defaults.removed_choices]."""
    if not isinstance(cfg, dict):
        return {}
    defaults = cfg.get("defaults")
    legacy = defaults.get("removed_choices") if isinstance(defaults, dict) else None
    held = cfg.get(REMOVED_MODELS)
    return {**(legacy if isinstance(legacy, dict) else {}),
            **(held if isinstance(held, dict) else {})}


def removed_harness(cfg, name):
    """The harness a model taken off the list ran on, as `cfg` remembers it, else None."""
    was = _removed_models(cfg).get(name) if isinstance(name, str) else None
    return was[1] if isinstance(was, list) and len(was) == 3 else None


def remembered_providers(cfg, harness, model):
    """Configured logins that ran `(harness, model)` before it was removed, in order."""
    wanted = [harness, model_id({"model": model}) or ""]
    providers = cfg.get("providers") if isinstance(cfg, dict) else None
    if not isinstance(providers, dict):
        return []
    return list(dict.fromkeys(
        was[0] for was in _removed_models(cfg).values()
        if isinstance(was, list) and len(was) == 3 and was[1:] == wanted
        and isinstance(was[0], str) and isinstance(providers.get(was[0]), dict)))


def short_name(cfg, label, entry=None):
    """`sol` for `6.1 Sol`, `grok-fast` for `Grok 4.7 Fast`: a label's words without their
    versions and those no name may hold (RETRY_OR_ATTEMPT), then `-2`, `-3` and on until it
    names no model the config has or remembers for another model.  A remembered name stays its
    own model's (`entry`) and returns to it."""
    removed = _removed_models(cfg)
    identity = model_identity(entry)
    if identity is not None:
        for name, was in removed.items():
            if was == identity and name not in cfg["models"] and _valid_model_name(name):
                return name
    words = [word for word in re.findall(r"[a-z0-9]+", label.lower().replace("'", ""))
             if not any(char.isdigit() for char in word) and not RETRY_OR_ATTEMPT.search(word)]
    base = "-".join(dict.fromkeys(words)) or "model"
    name, number = base, 1
    while name in cfg["models"] or name in removed:
        number += 1
        name = f"{base}-{number}"
    return name


def running(cfg, harness, model_id):
    """The names `cfg` runs that harness's `model_id` under: each entry it offers that can run
    (model)."""
    def runs(name):
        try:
            entry = model(cfg, name)
        except Error:
            return False
        return (entry["harness"], entry["model"]) == (harness, model_id)
    return [name for name in offered(cfg) if runs(name)]


def take_in(cfg, entry, row):
    """`entry`'s provider, the one a harness lists as `row` (id, name, mode), in `cfg` as `+ add
    a subscription` takes it in: its table where the config has none, the shipped one where the
    shipped default has it, else that mode under that name; and that mode on `entry` where the
    table says another."""
    if row[0] not in cfg["providers"]:
        tables = shipped().get("providers") or {}
        cfg["providers"][row[0]] = (copy.deepcopy(tables[row[0]]) if row[0] in tables
                                    else {"mode": row[2], "name": row[1]})
    # a table that came with another harness's login: Codex's plan pays for no
    # call OpenCode makes on an OpenAI key
    if row[2] != cfg["providers"][row[0]].get("mode", "subscription"):
        entry["mode"] = row[2]


def add_model(cfg, entry, label, row=None):
    """`entry` in the config file as it is now, named from its model's `label` (short_name),
    its provider taken in as its harness lists it in `row` where given (take_in), and in `cfg`,
    its provider's table with it, for its holder to go on with: read, added and saved under one
    lock, so two added at once are both kept.  Where the file runs that model on that harness
    by then (running), that entry, nothing added.  Its name; Error or OSError where the file
    will not read or save, or could not run it (model), its provider gone from it since `cfg`
    was read."""
    with _config_lock():
        now = load()
        name = next(iter(running(now, entry["harness"], entry["model"])), None)
        if name is None:
            name = short_name(now, label, entry)
            bring_in(now, {name: entry})
            if row:
                take_in(now, entry, row)
            model(now, name)
            save(now)
    cfg["models"][name] = now["models"][name]
    provider = cfg["models"][name]["provider"]
    cfg["providers"].setdefault(provider, now["providers"][provider])
    return name


def passed_over(defaults, cfg):
    """`defaults` as load() reads them over `cfg`'s models, the first model left taking a place
    one gone empties; as given while every model they name is there.  save writes them so: a
    removed model's place moves on every screen and in the file alike.  Its ticks among several
    orchestrators are the mark itself and go too, or the model added again would be drawn
    unticked; a builder's or reviewer's are its efforts alone, kept for when it is marked again."""
    left = offered(cfg)
    pool = role_choices.ticks(defaults, "orchestrator")
    named = [defaults.get("orchestrator"), *pool, *(defaults.get("workers") or []),
             *(defaults.get("reviewers") or [])]
    if not left or all(name in left for name in named):
        return defaults
    defaults = dict(defaults)     # _fall_back puts new lists in, never changing one given
    _fall_back(defaults, left, "workers" in defaults)
    if any(name not in left for name in pool):
        table = defaults[role_choices.FIELD]
        kept = {name: levels for name, levels in table["orchestrator"].items() if name in left}
        defaults = role_choices.checked(
            {**defaults, role_choices.FIELD: {**table, "orchestrator": kept}}, "[defaults]")
    return defaults


def drop_bare_free(cfg):
    """`cfg` without each `mode = "free"` provider no model names: a free provider is nothing
    but its models -- no meter, login or price -- so with none it would be a table no screen
    shows or removes."""
    named = {cfg["models"][name]["provider"] for name in offered(cfg)}
    for name in [name for name, entry in cfg["providers"].items()
                 if isinstance(entry, dict) and entry.get("mode") == "free" and name not in named]:
        del cfg["providers"][name]
    return cfg


def provider_harnesses(cfg, provider):
    """The harnesses `provider` runs on, for the `c` screen's harness names: the ones its
    models in `cfg` run on, then the ones the shipped default runs it on, each once.  A
    provider neither names a harness for is offered none, never a guess."""
    return list(dict.fromkeys(harness for named, harness in _runs_on(cfg) if named == provider))


def _runs_on(cfg):
    """(provider, harness) of each model in `cfg`, then of each the shipped default has."""
    models = shipped().get("models")
    entries = [*cfg["models"].values(), *(models.values() if isinstance(models, dict) else ())]
    return [(entry.get("provider"), entry["harness"]) for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("harness"), str)]


def model_harnesses(cfg, stood=()):
    """{harness: the login a model runs on there while none of its is kept} of each harness that
    stands on `c`: each a login of the config's runs, by its own models, the shipped default's or
    one taken out (removed_models), and one that lists providers whose own login, a free one,
    went with its last model (drop_bare_free).  In `offered`'s order, one with no model behind
    those it stood behind in `stood`, the page's last draw, else in the shipped default."""
    runs, ran = {}, [was[:2] for was in _removed_models(cfg).values() if isinstance(was, list)
                     and len(was) == 3 and all(isinstance(part, str) for part in was)]
    for login, harness in [*_runs_on(cfg), *ran]:
        if isinstance(login, str) and (login in cfg["providers"] or (
                login == harness and harness in provider_hosts())):
            runs.setdefault(harness, login)
    order = list(dict.fromkeys(cfg["models"][name]["harness"] for name in offered(cfg)))
    stood = [*stood, *(harness for _, harness in _runs_on({"models": {}})), *runs]
    for at, harness in enumerate(stood):
        if harness in runs and harness not in order:
            order.insert(max((order.index(name) + 1 for name in stood[:at] if name in order),
                             default=0), harness)
    return {harness: runs[harness] for harness in order}


def bring_in(cfg, entries, stood=()):
    """`entries`, {name: entry} of one harness, in `cfg` after its harness's others, or with none
    where its name stands in `stood`, else as model_harnesses has it, so no name changes places."""
    stood = [*(stood or model_harnesses(cfg))]
    harness, here = next(iter(entries.values()))["harness"], offered(cfg)
    behind = stood[stood.index(harness) + 1:] if harness in stood else ()
    held = [*cfg["models"].items()]      # one whose login is gone holds no place
    runs = [entry["harness"] if name in here else None for name, entry in held]
    at = (len(runs) - runs[::-1].index(harness) if harness in runs else
          next((at for at, on in enumerate(runs) if on in behind), len(runs)))
    cfg["models"] = dict([*held[:at], *entries.items(), *held[at:]])


def provider_hosts():
    """{harness: its name} for each harness that runs any provider it can log in to, as its
    manifest's `[providers] label` says: `+ add a subscription` lists under that name, once open,
    each provider its adapter lists (listed_providers)."""
    hosts = {}
    for harness, found in manifests():
        block = found.get("providers")
        if isinstance(block, dict) and isinstance(block.get("label"), str):
            hosts.setdefault(harness, block["label"])
    return hosts


def one_login(harness):
    """True where that harness keeps one login for each provider, as its manifest's `[auth]
    accounts = false` says: no other subscription of a provider can be logged in on it."""
    return (manifest(harness).get("auth") or {}).get("accounts") is False


def signs_in_again(harness, account):
    """False for that harness's usual login (`account` None or DEFAULT_ACCOUNT) where its
    manifest says `[auth] again = false`: its adapter's `login again` cannot sign that one in
    afresh over a login that still stands, so nothing offers it."""
    return (account not in (None, DEFAULT_ACCOUNT)
            or (manifest(harness).get("auth") or {}).get("again") is not False)


def listed_providers(harness):
    """Every provider that harness can log in to, as its adapter's `providers` verb lists them:
    (id, name, mode, takes), the logged-in ones first with their mode, `subscription`, `free` or
    `payg`, and the rest with none, each with what a login to it takes, `sign-in` or `key`,
    where the harness says, else "".  The one with the harness's own id is the harness's own, named as `+
    add` offers the harness (provider_hosts): OpenCode's is OpenCode, whatever OpenCode calls
    it.  Error, in the adapter's own last words, when it lists none."""
    try:
        proc = run_adapter([str(adapter(harness)), "providers"], timeout=75, env=child_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Error(f"{harness} providers: {exc}") from exc
    own = provider_hosts().get(harness)
    rows = [(fields[0], own if own and fields[0] == harness else fields[1], fields[2],
             fields[3] if len(fields) == 4 else "")
            for fields in (line.split("\t") for line in proc.stdout.splitlines())
            if len(fields) in (3, 4) and fields[0]]
    if proc.returncode or not rows:
        raise Error((proc.stderr.strip().splitlines() or [f"{harness} lists no provider"])[-1])
    return rows


def shipped():
    """The shipped config.default.toml as it parses, {} when it does not: the providers the
    `c` screen's `+ add` offers, each added as it is here."""
    try:
        return _read_toml(REPO / DEFAULT_CONFIG_NAME) or {}
    except Error:
        return {}


def company(cfg, maker):
    """The provider `maker` makes the models of: the one whose `maker` names it,
    the config's own table before the shipped one, else its name in lower case; none for an
    unnamed maker."""
    if not maker or not isinstance(maker, str):
        return None
    tables = [*cfg["providers"].items(), *(shipped().get("providers") or {}).items()]
    return next((name for name, entry in tables
                 if isinstance(entry, dict) and entry.get("maker") == maker), maker.lower())


def _names_group(group):
    return (isinstance(group, list) and all(isinstance(name, str) for name in group)
            and len(set(group)) == len(group))


def _got(value):
    try:
        return f" (got {value!r})"
    except ValueError:      # a huge int has no repr
        return ""


def _effective(defaults, left, where):
    """`[defaults]` as new seats take them, in place: the marks checked, then kept to models
    `left` (_fall_back)."""
    if not isinstance(defaults.get("orchestrator", ""), str):
        raise Error(f"{where}.orchestrator must be a model name{_got(defaults['orchestrator'])}")
    for key in ("workers", "reviewers"):
        group = defaults.get(key, [])
        if not _names_group(group):
            raise Error(f"{where}.{key} must list distinct model names{_got(group)}")
    if "continue_with" in defaults:
        _check_continue_with(f"{where}.continue_with", defaults["continue_with"])
    # a main to go back to is a moved seat's alone (orch.role_texts): new seats start on theirs
    defaults.pop("back_to", None)
    if left:    # a config handed to save may offer none: every pair then fails its mark
        _fall_back(defaults, left, "workers" in defaults)   # workers nobody wrote are no choice
    return defaults


def _as_loaded(defaults, left, where):
    """`[defaults]` as load() gives them: marks as new seats take them, choices' shape checked."""
    return role_choices.checked(_effective(defaults, left, where), where)


def _fall_back(defaults, left, written=True):
    """Keep defaults to models `left`; empty builders or reviewers written on a record with
    `reviewers` stay empty, and a `[defaults]` that never named its executors falls back to
    the first model."""
    if defaults.get("orchestrator") not in left:
        defaults["orchestrator"] = left[0]
    named = defaults.get("workers") or []
    defaults["workers"] = [model for model in named if model in left] or (
        [] if not named and written and "reviewers" in defaults else [left[0]])
    if "reviewers" in defaults:
        reviewers = defaults["reviewers"]
        defaults["reviewers"] = [model for model in reviewers if model in left] or (
            [] if not reviewers else [left[0]])


_ASKED = {}       # (harness, account): when that login was last asked here, and the process asking


def catalog_table(harness):
    """The `[catalog]` table of that harness's manifest, as catalog() returns a list.

    Keyed by model id, in file order, each with its `label` and its `efforts` strongest last;
    written from the harness's own docs or `--help` for one that cannot list its models.
    `efforts = ["none"]` is a model that runs at no effort, and is configured `effort = "none"`;
    an entry that names no efforts is a model whose efforts nobody has said.
    """
    table = manifest(harness).get("catalog")
    if not isinstance(table, dict):
        return []
    return [{"id": model, "label": str(entry.get("label") or model),
             "efforts": [word for word in entry.get("efforts") or [] if isinstance(word, str)]}
            for model, entry in table.items() if isinstance(entry, dict)]


def forget_catalog(harness):
    """Ask that harness's logins for their models afresh next time: a login has just changed
    them."""
    for key in [key for key in _ASKED if key[0] == harness]:
        _ASKED.pop(key, None)


def _logins(cfg, harness):
    """{account: its providers} for each login whose models are that harness's: every
    subscription (`accounts`) of each provider `cfg` runs there, the usual login of one listing
    none.  The usual login alone without `cfg`, where it runs no provider there, or where the
    harness keeps one login (one_login)."""
    logins = {}
    if cfg and not one_login(harness):
        on = {provider for provider, runs in _runs_on(cfg) if runs == harness}
        for provider in (provider for provider in cfg["providers"] if provider in on):
            for account in accounts(cfg, provider) or [DEFAULT_ACCOUNT]:
                logins.setdefault(account, []).append(provider)
    return logins or {DEFAULT_ACCOUNT: []}


def _listed(harness, account, providers):
    """What one login of that harness lists (catalog) within CATALOG_TTL, [] for nothing usable."""
    try:
        proc = run_adapter([str(adapter(harness)), "models"], timeout=CATALOG_TTL,
                           env={**child_env(), **account_env(account), **provider_env(providers)})
        out = proc.stdout if proc.returncode == 0 else ""
    except (Error, OSError, subprocess.TimeoutExpired):
        out = ""
    return [{"id": fields[0], "label": fields[1] or fields[0], "efforts": fields[2].split()}
            for fields in (line.split("\t") for line in out.splitlines())
            if len(fields) == 3 and fields[0]]


def _kept(harness):
    """Where each login's last listing of that harness is kept, `<account>.json`, for all."""
    return _self.STATE / "listings" / harness


def _ask(harness, account, providers):
    """One login of that harness asked for its models by a process of its own (_keep), which
    outlives a screen that stops waiting on it, and marks itself so that what the harness
    leaves once it ends is swept (owner.leftovers); None where none starts."""
    from . import owner     # here: only an ask needs it, and a harness's probe imports config
    try:
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; from agentkit import config, owner; "
             "owner.mark('model listing'); config._keep(*sys.argv[1:])",
             str(_kept(harness)), harness, account, *providers],
            cwd=REPO, env=owner.unmarked(child_env()), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return None


def _keep(kept, harness, account, *providers):
    """`_ask`'s process: what that login lists kept in `kept`, unless one asked later is kept
    there.  Each ask takes the next number there as it starts, which orders them whatever the
    clock does.  A listing that fails, runs out of time or lists nothing replaces nothing."""
    path = Path(kept) / f"{account}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _record_lock(path):           # each writer's temporary file is the same one
        held = _held(path)
        asked = held.get("asks", 0) + 1
        _write_json(path, {**held, "asks": asked}, prepare=False)
    listed = _listed(harness, account, list(providers))
    if listed:
        with _record_lock(path):
            held = _held(path)
            if held.get("asked", 0) < asked:
                _write_json(path, {**held, "asked": asked, "models": listed}, prepare=False)


def catalog(harness, cfg=None):
    """The models that harness can run: dicts of `id`, `label` and `efforts`, strongest last.

    Each model once, as the first login (_logins: of `cfg`'s subscriptions there) to list it
    says it.  `adapters/<h>.sh models` answers, told the login (account_env, provider_env), one
    `id<TAB>label<TAB>efforts` line per model: live where the harness lists its own, else from
    the `[catalog]` table of its manifest, and failing where the harness's own listing fails.
    `none` is the one effort of a model that runs at no effort; an empty efforts field, a model
    whose efforts its harness does not say.  What a login answers stands until a newer answer
    is read (_ask), and a login never answered stands on that table (catalog_held).  The logins
    are asked at once, each once a minute at most, because a live listing asks the harness's
    server, and waited on CATALOG_WAIT seconds.
    """
    return _asking(harness, cfg, CATALOG_WAIT)


def catalog_now(harness, cfg=None):
    """catalog(harness, cfg) for a key that is drawn at once: catalog_held once it answers
    within CATALOG_NOW seconds, as a cached one does, or before it has.

    A listing asks the harness itself and can take half a minute, so it goes on in the
    background and the next key reads it.  Only an effort pressed on `c` reads this way;
    `ak doctor`, a model id's step and a harness's list there ask catalog() as before.
    """
    return _asking(harness, cfg, CATALOG_NOW)


def _asking(harness, cfg, wait):
    """catalog_held once each of that harness's logins has answered, or `wait` seconds on, each
    one not asked here for CATALOG_TTL seconds asked first.  An answer after that is kept all
    the same (_ask), and the next look reads it."""
    now, asking = time.monotonic(), []
    for account, providers in _logins(cfg, harness).items():
        when, proc = _ASKED.get((harness, account), (-CATALOG_TTL, None))
        if now - when >= CATALOG_TTL:
            _ASKED[harness, account] = (now, proc := _ask(harness, account, providers))
        asking.append(proc)
    for proc in filter(None, asking):
        with suppress(subprocess.TimeoutExpired):       # kept all the same when it answers
            proc.wait(max(0, now + wait - time.monotonic()))
    return catalog_held(harness, cfg)


def _held(path):
    """What `path` keeps (_keep): the `models` one login listed, the number of the ask that
    listed them (`asked`) and of the last ask (`asks`); {} for none."""
    try:
        held = _read_json(path, shared=True)
    except Error:
        return {}                      # one unreadable is replaced by the next listing
    return held if isinstance(held, dict) else {}


def _held_models(harness, account):
    """Raw valid model rows (`id` str) kept for `account` on `harness`, or []."""
    if not (isinstance(account, str) and account
            and not any(bad in account for bad in ("/", "\\", "\0"))
            and account not in (".", "..")):
        return []
    rows = _held(_kept(harness) / f"{account}.json").get("models")
    if not isinstance(rows, list):
        return []
    return [row for row in rows
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]]


def catalog_held_by_login(harness, cfg=None, first=None):
    """Raw live-listed model rows kept for `harness`, one list per login: `first` (defaulting
    to DEFAULT_ACCOUNT) first, then any other configured logins (`_logins`), preserving each
    login's live label without manifest substitution."""
    if not _kept(harness).is_dir():
        return []
    own = first if isinstance(first, str) and first else DEFAULT_ACCOUNT
    accounts = [own, *(account for account in _logins(cfg, harness) if account != own)]
    return [_held_models(harness, account) for account in accounts]


def catalog_held(harness, cfg=None, *, after_read=False):
    """catalog(harness, cfg) as its logins last listed it, however long ago and in whichever
    process, its manifest's table standing in for each never listed: for a draw, which asks no
    harness and waits on none. With `after_read`, an unasked catalog has no release news.
    Each model is labelled as every screen names it (model_label)."""
    # a draw reads no config for a harness never listed
    kept = _kept(harness)
    accounts = _logins(cfg, harness) if kept.is_dir() else [DEFAULT_ACCOUNT]
    if after_read and not any((kept / f"{account}.json").is_file() for account in accounts):
        return []
    table, models = catalog_table(harness), {}
    for account in accounts:
        for model in _held_models(harness, account) or table:
            models.setdefault(model["id"], model)
    return [{**model,
             "label": model_label(harness, model["id"],
                                  model["label"] if isinstance(model.get("label"), str) else ""),
             "efforts": [word for word in (model.get("efforts")
                                           if isinstance(model.get("efforts"), list) else [])
                         if isinstance(word, str)]}
            for model in models.values()]


def _suffixed_efforts(harness):
    """Whether that harness accepts `<model>-<effort>` as a full id at effort `none`."""
    block = manifest(harness).get("effort")
    return isinstance(block, dict) and block.get("suffixed_ids") is True


def effort_rank(effort):
    """Where an effort stands among the words ak knows, the highest last; a word ak does not
    know, or no effort, stands below them all."""
    return EFFORT_ORDER.index(effort) if effort in EFFORT_ORDER else -1


def efforts(harness, model=None, listing=None):
    """That harness's effort words, in the order the `c` screen lists them -- or that model's.

    A model's are the first of these to say them: its harness's `listing` (catalog() unless
    given: catalog_held for a draw), its adapter's `[catalog]` row --
    `none` alone for one that runs at no effort, or for a `<model>-<effort>` full id where the
    manifest sets `[effort] suffixed_ids = true` and `<model>` takes `<effort>` -- its adapter's
    `[effort] levels`, the fixed list, which holds every word the shipped defaults use.  Without
    a model nothing is listed.
    """
    if model is not None:
        tables = ((listing or catalog)(harness), catalog_table(harness))
        for table in tables:
            said = next((entry["efforts"] for entry in table
                         if entry["id"] == model and entry["efforts"]), None)
            if said:
                return list(said)
        if isinstance(model, str) and _suffixed_efforts(harness):
            bare, sep, suffix = model.rpartition("-")
            if bare and sep and suffix != "none":
                for table in tables:
                    said = next((entry["efforts"] for entry in table
                                 if entry["id"] == bare and entry["efforts"]), None)
                    if said:
                        if suffix in said:
                            return ["none"]
                        break
    block = manifest(harness).get("effort")
    levels = block.get("levels") if isinstance(block, dict) else None
    if isinstance(levels, list) and levels and all(
            isinstance(word, str) and word for word in levels):
        return list(levels)
    return list(EFFORTS)


def _toml_key(key):
    if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    return _toml_string(key)


def _toml_string(text):
    if isinstance(text, str):
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise Error(f"cannot write {text!r} to {CONFIG_NAME}: not valid UTF-8") from None
    # json.dumps escapes every control character a TOML string forbids but DEL
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def read_whole(digits):
    """The whole number decimal `digits` write, past the most digits Python reads in decimal
    (sys.get_int_max_str_digits) too, as tomllib reads them and `whole` writes them."""
    number = 0
    for start in range(0, len(digits), 9):
        chunk = digits[start:start + 9]
        number = number * 10 ** len(chunk) + int(chunk)
    return number


def whole(value):
    """`value` as str gives it, a whole number past the most digits Python writes in decimal
    (sys.get_int_max_str_digits) in hex: TOML's too, which tomllib reads back with no such limit,
    so a number config.toml takes, as host_policy's have no top, is written and shown.  TOML's
    hex has no sign, so one that long under 0 is refused."""
    try:
        return str(value)
    except ValueError:
        if value < 0:
            raise Error(f"cannot write a number under 0 of more than "
                        f"{sys.get_int_max_str_digits()} digits to {CONFIG_NAME}") from None
        return hex(value)


def _toml_value(value):
    # bool before int: isinstance(True, int) is true and TOML spells them differently.
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return whole(value)
    if isinstance(value, ExactFloat):
        return value.raw
    if isinstance(value, float):
        if math.isnan(value):       # repr drops the sign tomllib reads of -nan
            return "-nan" if math.copysign(1, value) < 0 else "nan"
        return repr(value)      # inf and -inf as TOML spells them too
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(f"{_toml_key(key)} = {_toml_value(item)}"
                          for key, item in value.items())
        return "{" + inner + "}"
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        return value.isoformat()
    raise Error(f"cannot write {value!r} to {CONFIG_NAME}: not a TOML value")


def _ordered(items, first):
    """Those pairs in a canonical key order, then whatever else the dict held, in place."""
    led = [pair for key in first for pair in items if pair[0] == key]
    return led + [pair for pair in items if pair[0] not in set(first)]


SAVE_HEADER = ("# agentkit's config, written by the menu's `c` screen. It is rewritten whole on "
               "every change,",
               "# so a comment left here would not survive it; unknown keys are kept as they are.")
_TOP_ORDER = ("work", "max_gates", "min_free_mb", "max_load", "run_memory_max_mb",
              "pace_margin")
_DEFAULTS_ORDER = ("orchestrator", "workers", "reviewers")
_MODEL_ORDER = ("harness", "model", "effort", "exec_effort", "review_effort", "provider",
                "meter", "mode")
_PROVIDER_ORDER = ("mode", "usage_model", "usage_effort")


def _dump_table(path, table, chunks):
    """One TOML table and the tables it holds, appended to chunks; unknown ones included.

    Tables the schema knows are ordered canonically by the caller; anything else -- a new
    top-level table, a nested table -- is written in place and every array inline, which holds
    any mix of values and tables, so a setting this writer never heard of still survives a menu
    edit with its value unchanged.
    """
    chunks.append(["[" + ".".join(_toml_key(part) for part in path) + "]"] +
                  [f"{_toml_key(key)} = {_toml_value(item)}"
                   for key, item in table.items() if not isinstance(item, dict)])
    for key, item in table.items():
        if isinstance(item, dict):
            _dump_table([*path, key], item, chunks)


def dump(cfg):
    """This config as TOML text: the known tables canonically ordered, the rest in place."""
    for table in ("defaults", "models", "providers"):
        if table in cfg and not isinstance(cfg[table], dict):
            raise Error(f"cannot write {CONFIG_NAME}: [{table}] is not a table")
    chunks = [list(SAVE_HEADER)]
    scalars = [(key, value) for key, value in cfg.items() if not isinstance(value, dict)]
    if scalars:
        chunks.append([f"{_toml_key(key)} = {_toml_value(value)}"
                       for key, value in _ordered(scalars, _TOP_ORDER)])
    if "defaults" in cfg:       # [defaults.continue_with] as the table it is read from
        _dump_table(["defaults"], dict(_ordered(list(cfg["defaults"].items()), _DEFAULTS_ORDER)),
                    chunks)
    for table, order in (("models", _MODEL_ORDER), ("providers", _PROVIDER_ORDER)):
        for name, entry in (cfg.get(table) or {}).items():
            if not isinstance(entry, dict):
                raise Error(f"cannot write {CONFIG_NAME}: [{table}.{name}] is not a table")
            chunks.append(["[" + table + "." + _toml_key(name) + "]"] +
                          [f"{_toml_key(key)} = {_toml_value(value)}"
                           for key, value in _ordered(list(entry.items()), order)])
    for key, value in cfg.items():
        if key not in ("defaults", "models", "providers") and isinstance(value, dict):
            _dump_table([key], value, chunks)
    return "\n\n".join("\n".join(chunk) for chunk in chunks) + "\n"


def save(cfg, defaults=None):
    """Write the config back to ~/.agentkit/config.toml, atomically.

    The standard library parses TOML but does not write it, so this is the small writer for
    this schema: the known keys canonically ordered, every unknown key copied through with its
    value unchanged.  The text is built whole before anything is touched, then moved into
    place, so a value that will not write leaves the file it found behind.  The file keeps
    the 0600 install.sh gave it: a replace inherits the temp file's mode, not the old one's.
    A menu open for hours can hold older marks, so edits apply to the file's [defaults], or
    what its legacy tiers meant (_stored_defaults), falling back to `cfg` only when the file
    has none.  Naming both orchestrator and workers starts a new team whose workers review
    unless told otherwise.  A settings save passes over models removed since (passed_over).
    Every seat first holds the efforts the entries load gives it, the shipped default's for a
    file with none (keep_efforts), so none moves with them.  All of it under the config lock,
    so no other write lands between the file read and the file written, nor on the same temp
    file.

    Each role_choices pair written anew needs a model marked for its role (role_choices.checked),
    a pair the file holds keeping its own while its model is unmarked.  A `defaults` of
    role_choices alone (role_choices.set_choices) replaces those roles in the file's latest
    config, `cfg` written only where there is no file yet, every pair in them needing its mark.
    An edit given with a `cfg` holding no models, settings alone, goes over the config load
    reads, file or shipped.
    """
    cfg.pop("turns_on_machines", None)      # the switch each machine's marks replaced (#2471)
    _work_in(cfg)
    given, path = cfg, HOME / CONFIG_NAME
    ensure_dirs()       # the lock is the directory's
    with _config_lock():
        try:
            home = _read_toml(path) or {}
            held = _stored_defaults(home)
        except Error:
            home = held = None       # nothing readable to keep: `cfg`'s are written
        try:
            before = _load(check_defaults=False)    # a save may mend what load() refuses
        except Error:
            before = None       # no entries readable: no seat had efforts off them to keep
        field, explicit = role_choices.FIELD, ()
        mend = defaults is None and isinstance(held, dict)  # passed over once checked as written
        if defaults is None:
            defaults = cfg.get("defaults") if held is None else held
        elif isinstance(defaults, dict):
            choices_only = defaults.keys() == {field}
            if choices_only:
                explicit = defaults[field]
            if "models" not in cfg or (choices_only and path.exists()):  # else `cfg` is written
                cfg = _load(check_defaults=held is None)    # those held are checked once edited
            base = cfg.get("defaults", {}) if held is None else held
            if not isinstance(base, dict):
                raise Error(f"cannot write {CONFIG_NAME}: [defaults] is not a table")
            if team := {"orchestrator", "workers"} <= defaults.keys():
                base = {key: value for key, value in base.items() if key != "reviewers"}
            elif "reviewers" not in base and defaults.keys() & {"workers", "reviewers"}:
                # Resolve the omitted group independently of any field being repaired.
                workers = base.get("workers")
                if left := offered(cfg):
                    prior = {"workers": workers} if _names_group(workers) else {}
                    _fall_back(prior, left)
                    base = {**base, "reviewers": role_choices.reviewers(prior)}
                    if workers == []:
                        base["workers"] = prior["workers"]
            if not team and field in defaults:
                stored, edits = base.get(field, {}), defaults[field]
                if not isinstance(stored, dict) or not isinstance(edits, dict):
                    raise Error(f"[defaults].{field} must be a table of roles")
                defaults = {**defaults, field: {**stored, **edits}}
            defaults = {**base, **defaults}
        source = before
        if source is None and home is not None:
            # A save may be repairing an unrelated setting that load() refuses.
            with suppress(Error):
                _, source = _with_models(home)
        if isinstance(defaults, dict):
            marks = _effective(dict(defaults), offered(cfg), "[defaults]")
            shown = None    # as load() gave them: each effort their marks showed was accepted
            if before:
                with suppress(Error):
                    shown = _as_loaded(dict(before["defaults"]), offered(before), "[defaults]")
            defaults = role_choices.checked(defaults, "[defaults]", cfg, marks=marks,
                                            previous=held, prior_record=shown,
                                            prior_cfg=source, explicit=explicit)
        if mend:
            defaults = passed_over(defaults, cfg)
        prev_models = (model_entries(source)
                       if isinstance(source, dict) and isinstance(source.get("models"), dict) else {})
        curr_models = model_entries(cfg) if isinstance(cfg.get("models"), dict) else {}
        removed = {**_removed_models(cfg), **_removed_models(home if home is not None else source)}
        for name, entry in prev_models.items():
            if name not in curr_models:
                removed[name] = model_identity(entry) or []
        for name in curr_models:
            removed.pop(name, None)
        if isinstance(defaults, dict) and "removed_choices" in defaults:
            defaults = {key: value for key, value in defaults.items() if key != "removed_choices"}
        saved = cfg if defaults is None else {**cfg, "defaults": defaults}
        if removed:
            saved = {**saved, REMOVED_MODELS: removed}
        elif REMOVED_MODELS in saved:
            saved = {key: value for key, value in saved.items() if key != REMOVED_MODELS}
        text = dump(rename_policy(saved))
        if before and any(
            efforts_of(entry) != efforts_of(curr_models[name])
            for name, entry in model_entries(before).items() if name in curr_models
        ):
            for name in session_records():
                keep_efforts(before, name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)
        if cfg is given:
            if removed:
                given[REMOVED_MODELS] = dict(removed)
            else:
                given.pop(REMOVED_MODELS, None)


def model(cfg, name):
    """Resolve a config.toml key to its harness/model/effort/provider dict."""
    try:
        entry = cfg["models"].get(name)
    except TypeError:       # a record's list where ak writes a name: no key, so no model
        entry = None
    if entry is None:
        known = ", ".join(sorted(cfg["models"]))
        raise Error(f"unknown model {name!r}; ~/.agentkit/config.toml defines: {known}")
    for field in ("harness", "model", "effort", "provider"):
        if not isinstance(entry, dict) or field not in entry:
            raise Error(f"~/.agentkit/config.toml: [models.{name}] is missing {field!r}")
    if not isinstance(entry["provider"], str):
        raise Error(f"~/.agentkit/config.toml: [models.{name}].provider must be text")
    if entry["provider"] not in cfg["providers"]:
        raise Error(f"~/.agentkit/config.toml: [models.{name}].provider={entry['provider']!r} "
                    "has no [providers.*] entry")
    return entry


def launch_model(cfg, name, role=None):
    """Resolve `name` as `model` does and refuse a missing provider table or non-text harness,
    model ID or role effort before starting a turn or saving new role choices against it."""
    entry = model(cfg, name)
    if not isinstance(cfg["providers"].get(entry["provider"]), dict):
        raise Error(f"~/.agentkit/config.toml: [models.{name}].provider={entry['provider']!r} "
                    "has no [providers.*] entry")
    for field in ("harness", "model"):
        if not isinstance(entry[field], str):
            raise Error(f"~/.agentkit/config.toml: [models.{name}].{field} must be text")
    if role is not None:
        key = ROLE_EFFORTS[role] if ROLE_EFFORTS[role] in entry else "effort"
        if not isinstance(entry[key], str):
            raise Error(f"~/.agentkit/config.toml: [models.{name}].{key} must be text")
    return entry


# The key each role's effort is read from: a seat's is `effort`, which also answers for a model
# that sets neither of the other two
ROLE_EFFORTS = {"orchestrator": "effort", "executor": "exec_effort", "reviewer": "review_effort"}


def role_effort(entry, role):
    """The effort one model entry runs at in a role: `orchestrator`, `executor` (a fixer's turn
    too) or `reviewer`."""
    return entry.get(ROLE_EFFORTS[role], entry["effort"])


def _text(value):
    """`value` where SQLite can store it as UTF-8 text, else None."""
    if not isinstance(value, str):
        return None
    try:
        value.encode()
    except UnicodeEncodeError:
        return None
    return value


def _word(value):
    """A non-blank UTF-8 string SQLite can keep, or None."""
    text = _text(value)
    return text if text and text.strip() else None


def worker_effort(cfg, name, role):
    """The effort the model entry `name` runs `role` at, or None where `name` is no entry or
    holds no effort word SQLite can keep."""
    try:
        return _word(role_effort(model(cfg, name), role)) if name else None
    except (Error, KeyError):       # no such entry, or a config that configures no models
        return None


def worker_model(cfg, name):
    """The `(harness, model_id)` the model entry `name` runs: `model_id` None where the
    harness picks, `(None, None)` where `name` is no entry."""
    try:
        entry = model(cfg, name) if name else None
    except (Error, KeyError):       # no such entry, or a config that configures no models
        return None, None
    return (_word(entry.get("harness")), _text(model_id(entry))) if entry else (None, None)


def record_role(cfg, state, role, name):
    """Record `name`'s effort, harness and model id for `role` on `state` at the run's
    launched config and efforts."""
    at = at_efforts(as_launched(cfg, state) if isinstance(cfg, dict) and "providers" in cfg
                    else cfg, state)
    harness, model = worker_model(at, name)
    state[f"{role}_effort"] = worker_effort(at, name, role)
    state[f"{role}_harness"] = harness
    state[f"{role}_model"] = model


def sync_role(cfg, state, role, name):
    """Update `role`'s metadata when `name` replaces a model already recorded on `state`,
    leaving an unstarted initial pick untouched until its turn begins."""
    if name != state.get(role) and any(f"{role}_{part}" in state
                                       for part in ("effort", "harness", "model")):
        if cfg is not None:
            record_role(cfg, state, role, name)
        else:
            for part in ("effort", "harness", "model"):
                state.pop(f"{role}_{part}", None)


def efforts_of(entry):
    """The effort keys (ROLE_EFFORTS) an entry sets, as a record's `efforts` holds a model's."""
    return {key: entry[key] for key in ROLE_EFFORTS.values() if key in entry}


def _worded(efforts):
    """A seat record's `efforts` without a build or review effort that is no word (a hand-edited
    null), as it is read (_validate_session) and as its efforts are changed (change_efforts,
    update_session's `change`): that role follows the effort, as one never set does.  Any other
    shape is handed back as it is, an effort that is no word too, for _validate_session to
    refuse: every writer reads the effort."""
    if not isinstance(efforts, dict):
        return efforts
    return {model: {key: word for key, word in held.items() if isinstance(word, str)
                    or key == "effort" or key not in ROLE_EFFORTS.values()}
            if isinstance(held, dict) else held for model, held in efforts.items()}


def held_efforts(entry, keys):
    """`entry` with each of `keys` (ROLE_EFFORTS) that follows its effort set to that effort,
    every key it sets kept: a new effort then leaves those where they stood."""
    return {**dict.fromkeys(keys, entry["effort"]), **entry}


def orchestrating_at(models, data, model, effort):
    """Seat record `data`'s efforts with `model`'s orchestrator effort at `effort`, every other
    key kept and one that followed it set where it stood, so its builds and reviews stay as they
    were; a model it holds none for starts from its entry's in `models`."""
    efforts = dict(data.get("efforts") or {})
    own = efforts.get(model) or efforts_of(models[model])
    return {**efforts, model: {**held_efforts(own, ROLE_EFFORTS.values()), "effort": effort}}


def at_efforts(cfg, record):
    """`cfg` as the seat or run `record` runs it: each model its `efforts` names (own_efforts, a
    receipt's every model's as launched) at those, every other at its entry's own."""
    held = (record or {}).get("efforts") or {}
    if not held:
        return cfg      # nothing to run at, and a config of no models stays as it is
    return {**cfg, "models": {
        name: {**{key: value for key, value in entry.items() if key not in ROLE_EFFORTS.values()},
               **held[name]} if name in held and isinstance(entry, dict) else entry
        for name, entry in cfg["models"].items()}}


def launched_effort(record, name, role):
    """The effort run `record`'s receipt (run_marks), or a seat's record, holds for model `name`
    in `role`, the one at_efforts runs it at; None where it holds none, or none that is a word:
    unlike at_efforts, no entry's own stands in."""
    held = record.get("efforts")
    if not name or not isinstance(held, dict):      # no model, as worker_effort; no names held
        return None
    try:
        return _word(role_effort(held[name], role))
    except (KeyError, TypeError, AttributeError):
        return None


def launched_model(record, name):
    """The `(harness, model_id)` run `record`'s receipt (run_marks) holds for model `name`:
    `model_id` None where the harness picks, `(None, None)` where the receipt holds no entry."""
    held = record.get("models")
    if not isinstance(name, str) or not name or not isinstance(held, dict):
        return None, None
    entry = held.get(name)
    if not isinstance(entry, dict):
        return None, None
    return _word(entry.get("harness")), _text(model_id(entry))


def current_model(name, *, read=None):
    """What a launch now would record for `name`, even if another entry, or another key of its
    own, cannot be validated or written to a receipt."""
    if not name:
        return None, None
    try:
        _, cfg = _with_models(_read_toml(HOME / CONFIG_NAME, read), read)
        entry = cfg["models"][name]
        if isinstance(entry, dict):     # the keys launched_model reads
            entry = {key: entry[key] for key in ("harness", "model") if key in entry}
        receipt = run_marks({"models": {name: entry}}, None)
    except (Error, KeyError, TypeError, ValueError, RecursionError):
        return None, None
    return launched_model(receipt, name)


def as_launched(cfg, record):
    """`cfg` as run `record` was launched with it, hiding from the run each of its marks the
    config has renamed or removed since -- its `workers`, `reviewers`, `executor`, `reviewer`,
    `launch_executor`, `launch_reviewer`, `own_orchestrator` and `launch_opts`' `--exec` and
    `--review`: that mark reads as the `[models.*]` entry the launch recorded (`models`,
    run_marks), so the same model goes on building and reviewing.  A mark the config defines is
    the config's, and a recorded one whose provider it no longer defines stays gone, as does any
    other mark and every mark of a record without `models` (launched before it)."""
    record = record or {}
    opts = record.get("launch_opts") or {}
    marks = {*(record.get("workers") or ()), *(record.get("reviewers") or ()),
             *(record.get(key) for key in ("executor", "reviewer", "launch_executor",
                                           "launch_reviewer", "own_orchestrator",
                                           "launched_orchestrator")),
             opts.get("--exec"), opts.get("--review")}
    gone = {name: entry for name, entry in (record.get("models") or {}).items()
            if name in marks and name not in cfg["models"]}
    if not gone:
        return cfg
    kept = offered({"models": gone, "providers": cfg["providers"]})
    return {**cfg, "models": {**cfg["models"], **{name: gone[name] for name in kept}}}


def run_efforts(cfg, record):
    """The `efforts` of run_marks alone, every model's at the seat `record`'s (at_efforts), for a
    reader of efforts (launched_effort): writing its `models` raises on an entry JSON cannot
    hold, as a whole number past Python's decimal digits, which no effort needs."""
    return {"efforts": {name: efforts_of(entry)
                        for name, entry in at_efforts(cfg, record)["models"].items()
                        if isinstance(entry, dict)}}


def run_marks(cfg, record):
    """What a run's receipt records of every model at launch: its `efforts` (run_efforts) and
    its `models` entry (as_launched)."""
    marks = run_efforts(cfg, record)
    # one drawn for the whole run where a role ticks others: its own receipt ticks none
    for role in ("executor", "reviewer"):
        for name, levels in role_choices.marked(cfg, record, role).items():
            if levels != [role_choices.scalar_effort(cfg, record, role, name)]:
                marks["efforts"][name][ROLE_EFFORTS[role]] = role_choices.draw(cfg, record, role, name)
    return {**marks,
            # TOML holds dates, inf and nan JSON cannot, and no entry key a run reads is one
            "models": json.loads(json.dumps(cfg["models"], default=str), parse_constant=str)}


def model_id(entry):
    """The model id of its own the [models.*] entry `entry` runs: None where it is no entry or
    names none, no text or `default`, as the harness picks."""
    model = entry.get("model") if isinstance(entry, dict) else None
    return model if isinstance(model, str) and model not in ("", DEFAULT_MODEL) else None


def model_name(cfg, name):
    """The full name every screen shows the configured model `name` by: `Opus 5.5` for one
    running `claude-opus-5-5`, `Nova 7.1` for `claude-nova-7-1` (model_label, off the entry's own
    `label` where it has one, model_entry, else its id, so no draw waits on a listing).  Where it
    names no id of its own (`model_id`), the entry's own `name`, else `name` itself.
    """
    entry = (cfg.get("models") or {}).get(name)
    model = model_id(entry)
    if model is None:
        return isinstance(entry, dict) and _word(entry.get("name")) or name
    label = entry.get("label")
    return model_label(entry.get("harness") or "", model, label if isinstance(label, str) else "")


def model_entry(harness, model, label, **fields):
    """The [models.*] entry, `fields` beside, that runs that harness's `model`, which its listing
    names `label`: the listing is at hand only where a model is added, so a label that names it
    (model_label) otherwise than its id, `LongCat 2.5 Free` for `longcat-2.5-free`, is kept in
    it.  DEFAULT_MODEL's is kept as its `name`: a `label` an older ak kept of one names no row."""
    if model == DEFAULT_MODEL or model_label(harness, model, label) != model_label(harness, model):
        fields["name" if model == DEFAULT_MODEL else "label"] = label
    return {"harness": harness, "model": model, **fields}


def model_at(cfg, record, name, role):
    """How every screen names model `name` in `role` for the seat `record`: `Opus 5.5 max`, its
    full name (model_name), then the effort the seat runs it at in that role over the config's
    (at_efforts), as model_said says them."""
    return model_said(cfg, name, worker_effort(at_efforts(cfg, record), name, role))


def model_said(cfg, name, effort):
    """`Opus 5.5 max`: model `name`'s full name (model_name), then `effort`, or its name alone
    where that is no effort or `none`."""
    return model_name(cfg, name) + (f" {effort}" if effort and effort != "none" else "")


def model_label(harness, model, said=""):
    """What every screen calls the model that harness runs as `model` and lists as `said`: the
    label its manifest's `[catalog]` gives that id, else its name and number, read off what its
    harness calls it (`said`, else the id) so that a model nobody has written down is named too.

    A provider's prefix (`acme/`) and a trailing date (`-20251101`) are no part of that name,
    and the rest is said as every model's name is (`spoken`), the family words every manifest's
    (`families`): a harness runs other makers' models too, and `acme-nova-7-1` is `Nova 7.1`
    whichever runs it.  A manifest that will not read names nothing, so no draw stops on it.
    """
    table = shown_manifest(harness).get("catalog")
    entry = table.get(model) if isinstance(table, dict) else None
    label = entry.get("label") if isinstance(entry, dict) else None
    if isinstance(label, str) and label:
        return label
    return spoken(re.sub(r"-[0-9]{8}$", "", (said or model).rsplit("/", 1)[-1]),
                  families(shown=True))


def families(shown=False):
    """The family word of each manifest ak reads (`manifests`), the words `spoken` and
    `staffing.lab` match through `family`."""
    return look.once(("families", shown),
                     lambda: [found.get("family") for _, found in manifests(shown)])


def family_maker(word):
    """The lab (`maker`) of the family `word`: the `maker` of the first manifest
    that declares that family, matched under `str.casefold`, and names one; None where none
    does."""
    if not isinstance(word, str) or not word:
        return None
    target = word.casefold()
    return next((found["maker"] for _, found in manifests()
                 if isinstance(found.get("family"), str)
                 and found["family"].casefold() == target
                 and isinstance(found.get("maker"), str) and found["maker"]), None)


def family(name, words=None):
    """The first of `words` (else `families()`) that `name` opens with, matched without case
    before the end, `-` or a space; None where none matches."""
    return next((word for word in (families() if words is None else words)
                 if isinstance(word, str) and word
                 and name[:len(word)].lower() == word.lower()
                 and name[len(word):len(word) + 1] in ("", "-", " ")), None)


def spoken(name, families):
    """`name` as ak says a model's: without its maker's family word, the first of `families`
    it opens with (`family`), unless only numbers follow.  A hyphen is a space, between two
    numbers a point, and a word in small letters opens with a capital: where the family word is
    `Acme`, `acme-nova-7-1` is `Nova 7.1`, `ACME-7.2-Vega` is `7.2 Vega` and `acme-7` is
    `Acme 7`."""
    word = family(name, families)
    if word:
        rest = name[len(word) + 1:]
        name = word + name[len(word):] if not rest.strip("0123456789.- ") else rest
    name = re.sub(r"(?<=[0-9])-(?=[0-9])", ".", name).replace("-", " ")
    return " ".join(word[:1].upper() + word[1:] if word.islower() else word
                    for word in name.split())


def normalize_session(name):
    """Whitespace has the same spelling at creation, lookup and in rename pointers."""
    return " ".join(name.split()) if isinstance(name, str) else name


# Every file a seat owns under STATE is `<kind>-<seat>.<ext>`, named here and nowhere else: a
# rename moves them, a stop and the daily collector find them by this table.  Its locks and
# temporaries share the stem.
SEAT_FILES = {
    "log": "txt",        # left by the retired prose-question reader; goes with its seat
    "session": "json",   # the seat's record, or a pointer a rename left at an old name
    "notify": "json",    # the last notification it sent, for the menu's state column
    "card": "json",      # its notification transition latch
    "seat": "json",      # its last classified live state and since when
    "hook": "json",      # what its harness's own lifecycle hooks say it is doing
    "heard": "json",     # the last moment those hooks heard an event at (`heard_at`)
    "plan": "md",        # its plan, which the menu row reads its bar from
    "stop": "json",      # this turn's start, for the stop hook's rule
    "live": "txt",       # when its own ssh last reached the live host (`guard.live_reach`)
    "title": "json",     # the title last read from its conversation
    "input": "jsonl",    # each line ak typed, with its source and conversation
    "rulebook": "md",    # the rulebook its orchestrator was started on
    "verify": "lock",    # held by one verification of its plan at a time (`plan.verifying`)
    "unverified": "txt",  # how many deliveries are owed a verification of its plan begun after them (`plan._owed`)
    # written by nothing since deliveries stopped waiting for verifications: named so a stop and the daily
    # collector still take those a host holds from before, as they take every other file of a gone seat
    "verified": "txt",
    "check": "txt",      # the done check going on, which holds it locked, or its gaps nobody was given (`done_check.ask`)
    "checked": "txt",    # what its last done check finding no gap read (`done_check.keep`)
    "asks": "md",        # what its owner asked for, one line each (`asks.listed`)
    "answers": "json",   # what its last done check left of each: what held it, or its gaps (`asks.answered`)
    "owed": "json",      # whether its finished plan owed that check when last asked, beside what that read (`done_check.owed`)
    "pictures": "jsonl", # each picture of a screen it kept for its done check (`done_check.look`)
    # left by the prompts that named a rulebook to read, before they carried it: goes with its
    # seat, and a change may still be told against it (`orch.rulebook_change`)
    "rules": "md",
    "change": "md",      # rulebook news too long for its prompt, which names it (`orch.rulebook_pointer`)
    "held": "md",        # the rulebook its conversation was last handed
    "launch": "sh",      # the command a pane runs, until it starts: one per launch, `.sh` a token (`orch.seat_command`)
    "refused": "txt",    # its screen when it read at its prompt yet took no line (`watch.untyped`)
    "handover": "md",    # what moves to another harness handed it of its conversation (`orch.handover`)
    # written by nothing since seats stopped messaging one another: named so a stop and the daily collector still
    # take the queues a host holds from before, as they take every other file of a gone seat
    "tell": "json",
}


def _seat_name(name):
    name = normalize_session(name)
    if (not isinstance(name, str) or not name or name in (".", "..")
            or "/" in name or (os.name != "posix" and Path(name).name != name)):
        raise Error(f"invalid {SESSION_ENV} name {name!r}")
    return name


def session_path(name):
    """The state file for one tmux session, whose name must stay a single path component."""
    return _self.STATE / f"session-{_seat_name(name)}.json"


def seat_file(kind, name):
    """The seat's file of one SEAT_FILES kind; raises Error for a name session_path refuses."""
    return _self.STATE / f"{kind}-{_seat_name(name)}.{SEAT_FILES[kind]}"


def seat_file_str(kind, name):
    """`seat_file` as a str, avoiding Path construction in hot loops."""
    return os.path.join(os.fspath(_self.STATE), f"{kind}-{_seat_name(name)}.{SEAT_FILES[kind]}")


def seat_files(kind, paths=None):
    """(seat, path) for one SEAT_FILES kind, from `paths` or the state directory, in name order.
    The state directory's are kept while it is unchanged (`parsed`), paths and all, so only read
    them: an open screen stats every seat's record several times a second, and making each path
    again was most of what that cost."""
    try:
        return (parsed.read(_self.STATE, _LISTED[kind]) if paths is None
                else _seat_files(kind, [path.name for path in paths]))
    except OSError:
        return []       # no state yet, or none to list


def _seat_files(kind, names):
    head, tail = f"{kind}-", f".{SEAT_FILES[kind]}"
    return [(name[len(head):-len(tail)], _self.STATE / name) for name in sorted(names)
            if name.startswith(head) and name.endswith(tail)]


# a parse a kind, the same at every call: `parsed` keeps an answer under its file and its parse
_LISTED = {kind: lambda state, kind=kind: _seat_files(kind, os.listdir(state))
           for kind in SEAT_FILES}


def seat_file_owner(path):
    """(kind, seat) for a `<kind>-<seat>.<anything>` file of a SEAT_FILES kind, None otherwise."""
    stem, dot, ext = os.path.basename(path).rpartition(".")
    kind, sep, name = stem.partition("-")
    return (kind, name) if dot and ext and sep and name and kind in SEAT_FILES else None


SEAT_LOCK_SUFFIXES = (".lock", ".announce")


@contextmanager
def seat_file_lock(path, wait=True):
    """GC can unlink the lock between open and flock. A waiter on that inode must try again."""
    ensure_dirs()
    while True:
        with path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                if wait:
                    raise
                yield False
                return
            if os.fstat(lock.fileno()).st_nlink:
                yield True
                return


def notify_path(name):
    """Where the last notification a session sent is kept, for the menu's state column."""
    return seat_file("notify", name)


def card_path(name):
    """Where the per-session notification transition latch is kept."""
    return seat_file("card", name)


def _json(path):
    return json.loads(read_regular(path).decode("utf-8"))


def _read_json(path, shared=False):
    """The file's JSON, None for no file; `shared` is what it held when last parsed while it
    has not changed since (`parsed`), every reader's, so its caller only reads it."""
    try:
        return _load_json(path, shared)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Error(f"cannot read {path}: {exc}")


def _load_json(path, shared):
    try:
        return parsed.read(path, _json) if shared else _json(path)
    except (ValueError, RecursionError) as exc:     # no JSON, or none a parser here can hold
        raise Error(f"{path}: {exc}")


_NO_FILE = object()     # JSON null is a damaged record
_STRUCTURAL = errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.ENAMETOOLONG


def _session_json(path):
    """What a session file holds, or _NO_FILE where none is.  In a pass the disk is read once
    (`look`), whoever walks or follows it, and a write in it shows by the next; where that read
    found no file, lstat asks again each time, as a rename may install one meanwhile.  A failed
    read is an Error caused by an OSError only where a retry may read the file."""
    found = look.once(("session file", os.fspath(path)), lambda: _session_read(path))
    if not isinstance(found, OSError):
        return found
    clean = isinstance(found, FileNotFoundError)    # the read ran, and found no file there
    linked = False      # lstat found a link, which no stat showed leads to a regular file
    for attempt in range(2):
        try:
            mode = os.lstat(path).st_mode       # only lstat tells no file from a dangling link
        except FileNotFoundError:
            return _NO_FILE
        except OSError as exc:
            failed = exc.errno
        else:
            linked = stat.S_ISLNK(mode)
            try:
                # A file appeared since the read, maybe by a rename that also moved a pointer
                # this walk already read: only a walk from the first name tells whose it is.
                temporary = stat.S_ISREG(os.stat(path).st_mode if linked else mode)
                break
            except OSError as exc:
                failed = exc.errno
        if attempt or failed in _STRUCTURAL:
            temporary = not (clean or linked) and failed not in _STRUCTURAL
            break
    if temporary:
        raise Error(f"cannot read {path}: {found}") from found
    if clean:
        return None     # reads as JSON null does: damage, though a tolerant walk ends here
    raise Error(f"cannot read {path}: {found}") from None   # a failed read never ends a walk


def _session_read(path):
    """The JSON at `path`, or the OSError where the file is not there to read, without its
    traceback: a pass keeps it, and with that every frame above and all that its callers hold."""
    try:
        return _load_json(path, shared=True)
    except FileNotFoundError as gone:
        return gone.with_traceback(None)
    except OSError as exc:
        failed = exc.with_traceback(None)
    # A later stat can prove damage, never undo it. open_regular refuses a non-regular
    # file with an errno-less OSError.
    try:
        temporary = failed.errno not in (None, *_STRUCTURAL) and stat.S_ISREG(os.stat(path).st_mode)
    except FileNotFoundError:
        return failed
    except OSError as probe:
        temporary = probe.errno not in _STRUCTURAL
    raise Error(f"cannot read {path}: {failed}") from (failed if temporary else None)


def _rename_pointer(data):
    return isinstance(data, dict) and len(data) == 1 and isinstance(data.get("renamed"), str)


def _strict_session_json(path):
    """A record or a rename's pointer, None where no file is: anything else is damage."""
    data = _session_json(path)
    if data is _NO_FILE:
        return None
    if isinstance(data, dict) and ("renamed" not in data or _rename_pointer(data)):
        return data
    raise Error(f"{path} holds neither a session record nor a rename's pointer")


def resolve_session(name):
    """The name a session goes by now.

    `ak orch rename` leaves `{"renamed": "<new>"}` behind in the old state file, because the
    orchestrator that was started under the old name still carries it in $AGENTKIT_SESSION and
    hands it to every `ak` it runs.  Following the chain here means those calls keep landing on
    the right selection, and the right menu row, after the rename.
    """
    # A historical reference still names its seat if the file no longer holds a record.
    return _lookup_session(name, _session_json)[0]


def followed_session(name):
    """Return the name and record in one walk, refusing a damaged file at any hop.
    Only a possibly temporary read failure has an OSError as its cause."""
    return _lookup_session(name, _strict_session_json)


def typed_session(name):
    """The seat a person means by the `name` they typed: the one a file or tmux has it for
    literally, spaces included, else the slug the launcher made of it. Only for a typed name:
    one read from a listing or a record is that seat's and no slug's."""
    name = normalize_session(name)
    if " " in name:
        try:
            os.lstat(session_path(name))
        except FileNotFoundError:
            from . import orch
            seat = orch.find(name)      # one made by hand has no file
            return normalize_session(seat["name"]) if seat else orch.session_name(name)
        except (OSError, ValueError):
            pass
    return name


class _RenameChainError(Error):
    """Even fresh pointers can form a loop or exceed the hop limit across a rename."""


def _lookup_session(name, retry):
    name = normalize_session(name)
    first, again = [], []       # the files each walk read, in order
    try:
        return _followed(name, lambda path: first.append(path) or _strict_session_json(path))
    except Error as exc:
        # Damage read from the disk just now stands; in a pass it may be an earlier read's.
        damage = retry is _strict_session_json and not isinstance(exc.__cause__, OSError)
        if damage and not look.passing() and not isinstance(exc, _RenameChainError):
            raise
        known = exc if damage else None
    try:
        with look.aside():      # what it raises is the disk's now, never a pass's earlier read
            return _followed(name, lambda path: again.append(path) or retry(path))
    except Error as exc:
        # A temporary failure where the damage was found proves no repair; a new route does.
        if known and isinstance(exc.__cause__, OSError) and again == first[:len(again)]:
            raise known from None
        raise
    finally:
        del known       # its traceback points back here, keeping the whole caller's pass alive


def resolved_record(name):
    """The record of the seat `name` leads to now, None where it ends at none: what the walk
    following its renames read there, so a reader judging by it never takes a second read, which
    a move or rename meanwhile can make another seat's.  Raises Error where a file on the way
    cannot be read or the chain loops or runs too deep, as nothing then says which seat it is."""
    return _lookup_session(name, _strict_session_json)[1]


def _followed(name, read):
    """(The name a chain of renames from `name` ends at, what its file held), each file read
    once."""
    seen = [name]
    for _ in range(RENAME_HOPS + 1):    # RENAME_HOPS renames, then the name after the last
        data = read(session_path(name))
        if not _rename_pointer(data):
            return name, data
        name = normalize_session(data["renamed"])
        if name in seen:
            raise _RenameChainError(f"{session_path(seen[0])}: the rename chain loops through {' -> '.join(seen)}")
        seen.append(name)
    raise _RenameChainError(f"{session_path(seen[0])}: more than {RENAME_HOPS} renames deep")


def _follow_readable_renames(name):
    return _lookup_session(name, lambda path: _session_file(path, record=False))[0]


def current_session():
    """The session this process runs in, by its current name, or None outside a seat."""
    name = os.environ.get(SESSION_ENV)
    return resolve_session(name) if name else None


INBOX_ENV = "AGENTKIT_INBOX_SESSION"


def inbox():
    """The seat other people's PRs are offered in and merged from (`ak watch`); a test points it
    elsewhere.  One home: the gh shim lets this seat's `gh pr merge` through, and watch asks it."""
    return os.environ.get(INBOX_ENV) or "inbox"


def check_stop_owner(owner):
    """A seat stops only its own work; the owner outside a seat may stop anything."""
    caller = current_session()
    if caller and isinstance(owner, str) and owner:
        owner = resolve_session(owner)
        if owner != caller:
            raise Error(f"owned by seat {owner}; a seat stops only its own runs")


def _check_continue_with(where, table):
    """Refuse a `continue_with` that is not a table of lists of distinct model names, as
    `workers` is refused: what each role continues with once out of usage
    (`watch._continue_with`), which passes over a name the config no longer offers.  No value
    is printed: a huge int has no repr."""
    if not isinstance(table, dict) or any(
            not isinstance(names, list) or any(not isinstance(name, str) for name in names)
            or len(set(names)) != len(names) for names in table.values()):
        raise Error(f"{where} must be a table of lists of distinct model names")


def session_efforts(name, data):
    """Seat `name`'s `efforts` table as `_worded` reads it, or Error if malformed."""
    efforts = _worded(data.get("efforts", {}))
    if not isinstance(efforts, dict) or any(not isinstance(held, dict) or not isinstance(
            held.get("effort"), str) for held in efforts.values()):
        raise Error(f"{session_path(name)}: efforts must give each model its effort")
    return efforts


def _validate_session(cfg, name, data, prune=False):
    if not isinstance(data, dict):
        raise Error(f"{session_path(name)}: expected a JSON object")
    orchestrator = data.get("orchestrator")
    if not isinstance(orchestrator, str):
        raise Error(f"{session_path(name)}: orchestrator must be a model name")
    # A record read back passes over a model the config no longer has, the way `load`
    # passes over one in [defaults]: models are renamed and removed while seats built on
    # them are still open, and the seat goes on with what is left.  The orchestrator's
    # name is kept as recorded -- an open seat is still running it, and picking another
    # moves the seat -- and a group emptied by the passing over takes the first model
    # left, as an emptied default does.  A name still in [models.*] is not removed, so
    # its entry is judged here, and the lists as recorded are judged before any passing
    # over: a record already invalid stays invalid.  A session being saved is checked whole.
    left = offered(cfg) if prune else []
    if not prune or orchestrator in cfg["models"]:
        try:
            model(cfg, orchestrator)
        except Error as exc:
            raise Error(f"{session_path(name)}: {exc}") from None
    groups = {}
    for role in ("workers", "reviewers"):
        if role == "reviewers" and role not in data:
            continue
        listed = data.get(role)
        # empty builders or reviewers are a choice once reviewers is present; legacy records stay non-empty
        empty_ok = "reviewers" in data
        if (not isinstance(listed, list) or not (listed or empty_ok)
                or any(not isinstance(worker, str) for worker in listed)):
            raise Error(f"{session_path(name)}: {role} must be a non-empty list of model names")
        for worker in listed:
            if prune and worker not in cfg["models"]:
                continue
            try:
                model(cfg, worker)
            except Error as exc:
                raise Error(f"{session_path(name)}: {exc}") from None
        if len(set(listed)) != len(listed):
            raise Error(f"{session_path(name)}: {role} contains duplicates")
        groups[role] = listed
    if "continue_with" in data:
        _check_continue_with(f"{session_path(name)}: continue_with", data["continue_with"])
    if prune:
        if left:
            normalized = {"orchestrator": orchestrator, **groups}
            _fall_back(normalized, left)
            groups = {role: normalized[role] for role in groups}
        # judge what is handed back: a fallen-back name was not listed above, and with
        # nothing left a gone name has nowhere to fall back to
        for listed in groups.values():
            for worker in listed:
                try:
                    model(cfg, worker)
                except Error as exc:
                    raise Error(f"{session_path(name)}: {exc}") from None
    efforts = session_efforts(name, data)
    if "efforts" in data:
        data = {**data, "efforts": efforts}
    # the orchestrator's own model may work for it too: nothing here excludes one from the other
    # Whatever else the record carries -- where the seat ran, when, and the conversation the
    # harness kept -- is handed back untouched: only the model fields are this file's to judge.
    record = {**data, "orchestrator": orchestrator, **groups}
    return role_choices.checked(record, session_path(name), None if prune else cfg)


def _preserve_empty_roles(table, stored, touched):
    """Keep raw empty role tables from `stored` for roles `touched` did not name."""
    if not isinstance(stored, dict):
        return table
    kept = {role: {} for role, choices in stored.items()
            if role not in touched and choices == {}}
    return {**kept, **(table or {})} if kept else table


def make_dir(path, mode=0o700):
    """Create `path` and any missing parents with `mode`, leaving existing directories alone."""
    path = Path(path)
    if path.is_dir():
        return
    if path.parent != path and not path.parent.exists():
        make_dir(path.parent, mode)
    try:
        path.mkdir(mode=mode)
    except FileExistsError:
        if not path.is_dir():
            raise
        return
    os.chmod(path, mode)


def replace_config(path, text, mode=0o600):
    """Replace `path` atomically, keeping an existing file's mode or giving a new one `mode`."""
    path = Path(path)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        pass
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(text)
            handle.flush()
            # fchmod after flushing bypasses umask and keeps special mode bits write() would clear.
            os.fchmod(handle.fileno(), mode)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def harness_lock_path(path):
    """The file `harness_lock(path)` locks."""
    state = Path.home() / ".agentkit" / PLACES["STATE"]
    return record_lock_path(state / f"harness-{Path(path).name}")


def harness_lock(path):
    """Keep the lock across config replacements, even with no write access beside the file.
    Follow the same HOME as the harness, including when a seat runs in a temporary home.
    """
    home = Path.home() / ".agentkit"
    state = home / PLACES["STATE"]
    if not os.access(state, os.W_OK | os.X_OK):   # standalone adapters can run before install.sh
        _ensure_dir(home)
        _ensure_dir(state)
    record = state / f"harness-{Path(path).name}"
    lock = record_lock_path(record)
    with suppress(FileExistsError):
        lock.touch(mode=0o600, exist_ok=False)
    # NFS needs a writable handle. Either launch can finish setup even if
    # the creator's umask left the lock with no permissions.
    if not os.access(lock, os.W_OK):
        _check_lock(lock, lock.lstat())
        os.chmod(lock, 0o600, follow_symlinks=False)
    return _record_lock(record)


def record_lock_path(path):
    """The file a seat record's writers lock (`_record_lock`)."""
    return path.with_name(f".{path.stem}.lock")


class RecordBusy(Exception):
    """A nonblocking lock missed. Wait for the writer after dropping other locks."""

    def wait(self):
        with _record_lock(self.args[0]):
            pass


def _check_lock(lock, info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError(f"{lock} must be a regular file with one link")


@contextmanager
def _record_lock(path, *, wait=True):
    """One writer at a time for a record, a seat's or the logins kept: each reads, merges and
    replaces the whole file, and they share the one temporary file beside it.  Always taken
    last, inside any other lock, and held only for that access (the logins' across their asks,
    which take none), so it orders with nothing."""
    # Admission holds the host lock during open too. Never wait for a FIFO reader
    # or take another lock through a link.
    lock = record_lock_path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(lock, flags, 0o600), "ab") as fh:
        _check_lock(lock, os.fstat(fh.fileno()))
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise RecordBusy(path) from None
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@contextmanager
def locked_session_name(name, *, wait=True):
    """Keep the seat's name fixed while matching it to other names. A rename holds both
    records' locks from publishing the new record until the old name points to it."""
    _self.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    while True:
        with _record_lock(session_path(name), wait=wait), look.aside():
            current = resolve_session(name)
            if current == name:
                yield name
                return
        name = current


def _read_marker(path):
    try:
        return read_regular(path, 128)      # bounded opaque token in STATE/seats-moved
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return object()


def _replaces_alias(path, data):
    if path.parent != _self.STATE or not _seat_files("session", [path.name]):
        return False
    try:
        return _rename_pointer(data) or _rename_pointer(_json(path))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        return True     # unreadable before replace: err on the side of marking


def _mark_alias_change(path):
    """Publish an opaque token in seats-moved after a rename pointer changes in STATE."""
    from . import live_sync
    kept, marker = look.once("aliases now", dict) if look.passing() else None, live_sync.seats_moved_path()
    try:
        with _record_lock(marker):
            before = _read_marker(marker)
            _write_json(marker, os.urandom(16).hex(), prepare=False)
            after = _read_marker(marker)
            if kept and "stamp" in kept and kept["stamp"][1] == before and isinstance(after, bytes):
                kept.setdefault("changed", set()).add(os.fspath(path))
                kept["stamp"] = kept["stamp"][0], after
                return
    except OSError:
        pass
    if kept:
        kept.clear()


def _write_json(path, data, prepare=True):
    if prepare:
        ensure_dirs()
    moved = _replaces_alias(path, data)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)
    if moved:
        _mark_alias_change(path)


def new_session(cfg, name, orchestrator, workers, extra=None):
    """The record a newly created session is saved as: the models selected for it, and where it
    runs.

    `extra` is what the seat is besides its models -- its directory, the moment it was created,
    the harness conversation it holds -- because a record has to say enough to open the seat
    again once tmux is no longer holding it. New seats take `cfg`'s [defaults] reviewers,
    continuation settings and worker choices. Loading an older record never adds them.
    """
    defaults = cfg.get("defaults", {})
    taken = {key: defaults[key] for key in ("reviewers", "continue_with")
             if defaults.get(key) is not None}
    data = {"orchestrator": orchestrator, "workers": workers, **taken, **(extra or {})}
    selection = _validate_session(cfg, name, copy.deepcopy(data))
    role_choices.inherit(cfg, selection, data.get(role_choices.FIELD, ()))
    return own_efforts(cfg["models"], name, selection)


def save_session(cfg, name, orchestrator, workers, extra=None):
    """Atomically record a newly created session as `new_session` makes its record."""
    selection = new_session(cfg, name, orchestrator, workers, extra)
    ensure_dirs()
    with _record_lock(session_path(name)):
        _write_json(session_path(name), selection, prepare=False)
    return selection


def discard_session(name, created):
    """Remove `name`'s record only while it is still the one saved at `created`: a launch that
    failed takes back its own record, never one another launch saved under the name since."""
    path = session_path(name)
    if not path.parent.is_dir():
        return
    with _record_lock(path):
        try:
            data = _read_json(path)
        except Error:
            return      # unreadable is not known to be its own
        if isinstance(data, dict) and data.get("created") == created:
            path.unlink(missing_ok=True)


def remember_defaults(record):
    """[defaults]' marks as `record` has them: what the next `n` starts from, and the one write of
    them (save).  The file is read again first, under the config lock, so nothing else changed
    in it since is written back over, and one holding them already is not written; a failed
    write keeps it as it was and says why, else ""."""
    defaults = {key: record[key] for key in _DEFAULTS_ORDER if key in record}

    def meant(table):
        marks = {key: table[key] for key in _DEFAULTS_ORDER if key in table}
        if marks.get("workers"):
            marks["reviewers"] = role_choices.reviewers(marks)
        return marks
    try:
        with _config_lock():
            current = (_read_toml(HOME / CONFIG_NAME) or {}).get("defaults")
            if isinstance(current, dict) and meant(current) == meant(defaults):
                return ""
            save(load(), defaults)
    except (Error, OSError) as exc:
        return str(exc)     # a seat is made all the same
    return ""


def _same_json(left, right):
    """Equal as JSON values, without Python equating bools with 0 and 1."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def update_session(name, change=None, /, *, wait=True, **fields):
    """Merge fields into an existing session record, or those `change` makes of it as it stands
    under its lock; a session with no record is left alone.  Without `wait`, raises `RecordBusy`
    when another writer holds that lock.

    A seat somebody made by hand (`tmux new`) has no record and gets none here: it is listed
    from tmux, not from this directory, and inventing a file for it would only claim to know
    things -- which models, which conversation -- that nobody ever chose.  A field given as
    None is removed rather than written, except for repo: null records a deliberate lack of
    project, so old-record inference does not run again.
    """
    path = session_path(name)
    if not path.parent.is_dir():
        return None
    # read and written under the record's lock: a concurrent writer of other fields
    # never writes back the record as it was before this one
    with _record_lock(path, wait=wait):
        data = _read_json(path)
        if not isinstance(data, dict) or "renamed" in data:
            return None
        if change:      # of its efforts as a read takes them, as change_efforts changes them
            record = copy.deepcopy(data)   # an in-place edit must not change its own comparison
            if "efforts" in record:
                record["efforts"] = _worded(record["efforts"])
            fields = change(record)
        previous = copy.deepcopy(data)
        for key, value in fields.items():
            if value is None and key != "repo":
                data.pop(key, None)
            else:
                data[key] = value
        cfg, field = None, role_choices.FIELD
        if field in fields and field in data:
            cfg = load()
            submitted, stored = fields[field], previous.get(field)
            if isinstance(submitted, dict) and field in previous:
                if not isinstance(stored, dict):
                    raise Error(f"{path}.{field} must be a table of roles")
                data[field] = {**stored, **submitted}
            marks = _validate_session(
                cfg, name, {k: v for k, v in data.items() if k != field}, prune=True)
            data = role_choices.checked(data, path, cfg, marks=marks, previous=previous,
                                        explicit=submitted if isinstance(submitted, dict) else ())
            if isinstance(submitted, dict):
                if merged := _preserve_empty_roles(data.get(field), stored, submitted):
                    data[field] = merged
        if _same_json(data, previous):
            return data
        if fields.keys() & {"orchestrator", "workers", "reviewers"}:
            try:        # a model the seat takes on runs at its entry's efforts as of now
                data = own_efforts((cfg or load())["models"], name, data)
            except Error:
                pass
        # The record's directory already exists. In particular, project inference while
        # listing seats must not prepare or change metadata on run/worktree directories.
        _write_json(path, data, prepare=False)
    return data


def change_efforts(name, change):
    """Seat `name`'s `efforts` as `change` makes them of its record as it stands, read, changed
    and written under the record's lock, so no other writer's step is lost or undone: the
    record as written, or None for a seat with no record."""
    path = session_path(name)
    with _record_lock(path):
        data = _read_json(path)
        if not isinstance(data, dict) or "renamed" in data:
            return None
        if "efforts" in data:
            data["efforts"] = _worded(data["efforts"])
        efforts = change(data)
        if not _same_json(efforts, data.get("efforts")):
            data["efforts"] = efforts
            _write_json(path, data, prepare=False)
    return data


def change_session(name, change):
    """Seat `name`'s record as `change` makes it of the record and the config as they stand, the
    record as load_session reads it: read, changed and written under the record's lock, so no
    other window's step on either since is lost or undone, and a model the config no longer has
    falls back in the file as it does in a read.  `change` raises Error to leave the record as
    it was; a model it takes on runs at its entry's efforts as of now (own_efforts).  The record
    as written, or None for a seat with no record."""
    with locked_session_name(name) as name:
        path = session_path(name)
        data = _read_json(path)
        if not isinstance(data, dict) or "renamed" in data:
            return None
        cfg, field = load(), role_choices.FIELD
        record = _as_read(cfg, name, copy.deepcopy(data))
        returned = change(copy.deepcopy(record), cfg)
        raw_table = returned.get(field) if isinstance(returned, dict) else None
        changed = own_efforts(cfg["models"], name, returned)
        changed = role_choices.checked(changed, path, cfg, previous=data, prior_record=record)
        if _same_json(changed, record):
            return changed
        whole = any(not _same_json(changed.get(k), record.get(k)) or (k in changed) != (k in record)
                    for k in ("orchestrator", "workers", "reviewers"))
        # The file goes on naming a model the config no longer has until its lists are written.
        gone = {k: [name for name in data[k] if name not in cfg["models"]]
                for k in ("workers", "reviewers") if k in data}
        named = lambda one: {**one, **{k: [*one[k], *names] for k, names in gone.items()}}
        from . import current_roles     # here, not at the top: it imports this module
        noted = current_roles.noted(cfg, named(record), changed if whole else named(changed))
        if current_roles.GIVEN in noted:
            changed = {**changed, current_roles.GIVEN: noted[current_roles.GIVEN]}
        if whole:
            written = changed
            if field in data and _same_json(changed.get(field), record.get(field)):
                written = {**changed, field: data[field]}
        else:
            # Non-membership edits validate over effective marks without persisting
            # temporary fallbacks or erasing raw empty tables on unrelated roles.
            written = dict(data)
            for key in (record.keys() | changed.keys()) - {field}:
                if not _same_json(changed.get(key), record.get(key)) or (key in changed) != (key in record):
                    if key in changed:
                        written[key] = changed[key]
                    else:
                        written.pop(key, None)
            if not _same_json(changed.get(field), record.get(field)):
                touched = raw_table if isinstance(raw_table, dict) else ()
                if table := _preserve_empty_roles(changed.get(field), data.get(field), touched):
                    written[field] = table
                else:
                    written.pop(field, None)
        if not _same_json(written, data):
            _write_json(path, written, prepare=False)
    return changed


def seat_first(record):
    """Read the mark from the record that resolved the seat so a rename cannot split the two."""
    return (record or {}).get("seat_first") is True


def seat_paused(record):
    """Whether the owner paused the seat, read from its record as `seat_first` is."""
    return (record or {}).get("seat_paused") is True


def seat_paused_at(record):
    """When `seat_paused` last changed on this record, or None when absent or invalid."""
    at = record.get("seat_paused_at") if isinstance(record, dict) else None
    try:
        return at if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) and at > 0 else None
    except OverflowError:
        return None


def seat_played(record):
    """The last Play on this record, if its stamp still belongs to the current mark."""
    line = record.get("seat_played") if isinstance(record, dict) else None
    if not isinstance(line, str) or seat_paused(record):
        return None
    stamp = pair_clock.read(line)
    if stamp and stamp.wall == seat_paused_at(record) and stamp.since >= 0:
        return stamp
    return None


def marks(name):
    """What the owner marked that seat, by the record its renames lead to now: one renamed since
    its name was resolved is still paused.  A record that cannot be read says nothing of a mark.
    Read anew in a pass too: one begun before the owner pressed takes nothing back."""
    try:
        with look.aside():
            record = resolved_record(name)
    except Error:
        record = None
    return {"paused": seat_paused(record), "first": seat_first(record)}


def paused(name):
    return marks(name)["paused"]


def set_seat_first(name, first):
    return _mark_seat(name, "seat_first", first)


def set_seat_paused(name, paused):
    return _mark_seat(name, "seat_paused", paused, transition=_pause_changed)


def _pause_changed(record, paused):
    record.pop("seat_played", None)
    if not paused:
        # Two Plays can share a wall time. Only the display needs their order within a boot.
        from . import gitcall, record as run_record
        try:
            stamp = pair_clock.now()
            if stamp.boot.strip() and 0 < stamp.wall < math.inf and 0 <= stamp.since < math.inf:
                record["seat_played"] = stamp.line()
                record["seat_paused_at"] = stamp.wall
                return
        except (run_record.StopRequested, gitcall.Stopped):
            raise
        except Exception:
            pass
    record["seat_paused_at"] = time.time()


def _mark_seat(name, mark, on, *, transition=None):
    def change(record, cfg):
        want = bool(on)
        if transition and want != (record.get(mark) is True):
            transition(record, want)
        if want:
            record[mark] = True
        else:
            record.pop(mark, None)
        return record
    return change_session(name, change)


def own_efforts(models, name, data):
    """Seat `name`'s record `data` holding the efforts of each model it runs: one it holds none
    for takes its entry's in `models`, the defaults, once -- at the seat's creation, a model
    added to it, or before the entries change (save), a read holding them for itself alone --
    so an entry changed since moves no seat.  The weekly audit's seat, whose models are
    [audit]'s, goes on with the entries'."""
    from . import audit     # here, not at the top: audit imports this module
    held = data.get("efforts") or {}
    runs = [data.get("orchestrator"), *(data.get("workers") or ()), *(data.get("reviewers") or ())]
    taken = {model: efforts_of(models[model]) for model in runs if isinstance(model, str)
             and isinstance(models.get(model), dict) and model not in held}
    if not taken:
        return data
    try:
        audit_name = _follow_readable_renames(audit.NAME)
    except Error:       # a broken rename chain cannot disqualify other seats
        audit_name = audit.NAME
    if normalize_session(name) == audit_name:
        return data
    return {**data, "efforts": {**held, **taken}}


def keep_efforts(cfg, name):
    """own_efforts of `cfg` for seat `name`'s record as it stands, read as load_session reads
    it (a fallen-back worker's too), under its lock (change_efforts), or where a rename moved it
    while that lock was waited for."""
    def kept(data):
        try:
            return _as_read(cfg, name, data).get("efforts")
        except Error:
            return data.get("efforts")      # a record that will not read is left as it is
    if change_efforts(name, kept) is None:
        with look.aside():      # the pointer on the disk now, never a pass's read of the record
            moved = resolve_session(name)
        if moved != name:
            keep_efforts(cfg, moved)


def _session_file(path, record, read=_session_json):
    """What a session file holds where it is a record (`record`) or else a rename pointer, None
    for no file, the other kind or neither; shared (`_session_json`): only read."""
    try:
        data = read(path)
    except Error:
        return None
    return data if isinstance(data, dict) and ("renamed" not in data) == record else None


def _all_session_files():
    """((name, record) list, (name, pointer) list) for every readable session file, read once in a
    pass (`look`)."""
    def read():
        records, pointers = [], []
        for name, path in seat_files("session"):
            try:
                data = _session_json(path)
            except Error:
                continue
            if isinstance(data, dict):
                (pointers if "renamed" in data else records).append((name, data))
        return records, pointers
    return look.once("session files all", read)


def _session_files(record):
    """(name, contents) for every session file that is a record (`record`) or a rename pointer,
    listed once in a pass (`look`)."""
    return _all_session_files()[0 if record else 1]


def session_records():
    """{name: record} for every session file that is a record rather than a rename pointer.  The
    dict is its caller's to change; each record is every reader's (`_session_json`), so only read.
    In a pass they are as its first ask found them: a write in it, as `orch.records`'
    `update_session`, shows by the next pass."""
    return dict(_session_files(record=True))


def every_session_record():
    """`session_records()` for a reader that must miss none: raises Error where the folder of
    them cannot be read, or a session file there is neither a record nor the pointer
    `rename_session` writes, rather than passing over it."""
    try:
        names = parsed.read(_self.STATE, os.listdir)
    except FileNotFoundError:
        return {}               # no state yet, so no seat
    except OSError as exc:
        raise Error(f"cannot list {_self.STATE}: {exc}")
    return {name: data for name, path in seat_files("session", map(Path, names))
            if (data := _strict_session_json(path)) is not None and "renamed" not in data}


def session_record(name, *, read=_session_json):
    """`session_records().get(name)`, read from that seat's file alone."""
    try:
        path = session_path(name)
    except Error:
        return None             # a name no session file has
    return _session_file(path, record=True, read=read)


def session_aliases():
    """{old name: where it leads} for the pointers `ak orch rename` left behind.

    An alias is not a free name while it leads anywhere: the orchestrator renamed under it still
    carries the old name in $AGENTKIT_SESSION and hands it to every `ak` it runs, so a new seat
    taking that name would take those calls with it.  A chain that cannot be resolved leads
    to itself here, which is the caller's cue that it is no name to hand out either.  In a pass,
    they are as its first ask on this thread found them (`look`), so only read.
    """
    def follow():
        records, pointers = _all_session_files()
        # Only reuse the pass's snapshot inside look.one_look(); outside a pass, re-walk disk so a
        # concurrent rename during the scan cannot leave a pointer resolving to its old target.
        direct = ({name for name, _ in records
                   if normalize_session(name) == name and name not in ("", ".", "..")}
                  if look.passing() else ())
        found = {}
        for name, data in pointers:
            if (direct and normalize_session(name) == name and _rename_pointer(data)
                    and (target := normalize_session(data["renamed"])) in direct):
                found[name] = target
                continue
            try:
                found[name], _ = followed_session(name)
            except Error:
                found[name] = name
        return found
    return look.once("session aliases", follow)


def destination(name):
    """Where the session file named `name` leads in this pass; None if unknown."""
    try:
        return _lookup_session(name, _strict_session_json)[0]
    except Error:
        return None


def aliases_of(name):
    """The old names whose session files lead to seat `name` on the disk now, whatever this thread's
    pass read: relisted only when STATE or the alias marker changed or this pass wrote a pointer,
    reusing unchanged unlinked files while the marker matches; unlisted, its last aliases stand."""
    from . import live_sync
    kept = look.once("aliases now", dict)
    try:
        info = os.stat(_self.STATE)
        stamp = (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns), _read_marker(live_sync.seats_moved_path())
        if stamp != kept.get("stamp") or kept.get("changed"):
            with os.scandir(_self.STATE) as it:
                seen = {entry.name: entry for entry in it}
                entries = tuple((each, path, seen[path.name].inode(), seen[path.name].is_symlink())
                                for each, path in _seat_files("session", seen))
            found = {}
            if "stamp" in kept and stamp[1] == kept["stamp"][1]:
                plain = {(os.fspath(p), ino) for _, p, ino, lnk in kept.get("entries", ()) if not lnk}
                same = {os.fspath(p) for _, p, ino, lnk in entries
                        if not lnk and (os.fspath(p), ino) in plain} - kept.get("changed", set())
                found = {key: was for key, was in kept.get("found", {}).items() if key[1] in same}
            with look.aside(), look.one_look(found):
                aliases = {each: destination(each) for each, path, _, linked in entries
                           if linked or _session_file(path, record=True) is None}
            kept.update(stamp=stamp, entries=entries, found=found, aliases=aliases,
                        linked=any(linked for *_, linked in entries), changed=set())
    except OSError:     # a pointer no chain resolves leads to itself in the pass's own aliases
        kept.setdefault("aliases", {old: None if now == old else now for old, now in session_aliases().items()})
    aliases = kept["aliases"]
    targets = {name, None, aliases.get(name)}
    with look.aside():
        aliases.update({old: destination(old) for old, now in aliases.items()
                        if kept.get("linked") or now in targets})
    return [old for old, now in aliases.items() if old != name and now == name]


def load_session(cfg, name, required=True):
    """Read a session selection, following renames; optionally tolerate no file.

    A model the config no longer has is passed over in what comes back
    (_validate_session), so a seat whose models changed under it still reads; the file
    itself is left as it was, each model read here at the efforts it holds or else its entry's
    (own_efforts): a dry run or a tick's read writes nothing.
    """
    name, data = followed_session(name)
    if data is None:
        if not required:
            return None
        raise Error(f"{session_path(name)} does not exist")
    return _as_read(cfg, name, copy.deepcopy(data))


def _as_read(cfg, name, data):
    """Seat `name`'s record `data` as load_session reads it over `cfg`."""
    return own_efforts(cfg["models"], name, _validate_session(cfg, name, data, prune=True))


def session_selections(cfg, records):
    """Read the listed records without reopening a name another seat may have taken."""
    selections = {}
    for name, record in records.items():
        try:
            selections[name] = _as_read(cfg, name, record)
        except Error:
            selections[name] = None
    return selections


def _redirect_aliases(old, new, *, min_hops=1):
    """Point every alias leading to old straight at new, even across a chain too deep
    for a normal lookup."""
    with look.aside():
        pointers = {name: normalize_session(data["renamed"])
                    for name, data in _session_files(record=False) if _rename_pointer(data)}
    for name, leads in pointers.items():
        if leads == new:
            continue
        seen, step = {name}, leads
        while step != old and step in pointers and step not in seen:
            seen.add(step)
            step = pointers[step]
        if step != old or len(seen) < min_hops:
            continue
        with _record_lock(session_path(name)):
            try:
                pointer = _read_json(session_path(name))
            except Error:
                continue
            if _rename_pointer(pointer) and normalize_session(pointer["renamed"]) == leads:
                _write_json(session_path(name), {"renamed": new}, prepare=False)


def rename_session(old, new, *, publish=None):
    """Move the selection and publish the new name once both names resolve to it."""
    target, _ = followed_session(new)
    if target not in (old, new):
        raise Error(f"{new!r} points at another session; pick a name that is not a rename")
    ensure_dirs()
    # Only chains at the limit need shortening before adding a hop. Move every
    # shorter alias just once, straight to the new name after publication.
    _redirect_aliases(old, old, min_hops=RENAME_HOPS)
    # under both records' locks: a field written to the old one meanwhile moves with it, and who
    # waits for either finds the seat's files moved too (`turn_end.asked_as`)
    with _record_lock(session_path(old)), _record_lock(session_path(new)), look.aside():
        selection = _strict_session_json(session_path(old))
        if target == new:
            from . import plan
            plan.forget(new)    # a free name may still have the previous seat's plan
        if selection is not None and "renamed" not in selection:
            _write_json(session_path(new), selection, prepare=False)
        elif target == old:
            # A legacy seat has no selection to overwrite its former pointer with.
            session_path(new).unlink(missing_ok=True)
        _write_json(session_path(old), {"renamed": new}, prepare=False)
        _move_seat_files(old, new, target == old)
    if publish:
        publish()
    _redirect_aliases(old, new)


def _move_seat_files(old, new, back):
    # The running orchestrator keeps reading the rulebook it was started on, its hooks keep the
    # turn's latch and its ssh shim the turn's live reach under the name it was started with,
    # and a pane still starting reads the launch file it was given.  Back to a name it had, what the
    # seat wrote under it since is kept rather than moved over: a seat renamed still writes its
    # plan under the name it was launched with, and `plan.path` reads the plan under every name
    # the seat had, the newest one winning.  The verification lock always moves: the one held is
    # the one the seat's name reaches (`plan.verifying`), and one under the old name is a
    # contender's that resolved that name before the last move and opened it after: none keeps it.
    for kind in SEAT_FILES.keys() - {"session", "rulebook", "stop", "live", "launch"}:
        was, now = seat_file(kind, old), seat_file(kind, new)
        if kind == "handover" and was.exists():
            # the rulebook it runs on names it under the old name, and a move only adds to it:
            # a copy keeps that one readable, the newest whole under the new name
            copied = now.with_name(f"{now.name}.{os.getpid()}.tmp")
            copied.write_bytes(was.read_bytes())
            copied.replace(now)
        elif was.exists() and (kind == "verify" or not (back and now.exists())):
            was.replace(now)


def active_session(cfg):
    """The active session selection, or None outside an orchestrator's environment."""
    name = current_session()
    if not name:
        return None
    selection = load_session(cfg, name, required=False)
    return {"name": name, **selection} if selection else None


@contextmanager
def open_regular(path, *, nofollow=False):
    """Open a regular file without waiting, so a named pipe there holds up no reader."""
    # Open directly with os.open: open(..., opener=...) audits the path before opener adds O_NONBLOCK.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (os.O_NOFOLLOW if nofollow else 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is no regular file")
        os.set_blocking(fd, True)
        file = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with file:
        yield file


def read_regular(path, most=-1):
    """The bytes of the regular file at `path`, `most` of them at most; OSError for anything else."""
    with open_regular(path) as file:
        return file.read(most)


def read_regular_stat(path):
    """(stat_result, bytes) of a regular file in one non-blocking open, or None where gone or
    not regular: avoids rebuilding Paths or going through Python's buffered opener in hot loops."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        data = os.read(fd, info.st_size + 1)
        if len(data) > info.st_size:
            chunks = [data]
            while chunk := os.read(fd, 65536):
                chunks.append(chunk)
            data = b"".join(chunks)
        return info, data
    except OSError:
        return None
    finally:
        os.close(fd)


def server_alias():
    """The ssh alias of the server, which install.sh records on a client and nowhere else."""
    try:
        # decoded as an argument is, so any alias reads, whatever the locale, and reaches ssh as
        # the bytes install.sh wrote
        return os.fsdecode(read_regular(_self.STATE / "server")).strip() or None
    except OSError:
        return None


def live_host():
    """The ssh alias of the live product host a seat must not write to by hand, from `live_host` in
    config.toml, or None when the owner has set none.  The deploy host is each owner's own -- ak ships
    with no alias for it, so it guards none until the owner names theirs; this is not `server_alias`
    (the ak coordination server), and a file reaches the live host through the repo, never a seat's
    scp/rsync/sftp."""
    try:
        alias = (_read_toml(HOME / CONFIG_NAME) or {}).get("live_host")
    except Error:
        return None
    return alias or None


def suite_helper(cfg=None):
    """The ssh alias of the machine that runs suite pieces beside this one (agentkit/helper.py),
    from `suite_helper` in config.toml or `cfg`, or None when the owner has named none."""
    try:
        alias = ((_read_toml(HOME / CONFIG_NAME) or {}) if cfg is None else cfg).get("suite_helper")
    except Error:
        return None
    return alias if isinstance(alias, str) and alias else None


def selection(cfg, seat=None):
    """The record a pick's marks come from: `seat`'s, else the seat this runs in, else
    [defaults] as a run binds them (run_defaults)."""
    return ((load_session(cfg, seat, required=False) if seat else active_session(cfg))
            or run_defaults(cfg))


def run_defaults(cfg):
    """[defaults] as a run outside any seat binds them: an empty `reviewers` there is new
    seats' alone (`menu.born`), so such a run reads them as load does where none is
    written -- its builders review, the first model building where they name none.  A config
    with no [defaults] reads as one naming nothing."""
    defaults = cfg.get("defaults") or {}
    if defaults.get("reviewers") != []:
        return defaults
    unwritten = {key: value for key, value in defaults.items() if key != "reviewers"}
    _fall_back(unwritten, offered(cfg))
    return unwritten


def workers(cfg):
    """The session's selection, else the default workers."""
    return list(selection(cfg)["workers"])


def reviewers(cfg, seat=None):
    """The reviewers `seat` marks, else the seat this runs in, else [defaults]'s.  An omitted
    reviewer selection uses that same record's workers, never another seat's."""
    return list(role_choices.names(selection(cfg, seat), "reviewer"))


def audit(cfg):
    """The weekly audit's setting, `[audit]` in config.toml: whether it runs (`on`, false until
    written true) and the models its seat takes, `orchestrator`, `workers` and `reviewers`,
    each `[defaults]`'s where the table leaves it out.  A name no `[models.*]` entry offers,
    or an empty reviewer list, is an Error naming it, so its page and the tick say the same
    thing."""
    table = cfg.get("audit", {})
    if not isinstance(table, dict):
        raise Error(f"~/.agentkit/{CONFIG_NAME}: [audit] must be a table")
    defaults = cfg["defaults"]
    # Owner, 10 Nov 2026: "Remove the weekly audit feature for now. Dont delete it, but remove
    # it."  Off where config.toml says nothing; `on = true` brings it back as it was.
    on = table.get("on", False)
    if not isinstance(on, bool):
        raise Error(f"~/.agentkit/{CONFIG_NAME}: [audit].on must be true or false (got {on!r})")
    setting = {"on": on, "orchestrator": table.get("orchestrator", defaults["orchestrator"]),
               "workers": table.get("workers", defaults["workers"]),
               "reviewers": table.get("reviewers", role_choices.reviewers(defaults))}
    for role in ("workers", "reviewers"):
        names = setting[role]
        if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
            raise Error(f"~/.agentkit/{CONFIG_NAME}: [audit].{role} must list model names "
                        f"(got {names!r})")
        setting[role] = list(names)
    if not isinstance(setting["orchestrator"], str):
        raise Error(f"~/.agentkit/{CONFIG_NAME}: [audit].orchestrator must be a model name "
                    f"(got {setting['orchestrator']!r})")
    if not setting["reviewers"]:
        raise Error(f"~/.agentkit/{CONFIG_NAME}: [audit].reviewers must name a model")
    for name in (setting["orchestrator"], *setting["workers"], *setting["reviewers"]):
        model(cfg, name)
    return setting


def role_groups(cfg, workers=None, reviewers=None):
    """Bind unbound picks only for explicit reviewers; preserve absence for legacy overrides."""
    if workers is None:
        marks = selection(cfg)
        if "reviewers" in marks:
            workers = marks["workers"]
            if reviewers is None:
                reviewers = marks["reviewers"]
    return workers, reviewers


def pair_marks(cfg, workers=None, reviewers=None):
    """The builders and the reviewers a pick of both roles reads: those given, the rest from one
    read of the seat's selection, else [defaults]'s, so a seat's marks changing meanwhile pair
    no two selections.  Reviewers none gives are the builders, as `reviewers` reads them."""
    if workers is None:
        marks = selection(cfg)
        workers = marks["workers"]
        reviewers = marks.get("reviewers") if reviewers is None else reviewers
    return list(workers), list(role_choices.review_group(workers, reviewers))


def adapter(harness, code=None):
    """adapters/<harness>.sh, the script that runs one harness: the adapter contract.

    A harness is that script, adapters/<harness>.toml beside it (`manifest`), a `[models.<name>]`
    naming it and its `[providers.<name>]`; Python it needs goes in agentkit/harness/<harness>.py.
    tests/fixtures/adapters/echo.sh and echo.toml are a working pair, and $AGENTKIT_ADAPTER_DIR
    names another directory of adapters, which is how the offline suites run with no model.

    It has three duties: hand the worker the prompt as written, let it close its turn with
    `ak hand-in done`, and return `final.md` and a `session_id` a second turn resumes; ak ends
    whatever a turn leaves running.  `ak contract [harness]` proves them on each harness installed
    with a login, at the model and effort its `[check]` names.
    The verbs:

    run <model> <effort> <workspace> <prompt> <out> [<session>]
        one headless turn; the prompt goes from its file or stdin, never as one argument, which
        Linux caps at 128 KiB; writes final.md (the turn's last message), session_id,
        stderr.log and events.jsonl.
    interactive <model> <effort> [<session> [new]]
        the seat's command line, with the harness's own bypass flag.  It hands the harness the
        rulebook $AGENTKIT_RULEBOOK names, else the file `python3 tools/rulebook.py
        "$AGENTKIT_SESSION"` writes and prints, adding no instructions of its own, so an
        orchestrator behaves one way whatever runs it; anything else it writes goes beside that
        file.  With `[launch] first_prompt = true` it puts a non-empty $AGENTKIT_FIRST_PROMPT
        on that line as one single-quoted word, for a new conversation and a resumed one alike.
        $AGENTKIT_REMOTE_CONTROL `off` starts it without the harness's Remote Control, where
        it has one.
    usage
        one JSON object of meters, `error` set rather than a non-zero exit, and `credits`, the
        bought credits left where the provider has them, in `currency` where they are money.
        Under `[usage] reset` it may count the resets held in `resets`, by kind in
        `reset_kinds` (`{"kind", "left", "usable"}` each), and then no `reset-status` is asked.
    auth [seat]
        one line and never a network call: exit 0 with a token, ending `; logged in as <who>`
        where it can tell, or 1 with why not.
    models
        an `id<TAB>label<TAB>efforts` line per model, efforts strongest last, `none` for one
        that runs at no effort, empty where the harness does not say; `[catalog]` answers for
        a harness that lists none of its own, and one whose listing fails exits 1.
    hooks / install / login [again] / logout
        install its lifecycle hooks idempotently; install it and log in on a fresh box, `again`
        signing in afresh over a login that still stands; sign that login out on this machine,
        0 at once where it holds none, touching no other login nor a store they share.
    forget
        a harness that keeps more than one login: every file of $AGENTKIT_ACCOUNT's own removed,
        a link among them but never what it leads to; the usual login refused.
    login-end
        one JSON object: `email`, and `ends`, the epoch second the login stops serving, or null.
    lend <home> [own]
        a copy of that login where a turn run with HOME=<home> reads it, holding nothing whose
        use renews the login (`tools/lend.py` places it); prints the epoch second it stops
        authenticating, nothing where it never does, or exits 1 with why there is none.  With
        `own` and $AGENTKIT_ACCOUNT naming an account, that turn is one naming the account too,
        so the adapter's own handling of it applies; otherwise one naming none.
    providers
        a harness that runs any provider it can log in to: an `id<TAB>name<TAB>mode` line each,
        those it can run first with `subscription` or `payg`, the rest with no mode.
    reset-status / reset [kind]
        optional, where the provider hands out usage-limit resets: `reset-status` counts them
        in `available`; `reset` spends one, of the kind `usage` names where it names kinds,
        `code` `reset` only where one went, with the resets left in `available` and what it
        read back after: every meter in `meters` and the count by kind in `reset_kinds`, as
        `usage` says them, or the week alone in `weekly_used` and `resets_at`.

    `usage`, `auth`, `login` and `lend` are told the providers they answer for in
    $AGENTKIT_PROVIDER, space-separated; a harness that runs one provider may ignore it.  Each
    manifest table is explained at the code that reads it.
    """
    path = adapter_path(harness, code)
    if not path.exists():
        raise Error(f"no adapter for harness {harness!r}: {path} does not exist")
    if not os.access(path, os.X_OK):
        raise Error(f"adapter {path} is not executable; chmod +x it")
    return path


def adapter_path(harness, code=None):
    """Where `adapter` looks for that harness's script, there or not: in the checkout `code`, this
    one unless given, where no adapter directory is named."""
    folder = os.environ.get(ADAPTER_DIR_ENV) or (code or REPO) / "adapters"
    return Path(folder).expanduser() / f"{harness}.sh"


def run_adapter(argv, timeout, env=None):
    """`subprocess.run` of one adapter call, its output captured as text and its stdin empty,
    except that the call runs in a process group of its own, in ak's session, and that past
    `timeout`, or on anything else that ends the wait, `_end` kills what it runs."""
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, process_group=0, encoding="utf-8",
                          errors="replace") as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except BaseException:
            _end(proc.pid)
            raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _end(pid):
    """KILL that adapter call, every process below it still in ak's session and each group one
    of those leads -- `timeout` makes one for itself, and a CLI under it may catch TERM --
    then wait up to a second for them to go.

    No process below the call leads ak's own group, which the menu shares with its terminal, so
    no group kill reaches it; one below the call that joined it is killed on its own.  A process
    in a session of its own is never killed: that is a harness's own service, which an adapter
    call starts on purpose, and everything below it is in that session too.  What has left the
    call's tree and its groups by now is the leftover sweep's.
    """
    parents, below = host.parents(), {}
    for child, parent in parents.items():
        below.setdefault(parent, []).append(child)
    tree, stack = [], [pid]
    while stack:
        if (current := stack.pop()) not in tree:
            tree.append(current)
            stack.extend(below.get(current, ()))
    ours = [member for member in tree if _session(member) == os.getsid(0)]
    groups = {member for member in ours if _group(member) == member}
    for kill, targets in ((os.killpg, groups), (os.kill, ours)):
        for target in targets:
            try:
                kill(target, signal.SIGKILL)
            except OSError:
                pass
    killed = {*ours, *(other for other in parents if _group(other) in groups)}
    deadline = time.monotonic() + 1
    while killed & host.parents().keys() and time.monotonic() < deadline:
        time.sleep(.01)


def _session(pid):
    try:
        return os.getsid(pid)
    except OSError:
        return None   # gone


def _group(pid):
    try:
        return os.getpgid(pid)
    except OSError:
        return None   # gone


_MANIFESTS = {}


def manifest(harness, code=None):
    """adapters/<harness>.toml: everything agentkit knows about that harness's screen.

    Beside the adapter script, and read the same way -- $AGENTKIT_ADAPTER_DIR first, then
    `code` (this checkout unless given) -- except that a directory of fake adapters replaces
    the model calls, not the screen knowledge, so a missing file there falls back to that
    checkout's own.  A harness with no manifest reads as an empty one: nothing is recognised
    on its screen, and nothing is typed into it.
    Cached by path and mtime, because it is read on every menu draw and every watch tick, and
    asked for once in a pass (`look`), since a draw asks for every model's name.
    """
    if not isinstance(harness, str) or not HARNESS.fullmatch(harness):
        return {}
    return look.once(("manifest", harness, code), lambda: _manifest(harness, code))


def _manifest(harness, code=None):
    override = os.environ.get(ADAPTER_DIR_ENV)
    base = (code or REPO) / "adapters"
    roots = [Path(override).expanduser(), base] if override else [base]
    for root in roots:
        path = root / f"{harness}.toml"
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            continue
        cached = _MANIFESTS.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        data = _read_toml(path)
        if data is None:    # gone since its stat: missing, as above, and nothing cached
            continue
        _MANIFESTS[path] = (stamp, data)
        return data
    return {}


def seat_env_names():
    """The variables a launch sets for its seat alone, as the adapter manifests declare them.

    `[launch] seat_env` in adapters/<h>.toml names what a harness is told when its seat opens
    and what nothing that seat starts may be told -- where this seat's rulebook is, say.  A
    worker, a done-when command, or a second harness started from that seat would otherwise be
    working to the orchestrator's rules instead of its own role's.  The names come from the
    manifests because nothing here knows one harness from another, let alone what it calls its
    own variables; the manifests themselves are cached by mtime.
    """
    names = set()
    for harness, data in manifests():
        block = data.get("launch")
        if isinstance(block, dict):
            try:
                names.update(n for n in block.get("seat_env") or [] if isinstance(n, str))
            except TypeError:   # a number or a date: no names to read, refused as bad TOML is
                raise Error(f"adapter {harness}: [launch] seat_env must list variable names") from None
    return names


def state_env_names():
    """State roots declared by any adapter follow the caller into a seat."""
    names = set()
    for _, data in manifests():
        block = data.get("worker") or {}
        for field in ("state", "logins"):
            for path in block.get(field) or []:
                found = re.match(r"^\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))", path)
                if found:
                    names.add(found[1] or found[2])
    return names


def shown_manifest(harness):
    """`manifest` as a name on a screen reads it: one that will not read is an empty one."""
    try:
        return manifest(harness)
    except Error:
        return {}


def _manifest_stems(root):
    return tuple(Path(name).stem for name in sorted(os.listdir(root)) if name.endswith(".toml"))


def manifests(shown=False):
    """Every adapter manifest, as (harness, manifest), from the same places `manifest` reads,
    each as `shown_manifest` gives it where `shown`."""
    override = os.environ.get(ADAPTER_DIR_ENV)
    roots = [Path(override).expanduser(), REPO / "adapters"] if override else [REPO / "adapters"]
    for root in roots:
        try:
            stems = parsed.read(root, _manifest_stems)
        except OSError:
            continue
        for stem in stems:
            yield stem, (shown_manifest if shown else manifest)(stem)


def harness_name(harness):
    """What a screen calls that harness: its manifest's `name`, else its id."""
    name = shown_manifest(harness).get("name")
    return name if isinstance(name, str) and name else harness


def instruction_ceiling():
    """The most of a project's AGENTS.md every harness reads on its own, and whose limit it is.

    `[instructions] read_limit` in adapters/<h>.toml is how many bytes that harness reads of
    the file before it drops the rest unannounced.  The smallest wins: a project's file has to
    reach every harness whole, ak's prompts and a harness opened in the checkout alike.  None
    when no manifest declares one, and then nothing limits the file's size.
    """
    limits = []
    for harness, data in manifests():
        block = data.get("instructions")
        limit = block.get("read_limit") if isinstance(block, dict) else None
        if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
            limits.append((limit, harness))
    return min(limits) if limits else None


def manifest_paths(names, env, cwd=None):
    """Manifest paths resolved for `env`, the environment the harness runs in: `~/` is its home,
    `$VARIABLE` and `${VARIABLE:-default}` its variables, a value taken as written, and an unset
    or empty one with no default skips that path; a relative path is under `cwd`."""
    values = {key: value for key, value in env.items() if value}
    values.setdefault("HOME", str(Path.home()))
    for name in names:
        # `$$` is a dollar as written, left whole for Template: no default starts at its second.
        # A value goes to Template escaped, so it stays as written, as `$NAME`'s does; a default
        # is part of the manifest's template and is expanded there.
        name = re.sub(r"\$\$|\$\{(\w+):-([^}]*)\}", lambda m: m[0] if m[1] is None else
                      values[m[1]].replace("$", "$$") if m[1] in values else m[2], name)
        if name.startswith("~/"):
            name = "$HOME/" + name[2:]
        try:
            path = Path(Template(name).substitute(values))
        except KeyError:
            continue
        yield path if path.is_absolute() else Path(cwd or os.getcwd()) / path


def unswitched_files(harness, env):
    """The files and folders under the home that this harness reads on its own and that its
    adapter cannot switch off: `[instructions] unswitched` in adapters/<h>.toml, resolved for
    `env` as `manifest_paths` does, so an account's own home is looked in where the adapter
    keeps one.  An `env` naming no account looks in the usual homes too: there an adapter drops
    an account's home a seat handed down.  A seat opens only while none of them exists, since
    nothing but its rulebook may instruct it; a worker's box hides each from its turn, and the
    live contract check plants a word to prove it."""
    block = manifest(harness).get("instructions")
    paths = block.get("unswitched") if isinstance(block, dict) else None
    paths = [p for p in paths or [] if isinstance(p, str) and p[:1] in "~$"]
    found = list(manifest_paths(paths, env))
    if not env.get(ACCOUNT_ENV):
        found += [p for p in manifest_paths(paths, {"HOME": env.get("HOME")}) if p not in found]
    return found


def workspace_rules(harness):
    """The instruction files and folders this harness loads from the checkout it works in, with
    no switch to stop it: `[instructions] workspace` in adapters/<h>.toml, named relative to the
    checkout.  A reviewer on it gets them as the base has them (`turns.call_retrying`).  None where
    the entry is no list of names, which leaves unsaid what the harness loads, so its models never
    review (`staffing.barred_reviewer`)."""
    block = manifest(harness).get("instructions", {})
    names = block.get("workspace", []) if isinstance(block, dict) else None
    named = isinstance(names, list) and all(isinstance(name, str) and name for name in names)
    return names if named else None


def seat_state_path(name):
    """Where the seat's last classified live state and its `since` are kept."""
    return seat_file("seat", name)


def hook_facts_path(name):
    """Where a harness's own lifecycle hooks write what that seat is doing."""
    return seat_file("hook", name)


def heard_at(name):
    """The moment a hook of that seat hears its event now: the host's clock, or just past the
    last moment the seat heard one where the clock reads no later, as it does once it steps
    back.  An event heard after another is so never taken for older and lost under it
    (`record_hook_fact`).  The seat's clock is kept under the name it goes by now, beside the
    facts it orders."""
    path = seat_file("heard", resolve_session(name))
    path.parent.mkdir(parents=True, exist_ok=True)
    with _record_lock(path):
        try:
            last = _read_json(path)
        except Error:
            last = None
        at = time.time()
        if isinstance(last, (int, float)) and not isinstance(last, bool) and last >= at:
            at = math.nextafter(last, math.inf)
        _write_json(path, at, prepare=False)
    return at


def record_hook_fact(name, fact, keep=lambda standing: False):
    """Merge a hook's event and work under one lock. A hook the harness does not wait on
    can finish after a newer event, yet still have the latest list of background tasks."""
    from . import lifecycle     # here: it reads this module's paths
    path = hook_facts_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _record_lock(path):
        try:
            standing = _read_json(path)
        except Error:
            standing = None
        standing = standing if isinstance(standing, dict) else {}
        written = lifecycle.merge(standing, fact, keep)
        if written is not None:
            _write_json(path, written, prepare=False)


def plan_path(name):
    """The session's plan, a markdown list the menu row reads its bar from."""
    return seat_file("plan", name)


def runs_moved_path():
    """Touched whenever a seat's run moves -- a step, a round, an ending -- so an open menu, which
    watches it, reads its rows again."""
    return _self.STATE / "runs-moved"


def stop_path(name):
    """Where a prompt leaves this turn's start (`looker.prompted`) for the stop hook's rule."""
    return seat_file("stop", name)


def write_latch(latch, record):
    """The turn's latch rewritten whole in one replace, so a reader never sees half of it,
    through a file of this process's own, so two writers never take each other's."""
    tmp = latch.with_name(f"{latch.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(record) + "\n")
    tmp.replace(latch)


def native_turn(value):
    """Conversation-scoped native turn identity `[session_id, turn_id]`, or None."""
    pair = ((value.get("session_id"), value.get("turn_id")) if isinstance(value, dict)
            else value if isinstance(value, (list, tuple)) and len(value) == 2 else ())
    return list(pair) if len(pair) == 2 and all(isinstance(p, str) and p.strip() for p in pair) else None


def title_path(name):
    """Where the seat's conversation title and how far it was read are kept between ticks."""
    return seat_file("title", name)


def rulebook_path(name):
    """The rulebook file for a seat of any name: whatever cannot be a file name becomes `-`."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", " ".join(str(name).split())).strip("-.") or "seat"
    return seat_file("rulebook", name)


def rulebook_text(repo=None, numbers=None):
    """The rulebook a session receives: ak's rules with `numbers`, else its project's, else the
    host's, then the host's own rules.

    Only a host that has written no rules of its own has none: a rules.md that is there and
    cannot be read is an error, never an empty one, because a session opened without rules the
    owner did write is a session working to rules nobody chose.
    """
    if numbers is None and repo:
        numbers = policy(repo)
    body = in_force((REPO / "orchestrator.md").read_text(), numbers)
    try:
        local = (HOME / "rules.md").read_text()
    except FileNotFoundError:
        return body
    return f"{body.rstrip()}\n\n{local}" if local.strip() else body


NAME_LINE = ("This seat is unnamed. Before your turn ends, name it with `ak orch rename --auto "
             "<name>`: the shortest possible name, at most three words, saying what the work is.")


def name_owed(name):
    """NAME_LINE while that seat is unnamed, else None: its rulebook carries the line, and the
    end-of-turn rule sends its stops back with it (`stop.recorded_ending`)."""
    return NAME_LINE if session_records().get(name, {}).get("unnamed") else None


def seat_rulebook(session, new=None):
    """What `session`'s rulebook file holds when it opens now: `rulebook_text` with its project's
    numbers, else the host's, as the seat holds them (`seat_numbers`), the AGENTS.md of the
    project it is filed under as on that project's default branch: what its workers get, as
    its launch or the tick last fetched it (`orch.fetch_project`); an unnamed seat's
    instruction to name itself; and, last, where the conversations it moved from are
    (`orch.handover`).  Each as its record says, or `new` -- a new or moved seat's record, which it
    is saved as once it opens (`orch.create`): one under its name is then the seat's before it."""
    from . import gitcall, harness     # here, not at the top: each imports this module
    with look.one_look():     # its project and its builders as one read of its record found them
        record = session_records().get(session, {}) if new is None else new
        repo = record.get("repo")
        # its numbers and its text from one read: a fetch between two would hand it one
        # revision's numbers beside another's rules
        text = gitcall.agents_text(repo, RULES_REF)
        numbers = seat_numbers(session, declared_policy(repo, text) if repo else said_policy(),
                               record=record)
    project = gitcall.agents_body(text)
    body = rulebook_text(numbers=numbers)
    if project:
        body = (f"{body.rstrip()}\n\n# The project's AGENTS.md\n\nThe rules of {Path(repo).name}, "
                "the project this session is filed under, as on its default branch: its workers "
                f"get the same.\n\n{project}\n")
    if record.get("unnamed"):
        body = f"{body.rstrip()}\n\n{NAME_LINE}\n"
    handed = seat_file("handover", session) if record else None    # only a seat moves
    if handed and handed.is_file():
        # where, not what: a harness may take its rulebook as one argument, which Linux caps
        # at 128 KiB, and a conversation has no such bound
        raw = [name for was in record.get("left", ())
               for name in harness.load(was["harness"]).raw(was)]
        body = (f"{body.rstrip()}\n\n# Where this seat's work stands\n\nThis seat moved to you "
                "from another model under the same name. Its runs go on and report to you (`ak "
                "run status`), and its plan is `ak plan`. What was said, oldest first, is in "
                f"{handed}: read its end first; where that end follows a line `## What your owner "
                "said`, it is all your owner's messages and answers: read it whole, then go back "
                "from its end as far as the work needs.\n")
        if raw:
            # 22 Dec 2026: a seat moved off Codex took minutes to find the output of what it had
            # already run, and ran part of it again
            body += ("\nEach command run before the move is, with its output, in "
                     f"{' and '.join(dict.fromkeys(raw))}: search there before you run or ask "
                     "anything again.\n")
    return body


def seat_numbers(session, numbers, *, record=None):
    """The POLICY `numbers` as the seat `session` holds them, as its saved record marks them or
    `record` does (a new seat's, a run's captured builders): executor_lines 0 where it marks no
    builder, since `ak run` refuses every task, so its rules say it builds each change itself;
    review_rounds 0 where it marks no reviewer, since each run it launches lands on its checks
    (`record.review_off`).  Where orchestrator_lines is 0 too nobody could build, a pair
    `_policy_in` refuses, so executor_lines stays as it is."""
    if record is None:
        record = session_records().get(session, {}) if session else {}
    if record.get("workers") == [] and numbers["orchestrator_lines"] != 0:
        numbers = {**numbers, "executor_lines": 0}
    if record.get("reviewers") == []:
        numbers = {**numbers, "review_rounds": 0}
    return numbers


def rulebook_digest(data):
    """sha256 of a rulebook's text or bytes: what a seat's record keeps of the one it read."""
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def accounts(cfg, provider):
    """The subscriptions one provider lists as `accounts`, in the order they are tried.

    [] for a provider that lists none, which is one login, exactly as a provider always was.
    """
    entry = cfg.get("providers", {}).get(provider)
    listed = entry.get("accounts") if isinstance(entry, dict) else None
    return list(listed) if isinstance(listed, list) else []


def lists(cfg, provider, account):
    """Whether `provider` still lists `account`, a login a seat's record names (None its usual
    one): a subscription removed is signed out (menu.config_remove_provider), so nothing is
    asked of it.  A provider listing no `accounts` has its one login."""
    listed = accounts(cfg, provider)
    return not listed or (account or DEFAULT_ACCOUNT) in listed


# Each company's own name, for its provider where that names none of its own (provider_name); a
# model sits under its harness's instead (menu.model_heading).
NAMES = {"anthropic": "Claude", "openai": "ChatGPT", "meta": "Muse", "xai": "Grok",
         "google": "Gemini", "mimo": "MiMo"}
COMPANIES = {"anthropic": "Anthropic", "openai": "OpenAI", "meta": "Meta", "xai": "xAI",
             "google": "Google"}


def provider_name(cfg, provider):
    """This provider's name wherever ak names it: its own `name` key -- the one its harness
    gives it, written by `+ add` (`Z.AI Coding Plan`) -- else the company's, else its key
    capitalised.  Its own lines are joined by a space, so a row naming it is one row wherever it
    is drawn; the spacing within a line is as written."""
    entry = cfg["providers"].get(provider)
    own = entry.get("name") if isinstance(entry, dict) else None
    lines = own.splitlines() if isinstance(own, str) else []
    return " ".join(line.strip() for line in lines if line.strip()) or NAMES.get(
        provider, provider.title())


def account_label(cfg, provider, account):
    """What a person reads for one of a provider's subscriptions, wherever ak names it (a
    screen, `ak usage`, a page): the provider's name, and for one of several its place in
    `accounts` in roman numerals -- `Claude II`.  The account's name in `accounts` is ak's own
    and is never shown; one no longer listed there keeps it, since no place would say which
    one it is.  As `lists` reads a record's, None is its usual one, and a provider listing none
    has one login, whatever a record names."""
    name, listed = provider_name(cfg, provider), accounts(cfg, provider)
    account = account or DEFAULT_ACCOUNT
    if account not in listed:
        return name if not listed or account == DEFAULT_ACCOUNT else f"{name} {account}"
    if len(listed) < 2:
        return name
    number, numeral = listed.index(account) + 1, ""
    for value, digits in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"),
                          (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"),
                          (4, "IV"), (1, "I")):
        count, number = divmod(number, value)
        numeral += digits * count
    return f"{name} {numeral}"


def account_env(account):
    """What an adapter call for that account is told: its name in AGENTKIT_ACCOUNT, and for
    `default` the empty name -- the login the adapter uses when no account is named at all."""
    return {ACCOUNT_ENV: "" if account in (None, DEFAULT_ACCOUNT) else account}


def worker_token(harness, account):
    """The file among ak's secrets that holds that login's own worker token (`[worker_token]`): a
    named login's is the usual one's with its name appended.  None for a harness without one."""
    file, named = manifest(harness).get("worker_token", {}).get("file"), account_env(account)[ACCOUNT_ENV]
    return f"{file}.{named}" if file and named else file


def remote_control(cfg):
    """`remote_control` at the top of config.toml, true unless written false: off, a seat's
    launch tells its adapter `off` in $AGENTKIT_REMOTE_CONTROL (orch.command), and `ak orch
    pair` refuses.  One switch every harness follows, never one a harness: the owner, 20 Nov
    2026, asked which, "One switch for all"."""
    return _switch(cfg, "remote_control", True)


def continue_safety_pause(cfg):
    """`continue_safety_pause`, false unless written true (_switch): whether ak answers a seat a
    provider's safety check paused by declining its offer to switch models and telling the seat
    to continue, or leaves it waiting for its owner.  `settings_page` sets it.  The owner, 21 Dec
    2026: "I actually wanted to be off for now"."""
    return _switch(cfg, "continue_safety_pause", False)


def _switch(cfg, key, default):
    """`key` at the top of config.toml, `default` unless true or false: else an Error naming it."""
    value = cfg.get(key, default)
    if not isinstance(value, bool):
        # the key alone: a number too long to write in decimal cannot be shown
        raise Error(f"~/.agentkit/{CONFIG_NAME}: {key} must be true or false")
    return value


# The boolean switch readers of config.toml (`watch._answer_on` accepts only these, never a writer).
SWITCHES = frozenset(("remote_control", "continue_safety_pause"))


def provider_env(providers):
    """What an adapter call is told about the providers it is for: their names in
    AGENTKIT_PROVIDER, space-separated.  A harness that runs several providers' models
    (OpenCode) answers for those, and every other harness has only one to answer for."""
    return {PROVIDER_ENV: " ".join(providers)}


def harness_providers(cfg, harness):
    """The providers whose offered models `cfg` runs on that harness, each once: what a
    question about the harness as a whole is a question about (worker.auth_ok)."""
    return list(dict.fromkeys(cfg["models"][name]["provider"] for name in offered(cfg)
                              if cfg["models"][name].get("harness") == harness))


def provider_harness(cfg, provider):
    """The harness of the first model of a provider and that model's name -- that adapter owns its
    usage call.  With every model of it off, the harness the shipped default runs it on and None:
    its owner still pays for the subscription, so what it has left and its plan are still read."""
    for name, entry in model_entries(cfg).items():
        if entry.get("provider") == provider and isinstance(entry.get("harness"), str):
            return entry["harness"], name
    for harness in provider_harnesses(cfg, provider):
        return harness, None
    raise Error(f"~/.agentkit/config.toml: [providers.{provider}] has no model")


def _ensure_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Skip chmod when already 0o700: an unconditional chmod bumps st_ctime_ns and invalidates
    # parsed.py directory caches (STATE, RUNS) on every look pass.
    if stat.S_IMODE(os.stat(path).st_mode) != 0o700:
        os.chmod(path, 0o700)   # a dir someone else created stays 0700 too


def ensure_dirs():
    def ensure():       # once in a pass (`look`), which asks for each seat
        for d in (HOME, *(getattr(_self, name) for name in PLACES)):
            _ensure_dir(d)
    look.once("directories", ensure)
