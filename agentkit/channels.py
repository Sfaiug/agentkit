"""Notification channels: each hides a service's address, login, message shape and answers."""

from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
import re
import secrets
import sys
import time
import urllib.error
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import config, waiter

UA = "agentkit/1 (+https://github.com)"
TELEGRAM_API = "https://api.telegram.org"
NTFY_API = "https://ntfy.sh"
TOPIC_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"
WEBHOOK_ENV = "AGENTKIT_DISCORD_WEBHOOK"
USER_ID_ENV = "AGENTKIT_DISCORD_USER_ID"
ENV_NAMES = (WEBHOOK_ENV, USER_ID_ENV)
MARKS = {"needs": True, "done": True}
_SILENT = ContextVar("silent_post", default=False)


def report(line):
    if not _SILENT.get():
        print(f"notify: {line}", file=sys.stderr)


def settings():
    """Only absence chooses the default. A damaged choice must never page someone else."""
    path = config.SECRETS / "notify.json"
    try:
        path.lstat()
    except FileNotFoundError:
        return {"on": "discord", **MARKS}
    except OSError:
        raise config.Error("cannot read notify.json") from None
    return _choice(path)


def _choice(path):
    data = waiter._load(path, parse_int=None, nofollow=True, object_pairs_hook=waiter._strict)
    saved = set()
    match data:
        case {"telegram": {"token": str(token), "chat": chat} as login}:
            if (len(login) == 2 and type(chat) is int and chat
                    and re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token)):
                saved.add("telegram")
    match data:
        case {"push": {"topic": str(topic)} as push}:
            if len(push) == 1 and re.fullmatch(rf"ak(-[{TOPIC_CHARS}]{{4}}){{3}}", topic):
                saved.add("push")
    if (not isinstance(data, dict) or data.keys() - MARKS.keys() != {"on", *saved}
            or any(type(data.get(key, True)) is not bool for key in MARKS)
            or data["on"] not in ("discord", "push", *saved)):
        raise config.Error("cannot read notify.json")
    return {**MARKS, **data}


def _save(path, data):
    from . import orch
    orch.replace_file(path, (json.dumps(data, indent=2) + "\n").encode())


def destination(data, name):
    if name == "telegram" and name in data:
        return Telegram(**data[name])
    if name == "push" and name in data:
        return Push(**data[name])
    if name == "discord":
        return configured_webhook()


def configured():
    data = settings()
    # A check and the first card must agree on one subscription.
    if data["on"] == "push" and "push" not in data:
        path = config.SECRETS / "notify.json"
        try:
            with config._record_lock(path):
                data = _choice(path)
                if data["on"] == "push" and "push" not in data:
                    groups = ("".join(secrets.choice(TOPIC_CHARS) for _ in range(4)) for _ in range(3))
                    data["push"] = {"topic": "ak-" + "-".join(groups)}
                    _save(path, data)
        except OSError:
            raise config.Error("cannot save notify.json") from None
    return destination(data, data["on"])


def choose(key):
    config.ensure_dirs()
    path = config.SECRETS / "notify.json"
    with config._record_lock(path):
        data = settings()
        if key in MARKS:
            data[key] = not data[key]
        elif connected(data, key):
            data["on"] = key
        else:
            return
        _save(path, data)


def connected(data, name):
    try:
        place = destination(data, name)
    except config.Error:
        return None
    return None if isinstance(place, str) and place.lower() == "off" else place


def sample(name):
    from . import notify
    place = connected(settings(), name)
    if not place:
        return "This service is not connected yet."
    line, receipt = notify.title("needs", None), {}
    # The page owns the terminal even after Esc. Redirecting stderr would affect other threads.
    token = _SILENT.set(True)
    try:
        notify.post(card_payload(line), notify.webhook() if notify.sink() else place, line, receipt)
    finally:
        _SILENT.reset(token)
    if receipt["status"] == "disabled":
        return f"Sending is disabled by {notify.SINK_ENV}."
    if receipt["status"] != "delivered":
        return f"Could not send the message ({receipt['error']})."
    return ""


def fingerprint(place):
    # No UTF-8 webhook, even a malformed one, can start with either byte.
    if isinstance(place, Push):
        return hashlib.sha256(b"\xfe" + place.topic.encode()).hexdigest()
    if isinstance(place, Telegram):
        return hashlib.sha256(b"\xff" + f"{place.token}:{place.chat}".encode()).hexdigest()
    return hashlib.sha256(place.encode()).hexdigest()


