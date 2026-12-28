"""Cached Muse subscription meters from one bounded model request."""

import fcntl
import hashlib
import http.client
import http.server
import json
import math
import os
from pathlib import Path
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agentkit import config, usage_probe
from agentkit.harness import load as harness_plugin, muse

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "muse"
AUTH = CONFIG / "auth.json"
CACHE_TTL = 600         # one billed request in ten minutes, however often the menu asks
IDLE_TTL = 3 * 3600     # while nothing ran under Muse's session store, a reading holds three hours
# One of the provider's `accounts`, or "" for the usual login: adapters/muse-usage.sh has
# pointed XDG_CONFIG_HOME at its login, and its cache, lock and quota record are its own too.
ACCOUNT = os.environ.get(config.ACCOUNT_ENV) or ""
STEM = f"usage-meta.{ACCOUNT}" if ACCOUNT else "usage-meta"


def left(reserve=0.0):
    return max(0.0, float(os.environ[usage_probe.WORK_DEADLINE_ENV]) - time.monotonic() - reserve)


def _parse_auth(raw):
    try:
        meta = json.loads(raw).get("providers", {}).get("meta", {})
    except Exception:
        return None, None
    key, base = meta.get("api_key"), meta.get("api_base_url")
    return (key if isinstance(key, str) and key else None,
            base if isinstance(base, str) and base.startswith("https://") else None)


def auth_file():
    """(api_key or None, api base URL or None) from Muse's file credential backend."""
    try:
        return _parse_auth(AUTH.read_bytes())
    except OSError:
        return None, None


class _Capture(http.server.BaseHTTPRequestHandler):
    """Answers Muse's product calls just well enough to see one Authorization header."""
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        got = self.headers.get("authorization", "")
        if got.lower().startswith("bearer ") and not self.server.token:
            self.server.token = got.split(" ", 1)[1].strip()
            self.server.seen.set()
        body = b'{"object":"list","data":[]}' if "models" in self.path else b"{}"
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *a):
        pass


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # a traceback from the credential bridge must never expose request data


def key_from_muse():
    """Start muse against a loopback base URL and lift the bearer off its first product call."""
    muse = shutil.which("muse") or os.path.expanduser("~/.local/bin/muse")
    if not os.path.exists(muse):
        return None, "muse is not installed"
    try:
        srv = _Server(("127.0.0.1", 0), _Capture)
    except OSError:
        return None, "could not open a loopback listener"
    srv.token = None
    srv.seen = threading.Event()
    threading.Thread(target=lambda: srv.serve_forever(poll_interval=.05), daemon=True).start()
    port = srv.server_address[1]

    data_home = tempfile.mkdtemp(prefix="muse-usage-")
    env = dict(os.environ,
               MUSE_NO_AUTO_UPDATE="1",
               XDG_DATA_HOME=data_home,
               NO_COLOR="1")
    env.pop("META_API_KEY", None)  # the account login is the credential we are after
    proc = None
    try:
        # No tty: the TUI still runs its startup product fetches, then exits by itself.  --yolo
        # settles workspace trust from the run flag; without it the throwaway cwd raises a trust
        # prompt that cannot render headless, and muse quits before it reaches the catalog.
        proc = subprocess.Popen(
            [muse, "--provider", "meta", "--yolo",
             "--base-url", "http://127.0.0.1:%d" % port],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=env, cwd=data_home)
        if not srv.seen.wait(timeout=left() / 2):
            return None, "credential extraction timed out (logged in?)"
        return srv.token, None
    except OSError:
        return None, "could not start muse"
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=min(.2, left()))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=max(.01, left()))
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(data_home, ignore_errors=True)


def parse_frame(payload):
    """Its meters, and the plan adapters/muse.toml's [tiers] names by the frame's tier, else that
    tier itself, so a plan AK has no name for yet still reads as another one."""
    sub = payload.get("subscription") or {}
    meters = []
    win = sub.get("window")
    if isinstance(win, dict) and win.get("used_percent") is not None:
        mins = win.get("window_duration_mins")
        meters.append({"name": "window",
                       "used": max(0, min(100, int(round(float(win["used_percent"]))))),
                       "resets_at": int(win.get("resets_at") or 0),
                       "window_secs": int(mins) * 60 if mins else 18000})
    week = sub.get("weekly")
    if isinstance(week, dict) and week.get("used_percent") is not None:
        meters.append({"name": "weekly",
                       "used": max(0, min(100, int(round(float(week["used_percent"]))))),
                       "resets_at": int(week.get("resets_at") or 0),
                       "window_secs": 604800})
    tier = str(sub.get("tier") or "")
    named = config.manifest("muse").get("tiers", {}).get(tier, tier)
    return {"meters": meters, "plan": named or None}


