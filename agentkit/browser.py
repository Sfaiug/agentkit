"""`ak browser`: the server's one shared, logged-in Chromium, and the desktop it draws on.

The stack itself predates this module and is not run by it: five system units hold an Xvfb
display `:99`, a window manager, a Chromium whose profile carries the owner's real logins, an
x11vnc on loopback and a noVNC that listens on Tailscale or loopback.  What was missing
was a way in.  This is it, and it is deliberately thin:

  status         is everything down there reachable, and how many tabs are open
  login          the URL and password the owner needs to sign a site in, by hand, once
  mcp-register   point every harness that can take them at that browser and that desktop
  install        stand the stack up on a machine that has none; verify on the one that has

Nothing here restarts Chromium.  Its profile is the logins: a restart costs whatever a site
had not yet flushed, and a re-login the owner has to sit through.  `login` restarts x11vnc and
only x11vnc, and only when it had to mint a new password.

The browser reaches the harnesses through one shared `@playwright/mcp` process, not one per
session: `browser-bridge-mcp.service` holds `--cdp-endpoint` without `--isolated`, which is the
profile's own default context, where the cookies are, and `--shared-browser-context`, so every
seat over HTTP stays in that same logged-in context.  Each harness's plugin registers its
`http://localhost:8931/mcp` endpoint in that harness's own config (`register_mcp`).  The
desktop reaches them through `tools/desktop-mcp.py`, whose xdotool calls land on the same
`:99`.
"""

import ctypes
import ctypes.util
import fcntl
import json
import os
import pwd
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

from . import command_help, config, harness

BRIDGE = Path.home() / ".local/share/browser-bridge"     # the stack's own directory
PAYLOAD = config.REPO / "browser"                        # its copy in here, for a fresh machine
__path__ = [str(PAYLOAD)]  # Resolve agentkit.browser.bootstrap here even beside a project's browser.py.
DESKTOP = config.REPO / "tools" / "desktop-mcp.py"
DISPLAY = ":99"
CDP = "http://127.0.0.1:9222"
UNITS = tuple(f"browser-bridge-{part}.service"
              for part in ("xvfb", "openbox", "chromium", "x11vnc", "novnc"))
UNIT_DIR = Path("/etc/systemd/system")
PACKAGES = ("chromium", "xvfb", "openbox", "x11vnc", "novnc", "websockify",
            "xdotool", "imagemagick")
NOVNC_HTML = Path("/usr/share/novnc/vnc.html")
WEBSOCKIFY_BIN = Path("/usr/bin/websockify")
PAYLOAD_FILES = ("bridge.py", "install.sh", "prepare-profile.py", "wait-ready.py",
                 "stop-chromium.py", "requirements.txt")
CREDENTIALS = {"SECRET": "browser-bridge-vnc.txt",       # the password as text, for the owner
               "LEGACY": "browser-bridge-vnc",           # what the stack's installer wrote
               "RFBAUTH": "browser-bridge-vnc.rfbauth"}  # the same password, as x11vnc wants it
PASSWORD_LENGTH = 16          # noVNC takes all of it; classic VNC auth uses the first eight
CDP_TIMEOUT = 4
APT_CAP = 15 * 60
PLAYWRIGHT_MCP_VERSION = "0.0.82"   # pinned 28 Sep 2026; `ak browser install` puts this one
                                    # into the bridge directory, once, and no session fetches another
MCP_HOST = "localhost"               # loopback only, like the CDP it attaches to; the name,
                                    # not the IP: the server's DNS-rebinding allowlist answers
                                    # 403 to Host 127.0.0.1 and 200 to localhost
MCP_PORT = 8931
MCP_URL = f"http://{MCP_HOST}:{MCP_PORT}/mcp"
MCP_UNIT = "browser-bridge-mcp.service"
HOST_PORT = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3}|\[[0-9A-Fa-f:]+\]):(\d{1,5})$")

_self = sys.modules[__name__]   # browser.SECRET and the rest, as this module reads them too