def _refusal(code):
    return "pending" if code in (408, 429) or code >= 500 else "blocked"


def _bounded(delay):
    from . import notify
    bounds = notify.RETRY_BACKOFF
    return min(bounds[-1], max(bounds[0], delay)) if math.isfinite(delay) else bounds[-1]


@dataclass(frozen=True)
class Push:
    topic: str = field(repr=False)

    def _call(self, path, body=None):
        from . import notify
        if notify.sink():
            return {"status": "pending", "error": f"{notify.SINK_ENV} is set"}
        from http.client import HTTPException
        import urllib.request

        # A redirect can turn the POST into a successful GET without delivering the card.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None

        try:
            headers = {"Content-Type": "text/plain; charset=utf-8", "User-Agent": UA}
            req = urllib.request.Request(f"{NTFY_API}/{path}", data=body, headers=headers)
            with urllib.request.build_opener(NoRedirect).open(req, timeout=15) as response:
                if body is not None:
                    return {}
                match response.status, json.load(response):
                    case 200, {"healthy": True}:
                        return {}
                return {"error": "ntfy is unhealthy"}
        except urllib.error.HTTPError as exc:
            return _http_failure(exc)
        except (OSError, ValueError, HTTPException, RecursionError) as exc:
            return {"status": "pending", "error": f"no response ({type(exc).__name__})"}

    def send(self, line):
        return self._call(self.topic, line.encode())

    def check(self):
        answer = self._call("v1/health")
        if "error" in answer:
            print(f"notify: fail ({answer['error']})", file=sys.stderr)
            return 1
        print("notify: ok (ntfy answered, phone subscription unknown)")
        return 0


@dataclass(frozen=True)
class Telegram:
    token: str = field(repr=False)
    chat: int

    def _call(self, method, **params):
        """Only the Bot API's answer counts, even on an HTTP error. Neither an exception
        nor the server's description is safe to repeat: both can quote the bot URL."""
        from . import notify
        if notify.sink():
            return {"status": "pending", "error": f"{notify.SINK_ENV} is set"}
        from http.client import HTTPException, responses
        import urllib.request
        try:
            req = urllib.request.Request(f"{TELEGRAM_API}/bot{self.token}/{method}",
                                         data=json.dumps(params).encode() if params else None,
                                         headers={"Content-Type": "application/json", "User-Agent": UA})
            try:
                response = urllib.request.urlopen(req, timeout=15)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                data = json.load(response)
        except (OSError, ValueError, HTTPException, RecursionError) as exc:
            return {"status": "pending", "error": f"{method}: no response ({type(exc).__name__})"}
        match data:
            case {"ok": True}:
                return {"result": data.get("result")}
            case {"ok": False, "error_code": code} if type(code) is int:
                reason = f"{method}: {code} {responses.get(code, '')}".strip()
                failure = {"status": _refusal(code), "error": reason}
                if code == 429 and isinstance(wait := data.get("parameters"), dict):
                    try:
                        failure["retry_after"] = _bounded(float(wait.get("retry_after", 0)))
                    except (TypeError, ValueError, OverflowError):
                        pass
                return failure
        return {"status": "pending", "error": f"{method}: no response"}

    def send(self, line):
        return self._call("sendMessage", chat_id=self.chat, text=line)

    def check(self):
        answer = self._call("getMe")
        user = answer.get("result")
        name = user.get("username") if isinstance(user, dict) else None
        if isinstance(name, str) and re.fullmatch("[a-zA-Z0-9_]+", name):
            answer = self._call("sendChatAction", chat_id=self.chat, action="typing")
            if "result" in answer:
                print(f"notify: ok (@{name})")
                return 0
        print(f"notify: fail ({answer.get('error', 'getMe: missing bot username')})", file=sys.stderr)
        return 1


def _secret(env_var, filename):
    """$env_var, else the one-line secrets file, else None."""
    value = os.environ.get(env_var)
    if value:
        return value.strip()
    path = config.SECRETS / filename
    try:
        if not path.exists():
            return None
        return path.read_text().strip() or None
    except (OSError, UnicodeError) as exc:
        if filename == "discord_webhook":
            raise config.Error("notify: cannot read the configured webhook") from None
        report(f"cannot read {path} ({exc})")
        return None


