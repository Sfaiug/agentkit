"""Opt-in menu helpers whose fake adapters measure each account in initial state/usage.json."""

import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import time

from . import akconfig, clock, fakeadapter
from .akbin import Home
from .akterm import SERVER, Terminal

GLIDE = 0.7                     # motion.GLIDE
COLOURS = {"COLORTERM": "truecolor"}
UPDATE = re.compile(r"\x1b\[\?2026h(.*?)\x1b\[\?2026l", re.S)  # a draw or a frame, whole
ROW = re.compile(r"\x1b\[\d+;\d+H|\x1b\[[JK]|\n")             # where a row of one is written
CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_COPY = ("reset_kinds", "credits", "currency", "plan", "none")


def answer_usage(home):
    """Script each installed fake adapter from initial `state/usage.json`, per configured
    provider and account; return `[(provider, account, frozenset(meter_names))]`."""
    adapters, cache = home.env.get("AGENTKIT_ADAPTER_DIR"), home.path / ".agentkit/state/usage.json"
    if not adapters or not cache.exists():
        return []
    adapter_dir = Path(adapters)
    cfg = akconfig.read(home) if (home.path / ".agentkit/config.toml").exists() else akconfig._SHIPPED
    blob = json.loads(cache.read_text())
    fetched, providers = blob.get("fetched_at") or time.time(), blob.get("providers") or {}
    targets = []
    for provider, prov in providers.items():
        if provider not in cfg["providers"] or not isinstance(prov, dict):
            continue
        harness = next((e["harness"] for e in cfg["models"].values()
                        if e.get("provider") == provider and isinstance(e.get("harness"), str)), None)
        if not harness or not (adapter_dir / f"{harness}.sh").exists():
            continue
        fake = fakeadapter.Adapter(adapter_dir, harness)
        configured = cfg["providers"][provider].get("accounts")
        entries = prov["accounts"].items() if isinstance(prov.get("accounts"), dict) else [("default", prov)]
        for account, record in entries:
            if (configured and account not in configured) or (not configured and account != "default"):
                continue
            if not isinstance(record, dict) or record.get("error"):
                continue
            meters = [m for m in (record.get("meters") or ())
                      if isinstance(m, dict) and isinstance(m.get("name"), str)
                      and type(m.get("used")) in (int, float)]
            if not meters:
                continue
            measured = record.get("measured_at") or record.get("fetched_at") or record.get("probed_at") or fetched
            payload = {"meters": meters, "error": None, "resets": record.get("resets", 0),
                       "measured_at": measured, **{k: record[k] for k in _COPY if k in record}}
            fake.answer("usage", json.dumps(payload), account=account, provider=provider)
            targets.append((provider, account, frozenset(m["name"] for m in meters)))
    return targets


def _measured(home, targets):
    try:
        providers = json.loads((home.path / ".agentkit/state/usage.json").read_text())["providers"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    for provider, account, meters in targets:
        prov = providers.get(provider)
        rec = (prov["accounts"].get(account) if isinstance(prov, dict)
               and isinstance(prov.get("accounts"), dict) else prov if account == "default" else None)
        if (not isinstance(rec, dict) or rec.get("probe_error")
                or not isinstance(rec.get("probed_meters"), dict)
                or not meters <= set(rec["probed_meters"])):
            return False
    return True


def measured(home):
    """`measured_menu`'s two waits as one, for `akterm.models_page`'s `menu`."""
    targets = answer_usage(home)
    return lambda screen: _measured(home, targets) and "esc leave" in screen


def measured_menu(case, home, *args, size=(100, 40), env=None, ready="esc leave", **kw):
    """Open `Terminal(home, ...)` with fake adapters answering initial `usage.json`, register
    pane cleanup on `case`, wait for `probed_meters` without `probe_error`, and wait for `ready`."""
    targets = answer_usage(home)
    term = Terminal(home, *args, size=size, env=env, **kw)
    if case is not None:
        (case.addClassCleanup if isinstance(case, type) else case.addCleanup)(
            home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
    if targets:
        term.wait(lambda _: _measured(home, targets))
    if ready is not None:
        term.wait(ready)
    return term


def pipe(case, home, term):
    term.raw = home.root / f"raw{term.pane.strip('%')}"
    named = shlex.quote(str(term.raw)).replace("%", "%%").replace("#", "##")
    piped = home.tmux("pipe-pane", "-O", "-t", term.pane, f"cat >>{named}", server=SERVER)
    case.assertEqual(piped.code, 0, piped.err)
    return term


def _rows(term, since=0, raw=False):
    out = (term.raw.read_bytes()[since:] if term.raw.exists() else b"").decode("utf-8", "replace")
    return [row if raw else CSI.sub("", row)
            for update in UPDATE.findall(out) for row in ROW.split(update)]


def after(case, term, said, since=0):
    deadline = time.monotonic() + 30
    while not any(said in row for row in _rows(term, since)):
        case.assertLess(time.monotonic(), deadline, term.screen())
        time.sleep(0.03)
    rows = _rows(term, since)
    return rows[next(n for n, row in enumerate(rows) if said in row):]


class MovingMeters:
    """Shared two-login Claude fixture and piped terminal helpers for meter motion tests."""

    START_CLOCK, DEFAULT_TWO = 1000.0, 70
    pipe, after, rows = pipe, after, staticmethod(_rows)

    def home(self, one=80, two=None):
        """A Home whose two Claude logins have `one` and `two` percent left, 0 spent."""
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass")
        akconfig.write(home, {"fable": "claude"}, providers={
            "anthropic": {"mode": "subscription", "accounts": ["default", "two"]}})
        clock.standing(home, "AK_MOTION_CLOCK", getattr(self, "START_CLOCK", 1000.0))
        self.read(home, one, getattr(self, "DEFAULT_TWO", 70) if two is None else two)
        return home

    def read(self, home, one, two=None, *, resets=()):
        """`one` and `two` left, written whole under the cache's lock."""
        two, held = getattr(self, "DEFAULT_TWO", 70) if two is None else two, dict(resets)

        def login(name, left):
            week = {"name": "weekly", "used": 100 - left, "window_secs": 604800,
                    **({"resets_at": time.time() + 2 * 86400} if not left else {})}
            return {"meters": [week], "error": None, "probed_at": time.time(),
                    **({"resets": held[name]} if name in held else {})}
        cache = home.path / ".agentkit/state/usage.json"
        with open(cache.with_suffix(".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            home.write(".agentkit/state/usage.new", {"fetched_at": time.time(), "providers": {
                "anthropic": {"accounts": {"default": login("default", one),
                                           "two": login("two", two)}}}})
            os.replace(cache.with_name("usage.new"), cache)

    def at(self, home, seconds):
        moment = Path(home.env["AK_MOTION_CLOCK"])
        moment.with_suffix(".new").write_text(repr(seconds))
        moment.with_suffix(".new").replace(moment)

    def opened(self, home, size=(100, 40), env=COLOURS):
        return pipe(self, home, measured_menu(self, home, size=size, env=env))

    def drawn(self, term, said):
        return after(self, term, said, 0)

    def line(self, term, colours=False):
        line, = [line for line in term.screen(colours=True).splitlines()
                 if all(label in CSI.sub("", line) for label in ("Claude I ", "Claude II"))]
        return line if colours else CSI.sub("", line)