# browser.SECRET and the other credential files live in config.SECRETS as it is when read, as
# config's own places do: a test that moves config.HOME alone never reaches the owner's password.
def __getattr__(name):
    if name in CREDENTIALS:
        return config.SECRETS / CREDENTIALS[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def say(message):
    print(message, flush=True)


def mcp_dir():
    """Where the pinned Playwright MCP package lives: beside the profile, not in npm-global."""
    return BRIDGE / "mcp"


def servers():
    """The two MCP servers a harness is pointed at: the shared browser by its URL, the desktop
    as the command that serves it.  {name: {"url": …} or {"command", "args", "env"}}."""
    return {"browser": {"url": MCP_URL},
            "desktop": {"command": sys.executable, "args": [str(DESKTOP)], "env": mcp_env()}}


def mcp_env():
    return {"DISPLAY": DISPLAY, "XAUTHORITY": str(BRIDGE / "Xauthority")}


# --- reading the running stack ---------------------------------------------


def systemctl(args, sudo=False, cap=120):
    """Run systemctl and return (returncode, stdout); (None, "") where there is none."""
    if shutil.which("systemctl") is None:
        return None, ""
    cmd = (["sudo", "-n"] if sudo else []) + ["systemctl"] + args
    try:
        proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=cap, env=config.child_env())
    except subprocess.TimeoutExpired:
        raise config.Error(f"systemctl {' '.join(args)} did not return within {cap}s") from None
    except OSError as exc:
        raise config.Error(f"cannot run systemctl: {exc}") from None
    if sudo and proc.returncode != 0 and "password" in (proc.stderr or "").lower():
        raise config.Error("sudo asked for a password; this needs passwordless sudo")
    return proc.returncode, proc.stdout