def saved_secret(name):
    """What ~/.agentkit/secrets/<name> holds, or "": the file install.sh and `Discord` write."""
    try:
        return (config.SECRETS / name).read_text().strip()
    except OSError:
        return ""


def configured_webhook():
    """The owner's configured Discord webhook URL, or None."""
    return _secret(WEBHOOK_ENV, "discord_webhook")


def _scrub(exc, url):
    """The URL is the secret; scrub it in case the exception quotes it back."""
    return str(exc).replace(url, "<webhook>")


def card_payload(text, mention=True):
    """What a page posts: `text`, then, if `mention`, the owner's mention, the only one it may
    ping.  No embed: what was asked or done stays in the seat.  Once out it is never edited:
    the owner has read it by the time it is answered (owner, 19 Oct 2026)."""
    user_id = _secret(USER_ID_ENV, "discord_user_id") if mention else None
    return {"username": "agentkit",
            "content": text + (f" <@{user_id}>" if user_id else ""),
            "allowed_mentions": {"users": [user_id]} if user_id else {"parse": []}}


def webhook_url(url, message_id=None):
    """Keep webhook query options (e.g. thread_id), replacing wait for POST receipts."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "wait"]
    path = parts.path.rstrip("/")
    if message_id:
        path += f"/messages/{message_id}"
    else:
        query.append(("wait", "true"))
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query), ""))


def _check_url(url):
    """Reject a missing host or malformed port before loading the HTTP client."""
    parts = urlsplit(url)
    if not parts.hostname:
        raise ValueError("webhook has no host")
    parts.port   # reject malformed port numbers before treating them as an outage


def _timestamps(text):
    """Render Discord `<t:SECONDS:t>` markup as a readable local time for plain-text channels."""
    def clock(match):
        try:
            return time.strftime("%H:%M %Z", time.localtime(int(match.group(1)))).strip()
        except (OSError, OverflowError, ValueError):
            return match.group(0)
    return re.sub(r"<t:(-?\d+):t>", clock, text)


def _plain(payload):
    """Drop Discord-only mentions and timestamp markup for plain-text channels."""
    line = payload["content"]
    for user in payload.get("allowed_mentions", {}).get("users", []):
        line = line.removesuffix(f" <@{user}>")
    return _timestamps(line)


def post(url, payload, message, receipt=None):
    """POST; optionally collect a message id without putting the webhook secret in state."""
    result = receipt if receipt is not None else {}
    if isinstance(url, (Telegram, Push)):
        answer = url.send(_plain(payload))
        if "error" in answer:
            result.update(answer)
            report(f"{type(url).__name__} failed ({answer['error']})")
            return 1
        result["status"] = "delivered"
        return 0
    if not url or url.lower() == "off":
        result["status"] = "disabled"
        report(f"no webhook configured; message: {_timestamps(message)}")
        return 0
    if not url.startswith(("https://", "http://")):
        result.update(status="blocked", error="webhook is not an http(s) URL")
        report("the configured webhook is not an http(s) URL")
        return 1
    try:
        _check_url(url)
        target = webhook_url(url) if receipt is not None else url
    except ValueError as exc:
        result.update(status="blocked", error=type(exc).__name__)
        report(f"webhook POST failed ({type(exc).__name__})")
        return 1
    # Load the HTTP client only when a post goes out; short-lived commands pay none.
    from http.client import HTTPException
    import urllib.request
    body, ctype = json.dumps(payload).encode(), "application/json"
    try:
        req = urllib.request.Request(target, data=body,
                                     headers={"Content-Type": ctype, "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as resp:
            reply = resp.read()
        result["status"] = "delivered"
        if receipt is not None:
            try:
                data = json.loads(reply)
            except ValueError:
                data = None
            if isinstance(data, dict) and str(data.get("id", "")).isdigit():
                receipt.update(message_id=str(data["id"]),
                               webhook=fingerprint(url))
            if isinstance(data, dict) and isinstance(data.get("mentions"), list):
                _learn(data["mentions"])
    except urllib.error.HTTPError as exc:
        result.update(_http_failure(exc))
        report(f"webhook POST failed (HTTP {exc.code})")
        return 1
    except (urllib.error.URLError, OSError, ValueError, HTTPException) as exc:
        # Exception text can contain tokens or query parameters even without the full URL.
        result.update(status="blocked" if isinstance(exc, ValueError) else "pending",
                      error=type(exc).__name__)
        report(f"webhook POST failed ({type(exc).__name__})")
        return 1
    return 0


def _http_failure(exc):
    failure = {"status": _refusal(exc.code), "error": f"HTTP {exc.code}"}
    if exc.code == 429:
        failure["retry_after"] = retry_after(exc)
    return failure


def _learn(mentions):
    """Keep the name Discord gave the user a delivered card pinged, for the `c` screen's row.

    No bot may ask Discord who an id is, and a webhook's own GET names nobody; the message a
    card created does, in its `mentions`. Best effort: the card was delivered either way.
    """
    for user in mentions:
        if isinstance(user, dict) and user.get("id") and isinstance(user.get("username"), str):
            path = config.STATE / "discord-user.json"
            tmp = path.with_suffix(".tmp")
            try:
                tmp.write_text(json.dumps({"id": str(user["id"]), "name": user["username"]}) + "\n")
                tmp.replace(path)
            except OSError:
                pass


def pinged(user_id):
    """The Discord name a delivered card's receipt gave `user_id`, or None until one has."""
    try:
        data = json.loads((config.STATE / "discord-user.json").read_text())
    except (OSError, ValueError):
        return None
    return data.get("name") if isinstance(data, dict) and data.get("id") == user_id else None


