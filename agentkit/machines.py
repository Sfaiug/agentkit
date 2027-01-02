"""The machines ak may use and what each one is: this one, each `[machines.<ssh alias>]` of
config.toml and the `suite_helper`.  Hidden here: the probe, tools/machine.sh, each tick's on all
of them side by side and one on a machine `c` adds, over ssh but for this one; how ak's ssh
reaches each, with ak's key to those it adds, and the line that makes a new machine one of them,
and how one that ran it is found; their owner-given names (`[machine_names]`, `label`, `rename`); and their answers, state/machines.json, the last three days'
checks.
"""

from collections import namedtuple
from contextlib import contextmanager, suppress
import fcntl
import json
import os
import posixpath
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

from . import config, gitcall, look, readings
from . import record as run_record

HERE = "this one"
NAMES, MAX_NAME = "machine_names", 24
PROBE = config.REPO / "tools" / "machine.sh"
BACKING_PROBE = (sys.executable, "-ISB", "-c",
                 "import sys; sys.path.insert(0, sys.argv[1])\n"
                 "from agentkit.host import backing_free_mb\n"
                 "if (room := backing_free_mb()) is not None: print(int(room))", str(config.REPO))
TIMEOUT = 10        # the seconds a machine that does not answer holds the tick, all of them
SSH = ("ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={TIMEOUT}",
       "-o", "ServerAliveInterval=15")
KEY = "machines-ssh"    # in config.SECRETS: the key pair ak reaches the machines it adds by
NO_ANSWER = "No machine on your Tailscale network answered ak's key"
DAY = 86400
KEPT = 3 * DAY      # the checks "always on" is judged on; older ones go
# What the probe says, each read as its type; an answer missing one is no answer.
READINGS = {"system": str, "processor": str, "cores": int, "memory_mb": int, "free_mb": int,
            "load": float, "disk_free_mb": int, "battery": int, "power": int}
# What a probe may add, each read as its type: its host name, file-system size, a Mac's lid, and
# where a Linux kernel keeps them, the running totals of the microseconds some work stood waiting.
MAY = {"name": str, "disk_mb": int, "cpu_stall_us": int, "memory_stall_us": int, "io_stall_us": int, "lid_closed": int}


class Machine(namedtuple("Machine", "name checks said")):
    """A machine ak may use: its checks, oldest first, each [when, whether it answered], and
    what it said when it last answered, `at` then, or None."""

    @property
    def kind(self):
        """`sometimes on`, at once for a battery, `new` or `always on`: one answer in twenty may
        go to a network blip, but a laptop shut every night misses about a third."""
        if self.said and self.said["battery"]:
            return "sometimes on"
        if not self.checks or self.checks[-1][0] - self.checks[0][0] < DAY:
            return "new"
        answered = sum(1 for _, yes in self.checks if yes)
        return "always on" if 20 * answered >= 19 * len(self.checks) else "sometimes on"

    def __str__(self):
        shown = label(self.name, host=(self.said or {}).get("name") if self.name != HERE else None)
        said = self.said
        if not said:
            return f"{shown}: {self.kind} · never answered"
        disk = said["disk_free_mb"]
        if (room := readings.recorded_host_free(said)) is not None:
            disk = min(disk, room)
        words = [self.kind, f"{said['system']} {said['processor']}",
                 f"{said['cores']} cores, load {said['load']:.1f}",
                 f"{_gb(said['memory_mb'])}, {_gb(said['free_mb'])} free",
                 f"{_gb(disk)} disk free",
                 *(["on power" if said["power"] else "on battery"] if said["battery"] else []),
                 f"last answered {_when(said['at'])}"]
        return f"{shown}: {' · '.join(words)}"


def helpers():
    """Listed machines that can take new work. A stand-in that took over as home still lists
    itself, so leave out any whose last answer named this host."""
    record, here, now = _record(), socket.gethostname(), time.time()
    names = []
    for name in _listed():
        was = record.get(name, {})
        said = was.get("said") or {}
        if (said.get("name") != here and not on_battery(said) and not lid_closed(said)
                and not _missed(was.get("checks"), said.get("at"), now)):
            names.append(name)
    return names