def exhausted(body):
    """A subscription 429 names its own reset; report the window as spent until then.  A bare
    capacity 429 ("Service temporarily unavailable") carries no stamp and is not exhaustion."""
    m = re.search(r"resets\s+(?:at\s+)?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})Z", body)
    if not m:
        return None
    import calendar, datetime
    try:
        when = datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    stamp = calendar.timegm(when.timetuple())
    return [{"name": "window", "used": 100,
             "resets_at": stamp, "window_secs": 604800 if stamp - _now() > 18000 else 18000}]


def model_policy():
    """The (model, effort) pairs the probe may ask, in turn: a config.toml model key and effort,
    with no catalogue fallback, then, where they differ, those its harness checks a login with
    (`[check]` in its manifest), for when Meta has retired the first: a subscription's usage is
    not one model's.  With every model of Meta's off, that pair alone: the subscription is still
    there to be read.

    Whether that entry is this probe's to run is its harness's own answer
    (`agentkit/harness/muse.py`): a model on any other harness has no policy here to satisfy.
    """
    cfg = config.load()
    provider = cfg["providers"]["meta"]
    harness, first = config.provider_harness(cfg, "meta")
    asked = []
    if name := provider.get("usage_model") or first:
        entry = config.model(cfg, name)
        harness, effort = entry["harness"], provider.get("usage_effort", entry["effort"])
        if entry["provider"] != "meta" or not harness_plugin(harness).usage_policy(entry, effort):
            raise config.Error("invalid Muse usage policy")
        asked = [(entry["model"], effort)]
    check = config.manifest(harness)["check"]
    return list(dict.fromkeys([*asked, (check["model"], check["effort"])]))


def retired(text):
    """Meta's answer, as a 404, to a model it no longer serves."""
    try:
        return json.loads(text)["error"]["code"] == "model_not_found"
    except (ValueError, LookupError, TypeError):
        return False


def probe(key, origin, policy, *fallbacks):
    """Ask Meta one (model, effort) for its usage frame, and the next only where Meta no longer
    serves that model; every ask spends the one budget `left` reads.  What it read, its meters
    and from a frame its plan, or None, and why it has no meters."""
    model, effort = policy
    body = json.dumps({"model": model,
                       "input": "x",
                       "max_output_tokens": 16,   # the API's documented floor
                       "stream": True,
                       "store": False,
                       "reasoning": {"effort": effort}}).encode()
    url = urllib.parse.urlsplit(origin)   # its origin alone: the request names its own path
    plain = url.scheme == "http"
    conn = (http.client.HTTPConnection if plain else http.client.HTTPSConnection)(
        url.hostname, url.port or (80 if plain else 443), timeout=max(.001, left()))
    try:
        conn.request("POST", "/v1/responses", body=body, headers={
            "authorization": "Bearer " + key,
            "content-type": "application/json",
            "accept": "text/event-stream",
        })
        resp = conn.getresponse()
        if resp.status != 200:
            text = resp.read(4096).decode("utf-8", "replace").strip()
            if resp.status == 404 and fallbacks and retired(text):
                return probe(key, origin, *fallbacks)
            if resp.status == 429:
                meters = exhausted(text)
                if meters:
                    return {"meters": meters}, None
            return None, "responses probe returned HTTP %d" % resp.status
        for raw in resp:
            if left() <= 0:
                return None, "timed out reading the response stream"
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            try:
                payload = json.loads(line[5:].strip())
            except Exception:
                continue
            if isinstance(payload, dict) and (payload.get("type") == "response.subscription_usage"
                                              or "subscription" in payload):
                frame = parse_frame(payload)
                # the frame is terminal; nothing after it is worth waiting for
                return frame, None if frame["meters"] else "subscription frame carried no meters"
        return None, "no response.subscription_usage frame in the stream"
    except TimeoutError:
        return None, "responses probe timed out"
    except Exception:
        return None, "responses probe failed"
    finally:
        try:
            conn.close()
        except Exception:
            pass


def fresh():
    try:
        policies = model_policy()
    except (config.Error, KeyError, TypeError, ValueError):
        return result(error="invalid Muse usage policy in ~/.agentkit/config.toml")
    key, base = auth_file()
    # an answer key's fake Meta, on the loopback, stands in for Meta and for Muse's own base
    origin = os.environ.get("AK_MUSE_URL") or base or "https://api.meta.ai"
    key = os.environ.get("META_API_KEY") or key
    if not key:
        if not os.path.exists(AUTH):
            return result(error="not logged in: Muse auth file is missing")
        key, err = key_from_muse()
        if not key:
            return result(error=err or "could not obtain a Meta credential")
    if left() <= 0:
        return result(error="Muse usage probe timed out")
    said, err = probe(key, origin, *policies)
    said = said or {}
    meters = [meter for meter in said.pop("meters", []) if meter["resets_at"] > _now()]
    return result(meters, err or (None if meters else "no current subscription meters"), **said)


