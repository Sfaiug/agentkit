"""The machines ak may use and what each one is: this one, each `[machines.<ssh alias>]` of
config.toml and the `suite_helper`.  Hidden here: the probe, tools/machine.sh, each tick's on all
of them side by side and one on a machine `c` adds, over ssh but for this one; how ak's ssh
reaches each, with ak's key to those it adds, and the line that makes a new machine one of them,
and how one that ran it is found; and their answers, state/machines.json, the last three days'
checks.
"""

from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
import json
import os
import posixpath
import re
import shlex
import signal
import socket
import subprocess
import time
import urllib.parse

from . import config, gitcall, readings
from . import record as run_record

HERE = "this one"
PROBE = config.REPO / "tools" / "machine.sh"
TIMEOUT = 10        # the seconds a machine that does not answer holds the tick, all of them
SSH = ("ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={TIMEOUT}",
       "-o", "ServerAliveInterval=15")
KEY = "machines-ssh"    # in config.SECRETS: the key pair ak reaches the machines it adds by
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
        said = self.said
        if not said:
            return f"{self.name}: {self.kind} · never answered"
        words = [self.kind, f"{said['system']} {said['processor']}",
                 f"{said['cores']} cores, load {said['load']:.1f}",
                 f"{_gb(said['memory_mb'])}, {_gb(said['free_mb'])} free",
                 f"{_gb(said['disk_free_mb'])} disk free",
                 *(["on power" if said["power"] else "on battery"] if said["battery"] else []),
                 f"last answered {_when(said['at'])}"]
        return f"{self.name}: {' · '.join(words)}"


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


def itself(cfg):
    """The listed machine of `cfg` that is this host, the first helpers leaves out as one, or
    None."""
    record, here = _record(), socket.gethostname()
    return next((name for name in _listed(cfg)
                 if (record.get(name, {}).get("said") or {}).get("name") == here), None)


def _listed(cfg=None):
    """Every machine listed: config.toml's as is, not `config.load`'s, or `cfg`'s."""
    cfg = (config._read_toml(config.HOME / config.CONFIG_NAME) or {}) if cfg is None else cfg
    named = cfg.get("machines")
    names = [*(named if isinstance(named, dict) else ()), config.suite_helper(cfg)]
    return [name for name in dict.fromkeys(names) if name]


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


def max_runs(name, cfg=None):
    """The most model turns `name` runs at once (`[machines."NAME"] max_runs`), or None: no cap."""
    cfg = (config._read_toml(config.HOME / config.CONFIG_NAME) or {}) if cfg is None else cfg
    config._work_in(cfg)
    if name == HERE:
        return None
    named = cfg.get("machines")
    table = named.get(name) if isinstance(named, dict) else None
    return table.get("max_runs") if isinstance(table, dict) else None


def hours(name, until, count):
    """`name`'s `count` hours of readings ending at `until` (readings.hours), this one's those
    `check` kept as the home's."""
    return readings.hours(socket.gethostname() if name == HERE else name, until, count,
                          home=name == HERE)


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
    answers = {name: _said(answer)
               for name, (answer, _) in zip(names, ask([_probe(name) for name in names]))}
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
        return f"{name} is a machine already"
    now = time.time()
    # typing it answers the question ssh would ask of a host key it has not seen: that one is
    # learned, and one it knows otherwise still refused
    [(answer, errors)] = ask([_probe(name, "-o", "StrictHostKeyChecking=accept-new")])
    if not _recorded(name, answer, now):
        last = (errors or "").strip().splitlines()[-1:]     # ssh's own, or the probe's
        return (f"{name} did not answer in {TIMEOUT} seconds" if errors is None
                else f"{name} did not answer" + "".join(f": {line}" for line in last))
    return ""


# The owner, 7 Dec 2026, asked whether a joined Linux machine on their Tailscale network should
# appear by itself while `add a machine` is open: "Leave it as it is".  Enter on the empty
# field stays the one ask: it would save one key on Linux alone, as Tailscale names no Mac's
# user, and would knock at every peer every few seconds for it.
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
        return [], "no Tailscale network here to look through"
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
    return names, "" if names else "no machine on your Tailscale network answered ak's key"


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
        record = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {name: was if isinstance(was.get("said") or {}, dict) else {**was, "said": None}
            for name, was in record.items() if isinstance(was, dict)} \
        if isinstance(record, dict) else {}


def _write(change):
    """`change` the record under its lock: the tick and `add` each read it, change it and write
    it whole, through the one temporary file, so each keeps what the other wrote."""
    with config._record_lock(_path()):
        record = _record()
        change(record)
        temp = _path().with_suffix(".tmp")
        temp.write_text(json.dumps(record) + "\n", encoding="utf-8")
        temp.replace(_path())


def _path():
    return config.STATE / "machines.json"


def ask(commands):
    """Of each of `commands`, run side by side: what it printed, None if it failed or still ran
    TIMEOUT on, and what it said on stderr, None if it still ran.  It ends with all it started.
    Each is read while it runs, so no pipe it fills, as with a long ssh banner, holds it."""
    deadline = time.monotonic() + TIMEOUT
    procs = [subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, errors="replace",
                              start_new_session=True) for command in commands]
    with ThreadPoolExecutor(max(1, len(procs))) as pool:
        return list(pool.map(lambda proc: _answer(proc, deadline), procs))


def _answer(proc, deadline):
    with proc:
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