def _valid_check(row):
    return (isinstance(row, list) and len(row) == 2 and run_record.finite_number(row[0])
            and isinstance(row[1], bool))


def _checks(was, since=None):
    checks = was.get("checks")
    if not isinstance(checks, list):
        return []
    return [row for row in checks if _valid_check(row) and (since is None or row[0] > since)]


def _missed(checks, answered, now):
    """The last check failed and no newer answer has come in. Checks timestamp their start,
    so allow the next tick its full timeout to answer, then probe directly if ticks stopped."""
    if not isinstance(checks, list) or not checks:
        return False
    last = checks[-1]
    if not _valid_check(last) or last[1]:
        return False
    start = last[0]
    return (0 < start <= now
            and now - start < config.WATCH_INTERVAL + TIMEOUT
            and not (run_record.finite_number(answered) and start < answered <= now))


def on_battery(said):
    """Whether a machine's last answer `said` it runs on its battery: it takes no work until a
    check finds it on power, as a Mac's helper refuses work then and a Linux one's would drain
    it."""
    return bool(said.get("battery") and not said.get("power"))


def lid_closed(said):
    """Whether a Mac's last answer `said` its lid is closed: it takes no work until open."""
    return bool(said.get("lid_closed"))


def _listed(cfg=None):
    """Every machine listed: config.toml's as is, not `config.load`'s, or `cfg`'s."""
    cfg = (config._read_toml(config.HOME / config.CONFIG_NAME) or {}) if cfg is None else cfg
    named = cfg.get("machines")
    names = [*(named if isinstance(named, dict) else ()), config.suite_helper(cfg)]
    return [name for name in dict.fromkeys(names) if name]


def _short(listed):
    host = listed.rpartition("@")[2]
    return (host.partition(".")[0] if host[0].isalpha() else host) if host else listed


def _usable_text(text):
    return isinstance(text, str) and bool(text.strip()) and text.isprintable() and (
        _soft(lambda: text.encode("utf-8"), (UnicodeEncodeError,), None) is not None)


def _said_host(record, key):
    was = record.get(key)
    said = was.get("said") if isinstance(was, dict) else None
    name = said.get("name") if isinstance(said, dict) else None
    return name if isinstance(name, str) and name else None


def _soft(compute, errors, fallback):
    try:
        return compute()
    except (gitcall.Stopped, run_record.StopRequested):
        raise
    except errors:
        return fallback


def _server_alias():
    return look.once(("machines server", os.fspath(config.STATE)), config.server_alias)


def _host_of(name, cfg, record):
    if name == HERE:
        return socket.gethostname()
    if said := _said_host(record, name):
        return said
    if name == _server_alias():
        # A standby's copied machines.json holds its home's probe reading under `this one`.
        return home if (home := _said_host(record, HERE)) and home != socket.gethostname() else name
    return None if name in _listed(cfg) else name


def _label_cfg():
    path = config.HOME / config.CONFIG_NAME
    return look.once(("machines config", os.fspath(path)),
                     lambda: _soft(lambda: config._read_toml(path, read=config.read_regular) or {},
                                   (config.Error, OSError), {}))


def _label_record():
    return look.once(("machines record", os.fspath(_path())),
                     lambda: _soft(_record, (RecursionError,), {}))


def _standby_hosts():
    from . import standby
    return look.once(("machines stand-ins", os.fspath(config.TMP), os.fspath(config.STATE)),
                     lambda: _soft(lambda: [h for h, _, _ in standby.copies()],
                                   (config.Error, OSError), []))


def _stand_in_labels(listed, cfg, record):
    """Labels of stand-ins that have their own rows in Machines, keyed by host name."""
    # Match Machines by passing only visible readings so a removed alias cannot rename a stand-in peer.
    visible = {k: record[k] for k in (HERE, *listed) if k in record}
    matched = {h for m in listed if (h := _said_host(visible, m))}
    apart = [shost for shost in _standby_hosts() if shost not in matched]
    return {shost: label(shost, apart, cfg=cfg, record=visible, host=shost) for shost in apart}