def result(meters=None, error=None, **said):
    """What the probe prints; `said` is what else its answer said: a frame's `plan`, and
    `measured_at`, when what it read was read."""
    return {"provider": "meta", "meters": meters or [],
            "error": "unknown: " + error if error else None, **said}


def read(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def written(path):
    """When `path` was last written, in nanoseconds, or None where it is not there."""
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _now():
    """Unix seconds now: the file `AK_USAGE_CLOCK` names when set, else `time.time()`."""
    clock = os.environ.get("AK_USAGE_CLOCK")
    return float(Path(clock).read_text()) if clock else time.time()


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(float(value)) else None
    except OverflowError:
        return None


def _current(meters, now):
    """Whether any meter in `meters` has not yet reset at `now`."""
    return any(isinstance(m, dict) and (end := _number(m.get("resets_at"))) is not None
               and end > now for m in meters)


def _login():
    """Digest of the active Meta login, or None when logged out or unreadable."""
    env_key = os.environ.get("META_API_KEY") or ""
    try:
        with open(AUTH, "rb") as fh:
            raw, mtime = fh.read(), os.fstat(fh.fileno()).st_mtime_ns
    except FileNotFoundError:
        raw, mtime = None, None
    except OSError:
        return None
    if not env_key and raw is None:
        return None
    if env_key or (raw is not None and _parse_auth(raw)[0]):
        mtime = None
    digest = hashlib.sha256()
    for part in (env_key.encode(), b"" if mtime is None else str(mtime).encode(),
                 b"none" if raw is None else b"file:" + raw):
        digest.update(f"{len(part)}:".encode() + part)
    return digest.hexdigest()


def _used_since(at):
    """Whether any file under Muse's session store (`muse.sessions()`) is newer than `at`, or
    the store cannot be read to say none is."""
    pending = [muse.sessions()]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif (entry.is_file(follow_symlinks=False)
                              and entry.stat(follow_symlinks=False).st_mtime > at):
                            return True
                    except FileNotFoundError:
                        continue
        except FileNotFoundError:
            continue
        except OSError:
            return True
    return False


def save(path, data):
    # A private atomic file also prevents overlapping readers from seeing a partial result.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=path.name + ".",
                                     delete=False) as fh:
        tmp = Path(fh.name)
        try:
            json.dump({**data, "fetched_at": _now()}, fh)
            fh.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def cached():
    state = config.STATE
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache = state / f"{STEM}-probe.json"
    # Claim before spending a request: a killed probe or a second reader cannot cause a
    # fresh request inside the TTL. All outcomes, including unknown, use the same cache, and so
    # does a meter that has reset since: the TTL is between paid requests, and a window that
    # rolls over inside it is dropped by `ak usage` until the next one reads the new window.
    # Past CACHE_TTL, a successful reading with an unreset meter still answers up to IDLE_TTL
    # while the login is unchanged and no file under Muse's shared session store is newer than it.
    with (state / f"{STEM}-probe.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = _now()
        quota = state / f"{STEM}.json"
        before = written(quota)
        meters = [m for m in read(quota).get("meters", []) if m.get("resets_at", 0) > now]
        if meters:
            # Dated by the record these meters came from, so one rewritten meanwhile has no age.
            stable = before is not None and before == written(quota)
            return result(meters, measured_at=before / 10**9 if stable else None)
        data = read(cache)
        saved_at = _number(data.get("fetched_at"))
        meters = data.get("meters")
        age = None if saved_at is None else now - saved_at
        if age is not None and 0 <= age < IDLE_TTL and isinstance(meters, list):
            taken = _number(data.get("measured_at", data.get("started_at", saved_at)))
            if age < CACHE_TTL or (not data.get("error") and _current(meters, now)
                                   and taken is not None
                                   and isinstance(data.get("login"), str)
                                   and data["login"] == _login()
                                   and not _used_since(min(taken, saved_at))):
                fetched = data.pop("fetched_at")
                data.pop("login", None)
                # Dated from its request's start, or where it was saved without one, from its save.
                data.setdefault("measured_at", data.pop("started_at", fetched))
                return data
        login = _login()
        if login is None:     # nothing is asked, so nothing holds back the login that comes next
            return {**fresh(), "measured_at": now}
        save(cache, result(error="Muse usage probe did not complete within its budget"))
        data = fresh()
        # A login can change mid-probe. Date the reading from the start, the cooldown from completion.
        save(cache, {**data, "started_at": now, "login": login})
        return {**data, "measured_at": now}


if __name__ == "__main__":
    if usage_probe.WORK_DEADLINE_ENV not in os.environ:
        argv, env = usage_probe.command([sys.executable, str(Path(__file__).resolve())])
        os.execve(sys.executable, argv, env)
    try:
        data = cached()
    except Exception:
        data = result(error="Muse usage probe failed")
    print(json.dumps(data))