def unit_states():
    """{unit: "active (running)" | "inactive (dead)" | "absent"}, or None off systemd."""
    code, out = systemctl(["show", "--no-pager",
                           "--property=Id", "--property=LoadState",
                           "--property=ActiveState", "--property=SubState", *UNITS])
    if code is None:
        return None
    blocks, current = {}, {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if current.get("Id"):
                blocks[current["Id"]] = current
            current = {}
            continue
        key, _, value = line.partition("=")
        current[key] = value
    states = {}
    for unit in UNITS:
        block = blocks.get(unit)
        if block is None or block.get("LoadState") in (None, "not-found", "masked"):
            states[unit] = "absent"
        else:
            states[unit] = f"{block.get('ActiveState', '?')} ({block.get('SubState', '?')})"
    return states


def cdp(path):
    """One CDP HTTP read.  Raises OSError/ValueError when the browser is not there."""
    # Load urllib.request here so commands that never talk to CDP pay none of http.client/ssl.
    import urllib.request
    with urllib.request.urlopen(CDP + path, timeout=CDP_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def tabs():
    """The open pages, newest CDP order, excluding iframes and browser chrome."""
    return [target for target in cdp("/json/list") if target.get("type") == "page"]


def tab_idle_minutes():
    """Minutes a tab may go unused before the watch tick closes it."""
    try:
        value = int(os.environ.get("AK_BROWSER_TAB_IDLE_MIN", 60))
    except (TypeError, ValueError):
        return 60
    return value if value > 0 else 60


def tab_cap():
    """How many open tabs the watch tick tolerates before closing the oldest."""
    try:
        value = int(os.environ.get("AK_BROWSER_TAB_CAP", 12))
    except (TypeError, ValueError):
        return 12
    return value if value >= 1 else 12


def tab_records_path():
    return config.STATE / "browser-tabs.json"


def idle_word(seconds):
    """`idle 12m` / `idle 3h` for a tab unused that long."""
    if seconds >= 3600:
        return f"idle {int(seconds // 3600)}h"
    return f"idle {int(seconds // 60)}m"


def close_tab(target_id):
    """Close one tab through CDP's HTTP endpoint.  Raises when it does not close."""
    import urllib.request
    with urllib.request.urlopen(CDP + "/json/close/" + target_id,
                               timeout=CDP_TIMEOUT) as response:
        response.read()


def _write_tabs(stored):
    config.ensure_dirs()
    tmp = tab_records_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")
    tmp.replace(tab_records_path())


def _read_tabs():
    try:
        stored = json.loads(tab_records_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _owned(record, *, run=None, session=None, runs=()):
    """Whether this record's opener is the run or the seat being closed.

    No opener, or an opener we cannot read, is not owned: the idle rule decides it.
    """
    opener = record.get("opener") if isinstance(record, dict) else None
    if not isinstance(opener, dict):
        return False
    owned_runs = {item for item in runs if isinstance(item, str) and item}
    if isinstance(run, str) and run:
        owned_runs.add(run)
    if opener.get("run") in owned_runs:
        return True
    return bool(session) and opener.get("session") == session


def close_owned(*, run=None, session=None, runs=()):
    """Close tabs this run or seat opened. Tabs with no recorded opener stay put.

    Best effort, and it never calls CDP when nothing in the record matches: a stop
    must not depend on the browser being up. Returns the ids that actually closed.
    """
    stored = _read_tabs()
    victims = [target_id for target_id, record in stored.items()
               if isinstance(target_id, str)
               and _owned(record, run=run, session=session, runs=runs)]
    if not victims:
        return []
    closed = []
    for target_id in victims:
        try:
            close_tab(target_id)
        except Exception:
            continue
        closed.append(target_id)
    if not closed:
        return []
    remaining = {target_id: record for target_id, record in stored.items()
                 if target_id not in closed}
    try:
        _write_tabs(remaining)
    except (OSError, ValueError):
        return closed
    return closed


def tidy(log, now=None):
    """Close the tabs nobody has used, once per watch tick.  Never the browser.

    A tab whose url and title have not changed for AK_BROWSER_TAB_IDLE_MIN minutes
    (default 60) is closed, unless it is the most recently changed tab; past
    AK_BROWSER_TAB_CAP open tabs (default 12) the oldest by last change go too.
    The last remaining tab never closes, and frames and workers are never touched.
    Best effort: an unreachable or malformed CDP answer costs nothing, a failed
    close is skipped, and at most the one closing line is logged.
    """
    try:
        _tidy(log, time.time() if now is None else now)
    except Exception:
        return


def _tidy(log, now):
    current = tabs()
    if not isinstance(current, list):
        return
    pages = []
    for target in current:
        if not isinstance(target, dict) or not isinstance(target.get("id"), str):
            return
        pages.append(target)
    stored = _read_tabs()
    updated = {}
    for target in pages:
        target_id = target["id"]
        url = target.get("url") if isinstance(target.get("url"), str) else ""
        title = target.get("title") if isinstance(target.get("title"), str) else ""
        old = stored.get(target_id)
        if (isinstance(old, dict) and old.get("url") == url and old.get("title") == title
                and isinstance(old.get("last_change"), (int, float))
                and not isinstance(old.get("last_change"), bool)):
            updated[target_id] = old
        else:
            first = old.get("first_seen") if isinstance(old, dict) else None
            if not isinstance(first, (int, float)) or isinstance(first, bool):
                first = now
            record = {"first_seen": first, "last_change": now, "url": url, "title": title}
            # The idle clock resets when the page changes; who opened it does not.
            if isinstance(old, dict) and isinstance(old.get("opener"), dict):
                record["opener"] = old["opener"]
            updated[target_id] = record
    # tabs() is newest CDP order, so on equal last_change the earlier list entry is the
    # more recently used one; the cap rule then never spends a live tab on a coin toss.
    order = {target["id"]: index for index, target in enumerate(pages)}
    victims = set()
    if len(pages) > 1:
        newest = max(updated,
                     key=lambda tid: (updated[tid]["last_change"], -order[tid]))
        idle_for = tab_idle_minutes() * 60
        for target_id, record in updated.items():
            if target_id != newest and now - record["last_change"] >= idle_for:
                victims.add(target_id)
        if len(pages) > tab_cap():
            oldest = sorted(updated,
                            key=lambda tid: (updated[tid]["last_change"], -order[tid]))
            for target_id in oldest[:len(pages) - tab_cap()]:
                victims.add(target_id)
        if len(victims) >= len(pages):
            victims.discard(newest)
    closed = []
    for target_id in sorted(victims,
                            key=lambda tid: (updated[tid]["last_change"], -order[tid])):
        try:
            close_tab(target_id)
        except Exception:
            continue
        closed.append(target_id)
    if closed:
        names = [((updated[target_id].get("title") or "").strip() or "(untitled)")[:40]
                 for target_id in closed[:3]]
        log(f"browser: closed {len(closed)} idle tabs ({len(pages)} → {len(pages) - len(closed)}): "
            f"{', '.join(names)}")
    remaining = {target_id: record for target_id, record in updated.items()
                 if target_id not in closed}
    try:
        _write_tabs(remaining)
    except (OSError, ValueError):
        return


def novnc_url():
    """The address websockify was told to listen on, read from the unit that runs it.

    In ak's unit the listener comes first, followed by the VNC address it proxies.
    """
    for path in (UNIT_DIR / "browser-bridge-novnc.service",
                 PAYLOAD / "systemd" / "browser-bridge-novnc.service"):
        try:
            text = path.read_text()
        except OSError:
            continue
        for line in text.splitlines():
            if not line.startswith("ExecStart="):
                continue
            for token in line.split():
                if HOST_PORT.match(token):
                    return f"http://{token}/vnc.html?autoconnect=1&resize=remote"
    return None


def desktop_tools():
    """Which of the desktop's two outside dependencies are on this machine."""
    have_import = shutil.which("import") or shutil.which("magick")
    return shutil.which("xdotool"), have_import


# --- status -----------------------------------------------------------------


def status(argv):
    if argv:
        raise config.Error(f"ak browser status takes no arguments; got {' '.join(argv)}")
    healthy, states = True, unit_states()
    if states is None:
        say("units      no systemd on this machine; the stack lives on the server")
        say("mcp        no systemd on this machine; the shared server lives on the server")
    else:
        for unit, state in states.items():
            say(f"  {unit:<32} {state}")
        if all(state == "absent" for state in states.values()):
            say("units      none installed here; `ak browser install` puts them in")
        elif any(not state.startswith("active") for state in states.values()):
            healthy = False
        if mcp_active():
            say(f"mcp        {MCP_URL} active ({MCP_UNIT})")
        else:
            say(f"mcp        {MCP_URL} not active; `ak browser install` sets it up")
            if any(state != "absent" for state in states.values()):
                healthy = False
    from http.client import HTTPException
    try:
        version = cdp("/json/version")
        open_tabs = tabs()
    except (OSError, ValueError, urllib.error.URLError, HTTPException) as exc:
        # HTTPException text (e.g. BadStatusLine) can hold raw wire bytes including CRLF.
        reason = (type(exc).__name__ if isinstance(exc, HTTPException)
                  else getattr(exc, "reason", exc))
        say(f"cdp        {CDP} unreachable ({reason})")
        # Not a failure where nothing is installed: that is a Mac, and it never had a browser.
        if states and any(state != "absent" for state in states.values()):
            healthy = False
    else:
        say(f"cdp        {CDP} reachable, {version.get('Browser', 'unknown build')}")
        say(f"tabs       {len(open_tabs)} open (cap {tab_cap()}; a tab idle "
            f"{tab_idle_minutes()} min is closed by ak watch)")
        try:
            stored = json.loads(tab_records_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        if not isinstance(stored, dict):
            stored = {}
        moment = time.time()
        for target in open_tabs:
            title = (target.get("title") or "").strip() or "(untitled)"
            record = stored.get(target.get("id"))
            changed = record.get("last_change") if isinstance(record, dict) else None
            if not isinstance(changed, (int, float)) or isinstance(changed, bool) \
                    or changed > moment:
                changed = moment
            say(f"  {title[:60]:<60} {target.get('url', '')[:80]} {idle_word(moment - changed)}")
    xdotool, imagemagick = desktop_tools()
    missing = [name for name, found in (("xdotool", xdotool), ("imagemagick", imagemagick))
               if not found]
    say(f"desktop    DISPLAY={DISPLAY}"
        + (f", missing {', '.join(missing)}" if missing else ", xdotool and import present"))
    url = novnc_url()
    say(f"novnc      {url}" if url else
        "novnc      no address recorded; the noVNC unit is not installed here")
    return 0 if healthy else 1


# --- login ------------------------------------------------------------------


def plaintext():
    """The VNC password as text, from either name the stack has used, or None."""
    for path in (_self.SECRET, _self.LEGACY):
        try:
            found = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if found:
            return found
    return None


def store_rfbauth(password):
    """Write x11vnc's authentication file the way the stack's own installer does.

    Through libvncserver, not `x11vnc -storepasswd`, because that one takes the password as a
    command-line argument, where every process on the box can read it.
    """
    library = ctypes.util.find_library("vncserver")
    if library is None:
        raise config.Error("libvncserver is not on this machine, so the x11vnc password file "
                           "cannot be written; install x11vnc first")
    store = ctypes.CDLL(library).rfbEncryptAndStorePasswd
    store.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    store.restype = ctypes.c_int
    # `.rfbauth.tmp`, not `.with_suffix`, which would drop the suffix and land on the
    # name `mint` uses for the plaintext a line earlier.
    rfbauth = _self.RFBAUTH
    temp = rfbauth.with_name(rfbauth.name + ".tmp")
    try:
        if store(password.encode(), os.fsencode(temp)) != 0:
            raise config.Error("libvncserver would not write the x11vnc password file")
        temp.chmod(0o600)
        temp.replace(rfbauth)
    finally:
        temp.unlink(missing_ok=True)


def mint():
    """A new password, in both forms, with x11vnc restarted onto it.

    Only reached when the plaintext is gone: either the rfbauth file is all that survived, and
    nobody can read a password out of it, or this is a machine with neither.
    """
    password = "".join(secrets.choice(string.ascii_letters + string.digits)
                       for _ in range(PASSWORD_LENGTH))
    config.ensure_dirs()
    secret = _self.SECRET
    temp = secret.with_name(secret.name + ".tmp")
    temp.write_text(password + "\n", encoding="utf-8")
    temp.chmod(0o600)
    temp.replace(secret)
    store_rfbauth(password)
    states = unit_states() or {}
    if states.get("browser-bridge-x11vnc.service", "absent") != "absent":
        code, _ = systemctl(["restart", "browser-bridge-x11vnc.service"], sudo=True)
        if code != 0:
            raise config.Error("wrote a new VNC password but could not restart "
                               "browser-bridge-x11vnc.service; the old password is still live")
        say("x11vnc restarted onto a new password; Chromium and its tabs were not touched")
    return password


def login(argv):
    if argv:
        raise config.Error(f"ak browser login takes no arguments; got {' '.join(argv)}")
    url = novnc_url()
    if url is None:
        raise config.Error("no noVNC address on this machine; run `ak browser install` on the "
                           "server, or read it there with `ak browser status`")
    password = plaintext()
    if password is None:
        if _self.RFBAUTH.exists():
            say(f"{_self.RFBAUTH.name} is here but the plaintext is not, and it cannot be read back "
                "out; minting a new password")
        password = mint()
    say(f"open      {url}")
    say(f"password  {password}")
    if url.startswith("http://127.0.0.1:"):
        access = ("noVNC is listening locally on this server. Use localhost or an SSH port forward. "
                  "For tailnet access, run `sudo tailscale up` and bind noVNC to the server's "
                  "Tailscale address.")
    else:
        access = "Only Tailscale reaches this address."
    say("Sign the site in inside that window, finishing any 2FA or bot check yourself.  The "
        f"session stays in the shared profile and every agent then sees it.  {access}")
    return 0


# --- mcp-register -----------------------------------------------------------


def mcp_register(argv):
    """Write the registration, and only the registration: no download, no service setup.

    The shared server is set up once by `ak browser install`; this only points the harnesses
    at it, so registering stays an offline, local edit on any machine.
    """
    if argv:
        raise config.Error(f"ak browser mcp-register takes no arguments; got {' '.join(argv)}")
    if not DESKTOP.exists():
        raise config.Error(f"{DESKTOP} is missing; this checkout is incomplete")
    unregistered, refused = [], []
    for name, _ in config.manifests():
        try:
            done = harness.load(name).register_mcp(servers())
        except config.Error as exc:     # one harness's own file never costs the others theirs
            refused.append(f"{name} not registered: {exc}")
            continue
        if done:
            say(f"{name:<11} {done}")
        else:
            unregistered.append(name)
    if unregistered:
        say(f"not registered, their plugins write no MCP entry: {', '.join(unregistered)}; "
            "browser/bridge.py and tools/desktop-mcp.py --cli need none")
    say(f"{'browser':<11} one shared server at {MCP_URL} ({MCP_UNIT}); "
        "`ak browser install` sets it up")
    if refused:
        raise config.Error("; ".join(refused))
    return 0


# --- install ----------------------------------------------------------------


def vendor():
    """Take the running stack's files into the repo, once, so a fresh machine can be rebuilt.

    Only ever a copy inwards: the machine that has the stack is the source of truth for it,
    and a file already committed here is never overwritten from a box that may have drifted.
    """
    have = [name for name in PAYLOAD_FILES if (PAYLOAD / name).exists()]
    units = {path.name for path in (PAYLOAD / "systemd").glob("*.service")} \
        if (PAYLOAD / "systemd").is_dir() else set()
    if len(have) == len(PAYLOAD_FILES) and set(UNITS) <= units:
        return f"already in {PAYLOAD.relative_to(config.REPO)}/"
    if not BRIDGE.is_dir():
        return f"incomplete in {PAYLOAD.relative_to(config.REPO)}/ and no stack here to copy from"
    copied = []
    (PAYLOAD / "systemd").mkdir(mode=0o755, parents=True, exist_ok=True)
    for source, target in ([(BRIDGE / n, PAYLOAD / n) for n in PAYLOAD_FILES]
                           + [(BRIDGE / "systemd" / u, PAYLOAD / "systemd" / u) for u in UNITS]):
        if target.exists() or not source.exists():
            continue
        try:
            shutil.copyfile(source, target)
            target.chmod(0o755 if target.suffix == ".sh" or target.name == "bridge.py" else 0o644)
        except OSError as exc:
            raise config.Error(f"cannot copy {source} into the repo: {exc}") from None
        copied.append(target.name)
    return f"copied {len(copied)} file(s) into {PAYLOAD.relative_to(config.REPO)}/" if copied \
        else f"incomplete in {PAYLOAD.relative_to(config.REPO)}/ and the stack has no more to give"


def missing_packages(manager=...):
    """The browser packages still needed, or None without a supported package manager."""
    from .browser import bootstrap
    manager = bootstrap.pkg_manager() if manager is ... else manager
    if manager is None:
        return None
    if manager != "apt":
        try:
            return bootstrap.pkg_missing(manager, PACKAGES, NOVNC_HTML, WEBSOCKIFY_BIN, config.child_env())
        except (OSError, subprocess.SubprocessError) as exc:
            raise config.Error(f"cannot check browser packages: {exc}") from None
    missing = []
    for package in PACKAGES:
        try:
            proc = subprocess.run(["dpkg-query", "-W", "-f=${Status}", package],
                                  capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=60, env=config.child_env())
        except (OSError, subprocess.TimeoutExpired):
            raise config.Error(f"cannot ask dpkg about {package}") from None
        if "install ok installed" not in proc.stdout:
            missing.append(package)
    return missing


def apt_install(packages):
    for cmd in (["sudo", "-n", "apt-get", "update"],
                ["sudo", "-n", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install",
                 "-y", "--no-install-recommends", *packages]):
        try:
            proc = subprocess.run(cmd, timeout=APT_CAP, env=config.child_env())
        except subprocess.TimeoutExpired:
            raise config.Error(f"{' '.join(cmd[:4])} did not finish within {APT_CAP}s") from None
        except OSError as exc:
            raise config.Error(f"cannot run apt-get: {exc}") from None
        if proc.returncode != 0:
            raise config.Error(f"{' '.join(cmd[:5])} exited {proc.returncode}")


def mcp_package_version(root=None):
    """The installed Playwright MCP version, or None when it is not there."""
    package = (mcp_dir() if root is None else root) / "node_modules" / "@playwright" / "mcp"
    if not (package / "cli.js").is_file():
        return None
    try:
        text = (package / "package.json").read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        version = json.loads(text).get("version")
    except ValueError:
        return None
    return version if isinstance(version, str) else None


def _remove_tree(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def ensure_mcp_package(mark_pending=None):
    """Put the pinned package into the bridge directory, once, via a clean staging tree."""
    if mcp_package_version() == PLAYWRIGHT_MCP_VERSION:
        return "already installed"
    if shutil.which("npm") is None:
        raise config.Error("npm is not installed here, so the browser MCP server cannot be "
                           "installed; install node first")
    target = mcp_dir()
    stage = target.with_name(f"{target.name}.new")
    old = target.with_name(f"{target.name}.old")
    try:
        _remove_tree(stage)
        stage.mkdir(mode=0o700, parents=True)
    except OSError as exc:
        raise config.Error(f"cannot prepare {stage}: {exc}") from None
    cmd = ["npm", "install", "--prefix", str(stage), "--save-exact",
           f"@playwright/mcp@{PLAYWRIGHT_MCP_VERSION}"]
    try:
        try:
            proc = subprocess.run(cmd, timeout=APT_CAP, env=config.child_env())
        except subprocess.TimeoutExpired:
            raise config.Error(f"npm install did not finish within {APT_CAP}s") from None
        except OSError as exc:
            raise config.Error(f"cannot run npm: {exc}") from None
        if proc.returncode != 0:
            raise config.Error(f"npm install exited {proc.returncode}")
        if mcp_package_version(stage) != PLAYWRIGHT_MCP_VERSION:
            raise config.Error("npm reported success but the pinned Playwright MCP package "
                               "is still missing")
        if mark_pending is not None:
            mark_pending()
        try:
            _remove_tree(old)
            if target.exists() or target.is_symlink():
                target.rename(old)
            try:
                stage.rename(target)
            except OSError:
                if ((old.exists() or old.is_symlink())
                        and not (target.exists() or target.is_symlink())):
                    old.rename(target)
                raise
        except OSError as exc:
            raise config.Error(f"cannot place {target}: {exc}") from None
        try:
            _remove_tree(old)
        except OSError:
            pass
    finally:
        try:
            _remove_tree(stage)
        except OSError:
            pass
    return "installed"


def render_mcp_unit():
    """The shared server's unit, rendered from the payload template for this account.

    The node executable is the one on PATH here, validated now: the unit would otherwise
    name a /usr/bin/node a machine with its node elsewhere does not have, and the server
    it just installed would never start.
    """
    try:
        template = (PAYLOAD / "systemd" / MCP_UNIT).read_text(encoding="utf-8")
    except OSError as exc:
        raise config.Error(f"cannot read the {MCP_UNIT} template: {exc}") from None
    node = shutil.which("node")
    if node is None:
        raise config.Error("node is not installed here, so the browser MCP server cannot run; "
                           "install node first")
    account = pwd.getpwuid(os.getuid())
    values = {"USER": account.pw_name, "HOME": account.pw_dir,
              "TARGET": str(BRIDGE), "HOST": socket.gethostname(), "NODE": node}
    for key, value in values.items():
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise config.Error(f"{key}: control characters cannot be used in a systemd unit")
    lines = []
    for line in template.splitlines(keepends=True):
        def replace(match):
            value = values[match[1]].replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
            return value.replace("$", "$$") if line.startswith("Exec") else value
        lines.append(re.sub(r"@([A-Z0-9_]+)@", replace, line))
    return "".join(lines)


def mcp_active():
    """Whether the shared server's unit is active, or None where there is no systemd."""
    code, out = systemctl(["is-active", MCP_UNIT])
    if code is None:
        return None
    return code == 0 and out.strip() == "active"


def sudo_run(cmd, what):
    try:
        proc = subprocess.run(cmd, timeout=APT_CAP, env=config.child_env())
    except subprocess.TimeoutExpired:
        raise config.Error(f"{' '.join(cmd[:4])} did not finish within {APT_CAP}s") from None
    except OSError as exc:
        raise config.Error(f"cannot run {' '.join(cmd[:3])}: {exc}") from None
    if proc.returncode != 0:
        raise config.Error(f"{what} exited {proc.returncode}")
    return proc


def installed_owner(unit):
    """(present, user, host) for an installed unit, drop-ins included.

    Read through `systemctl cat`, like the stack's own installer, so a drop-in override of
    User is not missed; the plain file is the fallback.  Absent units report no owner, and
    a unit systemd knows but neither read can show refuses loudly instead of reading as
    absent: replacing a unit nobody inspected could take a foreign browser.
    """
    code, out = systemctl(["cat", "--no-pager", unit])
    if code == 0 and out.strip():
        text = out
    else:
        try:
            text = (UNIT_DIR / unit).read_text(encoding="utf-8")
        except OSError:
            if code is None:
                return False, None, None
            _, state = systemctl(["show", "--property=LoadState", "--value", unit])
            if state.strip() != "not-found":
                raise config.Error(f"cannot inspect {unit}; existing browser stack "
                                   "left untouched")
            return False, None, None
    user, host, section = None, None, ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped
        if (section == "[Service]" and not stripped.startswith(("#", ";"))
                and "=" in stripped):
            key, _, value = stripped.partition("=")
            if key.strip() == "User":
                user = value.strip().strip('"')
        if host is None:
            match = re.match(r"# Browser bridge host: (.+)$", stripped)
            if match:
                host = match[1]
    return True, user, host


def setup_refusal():
    """Why setup must not mutate this machine, or None when it may proceed.

    Before every setup mutation: a sandbox HOME would render a machine-wide unit pointing
    into a throwaway directory, and a stack owned by another account or host is left to
    its owner, browser packages included.
    """
    account = pwd.getpwuid(os.getuid())
    if Path.home().resolve() != Path(account.pw_dir).resolve():
        return "sandbox HOME cannot install system units"
    here = socket.gethostname()
    for unit in (*UNITS, MCP_UNIT):
        present, user, host = installed_owner(unit)
        if not present:
            continue
        if user != account.pw_name:
            return f"{unit} belongs to another account, left untouched"
        if host is not None and host != here:
            return f"{unit} belongs to another host, left untouched"
    return None


def _install_mcp_unit(rendered, mark_pending):
    """Replace the system unit via a sibling temp file so a cut copy never leaves a partial unit."""
    staged = BRIDGE / "rendered-units" / MCP_UNIT
    try:
        staged.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staged.write_text(rendered, encoding="utf-8")
        staged.chmod(0o600)
    except OSError as exc:
        raise config.Error(f"cannot stage {MCP_UNIT}: {exc}") from None
    tmp = UNIT_DIR / f".{MCP_UNIT}.tmp"
    try:
        sudo_run(["sudo", "-n", "install", "-m", "644", str(staged), str(tmp)],
                 f"install {MCP_UNIT}")
        mark_pending()
        sudo_run(["sudo", "-n", "mv", "-f", str(tmp), str(UNIT_DIR / MCP_UNIT)],
                 f"install {MCP_UNIT}")
    except BaseException:
        try:
            if tmp.is_symlink() or tmp.exists():
                subprocess.run(["sudo", "-n", "rm", "-f", str(tmp)],
                               timeout=APT_CAP, env=config.child_env())
        except (OSError, subprocess.SubprocessError):
            pass
        raise


def ensure_mcp_service():
    """Set the shared server up once: pinned package, unit, enabled and active.

    Idempotent: when the pinned version is installed, the unit on disk matches the template
    and the unit is active, nothing runs but the read-only checks.  Never restarts a running
    server it did not change, so seats keep their tabs.  Under a sandbox HOME, or beside a
    stack that belongs to another account or host, nothing is installed or restarted at all:
    the machine-wide unit must not point into a throwaway HOME or onto a foreign browser.
    """
    if shutil.which("systemctl") is None:
        return "no systemd on this machine; nothing to set up"
    refused = setup_refusal()
    if refused is not None:
        return refused
    rendered = render_mcp_unit()
    try:
        BRIDGE.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_file = (BRIDGE / "mcp.lock").open("a", encoding="utf-8")
    except OSError as exc:
        raise config.Error(f"cannot lock {MCP_UNIT}: {exc}") from None
    with lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            installed = (UNIT_DIR / MCP_UNIT).read_text(encoding="utf-8")
        except OSError:
            installed = None
        # Stays from committing a package or unit swap until systemd runs the new server.
        pending = BRIDGE / "mcp.pending"
        need_package = mcp_package_version() != PLAYWRIGHT_MCP_VERSION
        need_unit = installed != rendered
        changed = need_package or need_unit or pending.exists()
        if changed:
            def mark_pending():
                try:
                    pending.write_text("", encoding="utf-8")
                    pending.chmod(0o600)
                except OSError as exc:
                    raise config.Error(f"cannot record {MCP_UNIT} update: {exc}") from None

            if need_package:
                ensure_mcp_package(mark_pending)
            if need_unit:
                _install_mcp_unit(rendered, mark_pending)
            code, _ = systemctl(["daemon-reload"], sudo=True)
            if code != 0:
                raise config.Error(f"systemctl daemon-reload exited {code}")
        code, out = systemctl(["is-enabled", MCP_UNIT])
        if not (code == 0 and out.strip() == "enabled"):
            code, _ = systemctl(["enable", MCP_UNIT], sudo=True)
            if code != 0:
                raise config.Error(f"systemctl enable {MCP_UNIT} exited {code}")
        active = mcp_active()
        if active and not changed:
            return "already active"
        verb = "restart" if active else "start"
        code, _ = systemctl([verb, MCP_UNIT], sudo=True)
        if code != 0:
            raise config.Error(f"systemctl {verb} {MCP_UNIT} exited {code}")
        if changed:
            pending.unlink(missing_ok=True)
            try:
                _remove_tree(mcp_dir().with_name(f"{mcp_dir().name}.old"))
            except OSError:
                pass
            return "updated and restarted" if active else "installed and started"
        return "started"


def install(argv):
    """Stand the stack up where there is none; on the machine that has it, verify it.

    The stack's own installer restarts all five units at the end, which is exactly what must
    not happen to a Chromium holding live sessions.  So it is run only when the units are not
    there at all, and the machine that already has them gets the package check, then the
    shared browser tool: a pinned install and one unit, set up once and never per session.
    """
    if argv:
        raise config.Error(f"ak browser install takes no arguments; got {' '.join(argv)}")
    refused = setup_refusal()
    if refused is not None:
        say(f"setup     {refused}")
        return 0
    say(f"payload   {vendor()}")
    from .browser import bootstrap
    manager = bootstrap.pkg_manager()
    missing = missing_packages(manager)
    if missing is None:
        say("packages  no supported package manager on this machine")
    elif missing:
        say(f"packages  installing {', '.join(missing)}")
        if manager == "apt":
            apt_install(missing)
        else:
            try:
                bootstrap.pkg_install(manager, missing, config.child_env())
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise config.Error(str(exc)) from None
        still = missing_packages(manager)
        if still:
            tool = "apt-get" if manager == "apt" else manager
            raise config.Error(f"{tool} reported success but {', '.join(still)} is still missing")
        say(f"packages  installed {', '.join(missing)}")
    else:
        say(f"packages  all {len(PACKAGES)} present")
    states = unit_states()
    if states is None:
        say("units     no systemd on this machine; nothing to install")
        return 0
    if all(state == "absent" for state in states.values()):
        installer = PAYLOAD / "install.sh"
        if not installer.exists():
            raise config.Error(f"{installer} is missing, so the stack cannot be built here")
        say(f"units     none installed; running {installer.relative_to(config.REPO)}")
        try:
            proc = subprocess.run(["bash", str(installer)], cwd=str(PAYLOAD), timeout=APT_CAP,
                                  env=config.child_env())
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise config.Error(f"{installer} did not finish: {exc}") from None
        if proc.returncode != 0:
            raise config.Error(f"{installer} exited {proc.returncode}")
        states = unit_states() or {}
    down = [unit for unit, state in states.items() if not state.startswith("active")]
    if down:
        say(f"units     not running: {', '.join(down)}; `ak browser status` has the detail")
        return 1
    say(f"units     all {len(UNITS)} active; the running browser was not touched")
    say(f"mcp       {ensure_mcp_service()}: one server at {MCP_URL} for every seat")
    return 0


COMMANDS = {"status": status, "login": login, "mcp-register": mcp_register, "install": install}


def main(argv):
    if command_help.show("browser", argv):
        return 0
    if not argv:
        # rendered here, never at import: a seat's help reads its project's numbers from git
        print(command_help.render("browser").rstrip())
        return 2
    command = COMMANDS.get(argv[0])
    if command is None:
        print(f"ak browser: unknown command {argv[0]!r}; expected one of "
              f"{', '.join(COMMANDS)}", file=sys.stderr)
        return 2
    try:
        return command(argv[1:])
    except BrokenPipeError:
        # `ak browser status | head` closes the pipe mid-print.  Left alone Python answers a
        # perfectly ordinary shell pipeline with a traceback, and then a second complaint when
        # it flushes stdout at shutdown; devnull takes both.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