def label(name, names=None, taken=(), *, cfg=None, record=None, host=None):
    """What ak calls `name` to a person: `[machine_names]` by probe host name, else `this one`
    for `HERE`, else its short ssh address, or a distinct name on a collision."""
    if cfg is None:
        cfg = _label_cfg()
    table = ({k: cleaned for k, v in cfg[NAMES].items()
              if isinstance(k, str) and k.strip() and isinstance(v, str)
              and _usable_text(cleaned := v.strip())}
             if isinstance(cfg.get(NAMES), dict) else {})
    listed = _listed(cfg)
    explicit = names is not None
    need_record = table or not explicit and name != HERE and (host is None or name in listed)
    rec = (_label_record() if record is None else record) if need_record else {}

    def host_for(item, h=None):
        if h is not None:
            return h if isinstance(h, str) and h else None
        return _host_of(item, cfg, rec)

    def given(item, h=None):
        if not table:
            return None
        who = host_for(item, h)
        custom = table.get(who) if who else None
        if not custom:
            return None
        # Ignore a hand-edited or stale entry colliding with another listed machine's full address.
        if any(a != item and (_said_host(rec, a) or a) != who and custom.casefold() == a.casefold()
               for a in listed):
            return None
        return custom

    if name == HERE:
        return given(HERE, host) or HERE

    if not explicit and host is not None and name not in listed:
        names = [name]
    elif not explicit:
        standbys = _stand_in_labels(listed, cfg, rec)
        taken = (*taken, *standbys.values())
        names = [HERE, *listed]
        if name not in listed and (who := _said_host(rec, name)) and _usable_text(who):
            if who == socket.gethostname():
                return given(HERE) or HERE
            if same := next((m for m in listed if _said_host(rec, m) == who), None):
                name = same
            elif who in standbys:
                return standbys[who]

    taken_fold = {t.casefold() for t in taken}
    peers = list(dict.fromkeys(names))

    def peer_shown(other):
        if other == HERE:
            return given(HERE) or HERE
        alias = given(other)
        return (other if alias.casefold() in taken_fold else alias) if alias else _short(other)

    def resolve_peer(item, item_host=None):
        if custom := given(item, item_host):
            fold = custom.casefold()
            who_item = host_for(item, item_host)
            if fold in taken_fold or any(
                    o != item and (oc := given(o)) and oc.casefold() == fold
                    and _host_of(o, cfg, rec) != who_item for o in peers):
                return item
            return custom
        shown = _short(item)
        fold = shown.casefold()
        if fold in taken_fold or any(o != item and peer_shown(o).casefold() == fold for o in peers):
            return item
        return shown

    if name in peers:
        return resolve_peer(name, host)

    # `name` is not among `peers` (e.g. a helper removed mid-test whose machine is not on Machines).
    peer_labels = {
        other: ({(given(HERE) or HERE).casefold()} if other == HERE
                else {resolve_peer(other).casefold(), peer_shown(other).casefold()})
        for other in peers}

    def occupied(skip_host=None):
        return taken_fold | {
            f for o, folds in peer_labels.items()
            if skip_host is None or _host_of(o, cfg, rec) != skip_host for f in folds}

    custom = given(name, host)
    who_custom = host_for(name, host) if custom else None
    if custom and custom.casefold() not in occupied(who_custom):
        return custom
    used = occupied()
    shown = _short(name)
    if shown.casefold() not in used:
        return shown
    if explicit or name.casefold() not in used:
        return name
    who = _said_host(rec, name)
    if _usable_text(who):
        if who.casefold() not in used:
            return who
        if who.casefold() != name.casefold() and (tagged := f"{name} ({who})").casefold() not in used:
            return tagged
    candidate, n = f"{name} (removed)", 2
    while candidate.casefold() in used:
        candidate = f"{name} (removed {n})"
        n += 1
    return candidate