def retry_after(exc):
    """Discord's seconds, or HTTP's seconds/date header, bounded like our own backoff."""
    from email.utils import parsedate_to_datetime
    from http.client import HTTPException
    delay = 0
    value = exc.headers.get("Retry-After", "") if exc.headers else ""
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            pass
    try:
        body = json.loads(exc.read())
        if isinstance(body, dict):
            delay = max(delay, float(body.get("retry_after", 0)))
    except (OSError, ValueError, TypeError, OverflowError, RecursionError, HTTPException):
        pass
    return _bounded(delay)


def check():
    """Prove the chosen channel is live without posting."""
    try:
        url = configured()
    except config.Error as exc:
        print(f"notify: fail ({exc})", file=sys.stderr)
        return 1
    if isinstance(url, (Telegram, Push)):
        return url.check()
    if not url:
        raise config.Error("--check: no webhook configured; put one in "
                           f"{config.SECRETS / 'discord_webhook'} or ${WEBHOOK_ENV}")
    if not url.startswith(("https://", "http://")):
        # exit 2 means "nothing configured"; a webhook that is configured but unusable is a
        # failed check like any other, and the caller has to tell those two apart
        print("notify: fail (the configured webhook is not an http(s) URL)", file=sys.stderr)
        return 1
    try:
        _check_url(url)
    except ValueError as exc:
        # Exception text can quote a malformed port or host slice that _scrub() does not match.
        print(f"notify: fail (no response: {type(exc).__name__})", file=sys.stderr)
        return 1
    from http.client import HTTPException
    import urllib.request
    try:
        # inside the try: Request() itself rejects a URL urlopen would never reach, and that is
        # a failed check like any other, not a traceback
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = resp.status
            resp.read()
    except urllib.error.HTTPError as exc:
        code = exc.code           # a 401/404 is the webhook answering: report the code, not a crash
    except (urllib.error.URLError, OSError, ValueError, HTTPException) as exc:
        # HTTPException/ValueError text can carry raw status bytes (with CRLF) or URL slices.
        detail = (type(exc).__name__ if isinstance(exc, (ValueError, HTTPException))
                  else _scrub(exc, url))
        print(f"notify: fail (no response: {detail})", file=sys.stderr)
        return 1
    print(f"notify: {'ok' if code == 200 else 'fail'} ({code})")
    return 0 if code == 200 else 1


def discord_shown():
    """Who a card pings and where it goes, as `Discord` shows them: `@acme-owner` -- the name a
    delivered card's receipt gave this user id (pinged), the id's last 4 digits until
    one has -- and `…a1B2c3`, the only part of the webhook ever shown; "" for one not set."""
    from . import terminal
    dots = "…" if terminal.utf8() else "..."
    hook, user = saved_secret("discord_webhook"), saved_secret("discord_user_id")
    name = pinged(user) if user else None
    return (f"@{name}" if name else f"id {dots}{user[-4:]}" if user else "",
            f"{dots}{hook[-6:]}" if hook else "")