def _check_name(host, to, cfg, record=None, *, stand_ins=()):
    """Why `to` cannot name `host`, in a sentence, or "".  Address collisions are checked only
    when `record` is given (`rename`), so `config.load` never depends on the mutable probe record."""
    if not isinstance(to, str) or not (cleaned := to.strip()):
        return "a machine's name must be text" if not isinstance(to, str) else "a machine's name cannot be empty"
    if not cleaned.isprintable() or len(cleaned) > MAX_NAME:
        return (f"a machine's name cannot be longer than {MAX_NAME} characters"
                if cleaned.isprintable() else "a machine's name must be one line of printable text")
    wanted = cleaned.casefold()
    if wanted == HERE.casefold():
        return f'"{cleaned}" is reserved for {HERE}'
    other = {v.strip().casefold() for k, v in (cfg[NAMES].items() if isinstance(cfg.get(NAMES), dict) else ())
             if k != host and isinstance(v, str)}
    other |= {p.casefold() for s in stand_ins if s != host for p in (s, _short(s))}
    if wanted in other:
        return f'"{cleaned}" is already the name of another machine'
    if record is not None and any(
            (_said_host(record, a) or a) != host and wanted in (a.casefold(), _short(a).casefold())
            for a in _listed(cfg)):
        return f'"{cleaned}" is already an address on the list'
    return ""


def validate_names(cfg):
    """Refuse an invalid `[machine_names]` table in `cfg` with a sentence."""
    if (names := cfg.get(NAMES)) is None:
        return
    path = config.HOME / config.CONFIG_NAME
    if not isinstance(names, dict):
        raise config.Error(f"{path}: [{NAMES}] must be a table")
    for host, to in names.items():
        if why := ("keys must be host names" if not isinstance(host, str) or not host.strip()
                   else _check_name(host, to, cfg)):
            raise config.Error(f"{path}: [{NAMES}.{host}] {why}")


def no_longer_listed(name, cfg):
    """Why a row of `name` has gone from the page, or ""."""
    return "" if name in _listed(cfg) else f"{name} is no longer listed"


def _row_host(name, cfg, record, drawn):
    """The host name to change, or why the machine a page drew is no longer there."""
    if not drawn or name == HERE:
        return _host_of(name, cfg, record), ""
    if why := no_longer_listed(name, cfg):
        return None, why
    was, now = (drawn.said or {}).get("name"), _said_host(record, name)
    if was and now and was != now:
        return None, f"{name} is another machine now"
    return now or was, ""


def rename(name, to, drawn=None):
    """Set or clear `name`'s name in `[machine_names]` by probe host name; empty `to` removes it.
    Refuse a different machine from `drawn`, the Machine its row was drawn from."""
    if not isinstance(name, str) or not name.strip():
        return "a machine must be named to rename it"
    saved = None
    try:
        config.ensure_dirs()
        with config._config_lock(), look.aside():
            cfg, record = config._load(check_defaults=False), _record()
            host, why = _row_host(name, cfg, record, drawn)
            if why:
                return why
            if not host:
                return f"{name} has not answered yet, so ak does not know its host name"
            names = cfg.get(NAMES)
            if to == "":
                if names and names.pop(host, None) is not None:
                    if not names:
                        cfg.pop(NAMES, None)
                    config.save(cfg)
                    saved = cfg
                return ""
            if not _usable_text(host):
                shown = name if _usable_text(name) else repr(name)
                return f"{shown} does not have a valid host name, so ak cannot save a name for it"
            from . import standby
            stand_ins = _soft(lambda: [h for h, _, _ in standby.copies()], (config.Error, OSError), ())
            if why := _check_name(host, to, cfg, record, stand_ins=stand_ins):
                return why
            if (cleaned := to.strip()) != (names or {}).get(host):
                cfg.setdefault(NAMES, {})[host] = cleaned
                config.save(cfg)
                saved = cfg
            return ""
    except (gitcall.Stopped, run_record.StopRequested):
        raise
    except (config.Error, OSError) as exc:
        return str(exc)
    finally:
        if saved is not None:
            look.keep(("machines config", os.fspath(config.HOME / config.CONFIG_NAME)), saved)


def unlist(cfg, drawn):
    """`drawn`, the Machine of a row, out of `cfg`: its table, its place as the suite's helper, and
    its name unless it is the home or another address on the list is the same machine's.  Gives
    why not if the machine changed, else ""."""
    name, record = drawn.name, _record()
    host, why = _row_host(name, cfg, record, drawn)
    if why:
        return why
    if cfg.get("suite_helper") == name:
        del cfg["suite_helper"]
    cfg.get("machines", {}).pop(name, None)
    if host not in [_host_of(listed, cfg, record) for listed in (HERE, *_listed(cfg))]:
        cfg.get(NAMES, {}).pop(host, None)
    for key in ("machines", NAMES):
        if cfg.get(key) == {}:
            del cfg[key]
    return ""


def work(name, cfg=None):
    """The work `name` takes.

    The home (`HERE`) takes the top-level `work` words, or both when none are written; a listed
    machine its table's.  A listed machine's unwritten marks follow what it last said it is: Linux
    without a battery takes turns too; a laptop, a Mac or one not answered yet tests alone.
    """
    cfg = (config._read_toml(config.HOME / config.CONFIG_NAME) or {}) if cfg is None else cfg
    config._work_in(cfg)
    if name == HERE:
        return list(cfg["work"]) if "work" in cfg else ["turns", "tests"]
    named = cfg.get("machines")
    table = named.get(name, {}) if isinstance(named, dict) else {}
    # A Mac's written marks hold as any machine's: the owner, 3 Dec 2026, of a Mac taking builds
    # and reviews: "Build it, test on MacBook".
    if isinstance(table, dict) and "work" in table:
        return list(table["work"])
    try:
        said = _record().get(name, {}).get("said") or {}
    except RecursionError:      # nested past the parser: no answer here, and no write replaces it
        said = {}
    return (["turns"] if said.get("system") == "Linux" and not said.get("battery") else []) + ["tests"]


def hours(name, until, count, length=readings.HOUR):
    """`name`'s `count` slots of `length` seconds of readings ending at `until` (readings.hours),
    this one's those `check` kept as the home's."""
    return readings.hours(socket.gethostname() if name == HERE else name, until, count,
                          home=name == HERE, length=length)


def known(cfg=None):
    """Every machine ak may use, this one first, as the ticks found it: each listed, so the
    tick asks each what it is."""
    names, record = [HERE, *_listed(cfg)], _record()
    return [Machine(name, _checks(record.get(name, {})),
                    record.get(name, {}).get("said")) for name in dict.fromkeys(names) if name]


def check():
    """The tick's: asks each machine once, side by side, and records what it answered.  The
    record keeps the last three days' checks of each machine, of one the tick did not ask too:
    one `add` asked meanwhile.  Each answer is kept over time first (readings), so a record
    that cannot be written loses none of them."""
    now, names = time.time(), [machine.name for machine in known()]
    commands = [_probe(name) for name in names]
    # A stalled share gets the same deadline as the machines, without costing the home its answer.
    with _asking(commands) as (replies, deadline):
        room = _backing(deadline)
        answers = {name: _said(answer) for name, (answer, _) in zip(names, replies)}
    if room and (home := answers.get(HERE)):
        with suppress(ValueError):
            if (free := int(room)) >= 0:
                home["host_free_mb"] = free
    readings.keep(now, {name: said for name, said in answers.items() if said})

    def change(record):
        for name, was in list(record.items()):
            was["checks"] = _checks(was, now - KEPT)
            if not was["checks"] and name not in answers:
                del record[name]
        for name, said in answers.items():
            was = record.setdefault(name, {"checks": []})
            was["checks"].append([now, bool(said)])
            was["said"] = {**said, "at": now} if said else was.get("said")
    _write(change)


def add(name):
    """`name`, an ssh address, asked once as `check` asks each machine, and its answer recorded:
    "" for the caller to write its `[machines.<name>]`, else why not.  One ak may use already is
    not asked."""
    if name in (HERE, *_listed()):
        return f"{label(name)} is a machine already"
    now = time.time()
    # typing it answers the question ssh would ask of a host key it has not seen: that one is
    # learned, and one it knows otherwise still refused
    [(answer, errors)] = ask([_probe(name, "-o", "StrictHostKeyChecking=accept-new")])
    if not _recorded(name, answer, now):
        last = (errors or "").strip().splitlines()[-1:]     # ssh's own, or the probe's
        return (f"{name} did not answer in {TIMEOUT} seconds" if errors is None
                else f"{name} did not answer" + "".join(f": {line}" for line in last))
    return ""


# Asked once as `+ add a machine` opens, never again while it is open (the owner, 7 Dec 2026, of a
# machine that joins then: "Leave it as it is"): it would knock at every peer every few seconds.
def found():
    """Each machine that ran the line (join_line) on the home's Tailscale network: of each peer
    online, on Linux, of the home's Tailscale user and no machine already (a listed one known by
    the host `ssh -G` gives its name), asked once as `add` asks one, but as `ak@<its Tailscale
    name>` by ak's key alone.  Those that answered, each recorded as `add` records one, and "";
    else none, and why."""
    try:
        [(shown, _)] = ask([["tailscale", "status", "--json"]])
        status = json.loads(shown or "{}")
    except (OSError, ValueError):       # no tailscale here, or no status from it
        status = {}
    if status.get("BackendState") != "Running":
        return [], "No Tailscale network here to look through"
    named = _listed()
    hosts = {line.partition(" ")[2].lower().removesuffix(".")
             for name, (shown, _) in zip(named, ask([["ssh", "-G", "--", name] for name in named]))
             for line in (shown or f"hostname {name.rpartition('@')[2]}").splitlines()
             if line.startswith("hostname ")}
    me, names = (status.get("Self") or {}).get("UserID"), []
    for peer in (status.get("Peer") or {}).values():
        dns = (peer.get("DNSName") or "").lower().removesuffix(".")
        if (dns and peer.get("Online") and peer.get("OS") == "linux" and peer.get("UserID") == me
                and not hosts & {dns, dns.split(".")[0], *(peer.get("TailscaleIPs") or ())}):
            names.append(f"ak@{dns}")
    # no config read, so no key but ak's is offered; a host key is learned as a typed address's
    # is, Tailscale vouching for whom it reaches
    alone = ("-F", "none", "-o", "IdentitiesOnly=yes", "-o",
             f'IdentityFile="{config.SECRETS / KEY}"', "-o", "StrictHostKeyChecking=accept-new")
    now = time.time()
    answers = ask([[*SSH, *alone, "--", name, shlex.join(_probe(HERE))] for name in names])
    names = [name for name, (answer, _) in zip(names, answers) if _recorded(name, answer, now)]
    return names, "" if names else NO_ANSWER


def _recorded(name, answer, now):
    """Whether `name`'s answer to the probe asked at `now` says what it is, recorded if so as
    its first check."""
    said = _said(answer)
    if said:
        _write(lambda record: record.update({name: {"checks": [[now, True]],
                                                    "said": {**said, "at": now}}}))
    return bool(said)


def ssh(name, *options):
    """The words of ak's ssh to `name` with ssh's `options`, its command after them: SSH's own
    config, ak's key, once made, offered after the keys that gives it."""
    keys = [word for path in _keys(name) for word in ("-o", f'IdentityFile="{path}"')]
    return [*SSH, *options, *keys, "--", name]


def _keys(name):
    """The key files ak's ssh names for `name`: none until ak's key is made, then the ones SSH's
    own config gives `name` (`ssh -G`), in its order, and ak's last, so a machine set up by hand
    is offered first what it was.  Naming any ends the defaults ssh offers while none is, so
    they are named too; the config's own it drops as named twice."""
    key = config.SECRETS / KEY
    if not key.exists():
        return []
    [(shown, _)] = ask([["ssh", "-G", "--", name]])     # bounded, a config's `Match exec` with it
    read = (line.partition(" ") for line in (shown or "").splitlines())
    return [*(path for setting, _, path in read if setting == "identityfile"), key]


def public_key():
    """The public half of ak's key (`ssh`), the pair made the first time it is asked for, its
    private half its owner's alone."""
    key = config.SECRETS / KEY
    config.ensure_dirs()
    with config._record_lock(key):      # two screens asking at once make one pair
        if not key.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "ak", "-f", key],
                           stdin=subprocess.DEVNULL, capture_output=True, check=True)
    return key.with_name(f"{KEY}.pub").read_text().strip()


def _mirror_join_url(origin):
    """`<site>/join` when `origin` is an HTTPS site mirror of agentkit, else None."""
    try:
        parsed = urllib.parse.urlsplit(origin)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme != "https" or not parsed.hostname
            or parsed.hostname.rstrip(".").lower() == "github.com"
            or parsed.query or parsed.fragment):
        return None
    # Collapse duplicate/dot segments and percent-encoding the same way an HTTP mirror does.
    path = posixpath.normpath("/" + urllib.parse.unquote(parsed.path).lstrip("/"))
    if path not in ("/agentkit.git", "/agentkit"):
        return None
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    netloc = f"{host}:{port}" if port is not None else host
    return f"https://{netloc}/join"


_SHELL_UNSAFE = re.compile(r"[^\w@+:,./-]", re.ASCII)


def _shell_quote(word):
    """Quote `word` identically for sh, bash, zsh and fish (fish interprets \\\\ and \\' inside
    single quotes, so keep both outside them)."""
    if not word:
        return "''"
    if not _SHELL_UNSAFE.search(word):
        return word
    return "".join(f"\\{part}" if part in ("'", "\\") else f"'{part}'"
                   for part in re.split(r"(['\\])", word) if part)


def join_line():
    """The line that makes a new Linux machine or Mac one ak reaches by its key, over Tailscale:
    `<site>/join` for a site mirror origin (`https://<host>/agentkit.git`), else tools/join.sh as
    this install's origin has it on its default branch, so a fork's is its own, or on GitHub's
    name for that branch where the clone has none."""
    origin = gitcall.git(config.REPO, "remote", "get-url", "origin", check=False).strip()
    mirror = _mirror_join_url(origin)
    if mirror is not None:
        # Keep custom-mirror redirects on HTTPS (a reverse proxy may advertise http://).
        url, proto = mirror, "--proto =https "
    else:
        branch = gitcall.git(config.REPO, "symbolic-ref", "-q", "--short",
                             "refs/remotes/origin/HEAD",
                             check=False).removeprefix("origin/") or "HEAD"
        url = (f"https://raw.githubusercontent.com/{gitcall.owner_name(origin)}/"
               f"{urllib.parse.quote(branch)}/tools/join.sh")
        proto = ""
    # Capture before piping inside /bin/sh -c so a failed download exits non-zero without running
    # sudo bash, while the outer command pastes cleanly into bash, zsh and fish.
    return (f"/bin/sh -c 's=$(curl -fsSL {proto}\"$1\") && printf \"%s\\n\" \"$s\""
            f" | sudo bash -s -- \"$2\" tailscale' _ {_shell_quote(url)}"
            f" {_shell_quote(public_key())}")


def _probe(name, *options):
    """The command asking `name` what it is, over ssh given `options`."""
    script = PROBE.read_text()
    return (["bash", "-c", script] if name == HERE else
            [*ssh(name, *options), shlex.join(["bash", "-c", script])])


def _record():
    """The record, of each machine whose entry is a table, its last answer none where that is
    not one: ak writes neither, and a check it keeps stays."""
    try:
        record = json.loads(config.read_regular(_path()).decode("utf-8"))
    except (gitcall.Stopped, run_record.StopRequested):
        raise
    except (OSError, ValueError):
        return {}
    return {name: was if isinstance(was.get("said") or {}, dict) else {**was, "said": None}
            for name, was in record.items() if isinstance(was, dict)} \
        if isinstance(record, dict) else {}


def _write(change):
    """`change` the record under its lock: the tick and `add` each read it, change it and write
    it whole, through the one temporary file, so each keeps what the other wrote."""
    path = _path()
    with config._record_lock(path), look.aside():
        record = _record()
        change(record)
        payload = json.dumps(record) + "\n"
        temp = path.with_suffix(".tmp")
        temp.write_text(payload, encoding="utf-8")
        temp.replace(path)
    if look.passing():
        look.keep(("machines record", os.fspath(path)), json.loads(payload))


def _path():
    return config.STATE / "machines.json"


def ask(commands):
    """Of each of `commands`, run side by side: what it printed, None if it failed or still ran
    TIMEOUT on, and what it said on stderr, None if it still ran.  It ends with all it started."""
    with _asking(commands) as (replies, _):
        return list(replies)


def _start(command, *, pass_fds=()):
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, errors="replace",
                            start_new_session=True, pass_fds=pass_fds)


@contextmanager
def _asking(commands):
    # Drain each pipe as it runs, so a long ssh banner cannot hold up an answer; daemon threads
    # so a background look-up left running never holds Python at exit (ThreadPoolExecutor does).
    deadline, procs = time.monotonic() + TIMEOUT, [_start(command) for command in commands]
    got = [None] * len(procs)

    def read(n, proc):
        try:
            with proc:
                got[n] = True, _answer(proc, deadline)
        except BaseException as exc:
            got[n] = False, exc

    workers = [threading.Thread(target=read, args=(n, proc), daemon=True)
               for n, proc in enumerate(procs)]
    for worker in workers:
        worker.start()

    def replies():
        for n, worker in enumerate(workers):
            worker.join()
            ok, value = got[n]
            if not ok:
                raise value
            yield value
    try:
        yield replies(), deadline
    finally:
        for worker in workers:
            worker.join()


def _backing(deadline):
    # Kernel I/O can outlast SIGKILL and the tick itself. The probe inherits the lock
    # so even a new watch process skips the scan until that probe exits.
    with suppress(OSError, subprocess.TimeoutExpired):
        path = config.STATE / "machine-backing.lock"
        flags = os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(path, flags, 0o600), "wb") as lock:
            config._check_lock(path, os.fstat(lock.fileno()))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            proc = _start(BACKING_PROBE, pass_fds=(lock.fileno(),))
        # Leave time to reap a killed probe. Popen.__exit__ would wait without a limit.
        try:
            return _answer(proc, deadline - 0.1)[0]
        finally:
            for pipe in (proc.stdout, proc.stderr):
                if pipe:
                    pipe.close()
            proc.wait(timeout=max(0, deadline - time.monotonic()))
    return None


def _answer(proc, deadline):
    try:
        out, errors = proc.communicate(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)     # unreaped, it still names its group
        return None, None
    return None if proc.returncode else out, errors


def _said(answer):
    """What the probe answered, by READINGS and those of MAY it gave, or None: it did not
    answer or said too little."""
    said = dict(line.partition(" ")[::2] for line in (answer or "").splitlines())
    try:
        return ({name: kind(said[name]) for name, kind in READINGS.items()}
                | {name: kind(said[name]) for name, kind in MAY.items() if name in said})
    except (KeyError, ValueError):
        return None


def _gb(mb):
    gb = mb / 1024
    return f"{gb:.1f}".removesuffix(".0") + " GB" if gb < 10 else f"{gb:.0f} GB"


def _when(at):
    """Its hour and minute, with its day unless that is today."""
    day = time.localtime(at)
    today = time.localtime(time.time())[:3] == day[:3]
    return time.strftime("%H:%M" if today else f"{day.tm_mday} %b %H:%M", day)
