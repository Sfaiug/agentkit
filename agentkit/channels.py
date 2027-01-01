"""Notification channels: each hides a service's address, login, message shape and answers.

A page connects a Telegram bot by two calls: `telegram_bot` names it, for the link its owner
opens, and `telegram_chat`, asked again until it finds their chat, sends the cards there.
If `mail_login` returns a mailbox while the page is still open, the page calls `keep()` on it.
"""

from base64 import b64encode
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import asdict, astuple, dataclass, field
import hashlib
import json
import math
import os
import re
import secrets
import stat
import sys
import time
import urllib.error
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import config, waiter

UA = "agentkit/1 (+https://github.com)"
TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_TOKEN = re.compile("[0-9]+:[A-Za-z0-9_-]+")
NTFY_API = "https://ntfy.sh"
MAIL_DIRECTORY = "https://autoconfig.thunderbird.net/v1.1"
MAIL_EXCHANGERS = "https://dns.google/resolve"
MAIL_PORTS = ((465, "SSL"), (587, "STARTTLS"))   # RFC 8314's, for a server only named
# Words, then the names of a domain, each joined by single dots; no name has a hyphen at its edge.
_WORD, _NAME = r"[\w!#$%&'*+/=?^`{|}~-]+", r"\b[a-z0-9-]{1,63}\b"
ADDRESS = re.compile(rf"{_WORD}(\.{_WORD})*@({_NAME}\.)+{_NAME}", re.ASCII | re.IGNORECASE)
TOPIC_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"
WEBHOOK = re.compile(rf"https?://(?i:(?:{_NAME}\.)*{_NAME})(?::([1-9]\d{{0,4}}))?/[!-~]+", re.ASCII)
WEBHOOK_ENV = "AGENTKIT_DISCORD_WEBHOOK"
USER_ID_ENV = "AGENTKIT_DISCORD_USER_ID"
ENV_NAMES = (WEBHOOK_ENV, USER_ID_ENV)
MARKS = {"needs": True, "done": True}
_SILENT = ContextVar("silent_post", default=False)


def report(line):
    if not _SILENT.get():
        print(f"notify: {line}", file=sys.stderr)


def _is_chat(number):
    return type(number) is int and number != 0


def _channel(service, login):
    """The channel a saved login opens, or None where it is not as ak writes it."""
    match service, login:
        case "telegram", {"token": str(token), "chat": chat}:
            if len(login) == 2 and _is_chat(chat) and TELEGRAM_TOKEN.fullmatch(token):
                return Telegram(token, chat)
        case "push", {"topic": str(topic)}:
            if len(login) == 1 and re.fullmatch(rf"ak(-[{TOPIC_CHARS}]{{4}}){{3}}", topic):
                return Push(topic)
        case "email", {"address": str(address), "password": str(), "to": str(to), "server": str(server),
                       "port": port, "encryption": "SSL" | "STARTTLS", "user": str()}:
            if (len(login) == 7 and server and ADDRESS.fullmatch(address) and ADDRESS.fullmatch(to)
                    and type(port) is int and 0 < port < 65536):
                return Mail(**login)
    return None


def _saved():
    """The object in notify.json: None where there is no file, {} where it is not as ak writes
    it. A file that cannot be read may be a good one, so that is an error."""
    path = config.SECRETS / "notify.json"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return {}
        # a link put there since names a file nobody chose
        with config.open_regular(path, nofollow=True) as file:
            data = json.load(file, object_pairs_hook=waiter._strict)
        json.dumps(data, allow_nan=False)   # json reads NaN and Infinity, though JSON has neither
    except FileNotFoundError:
        return None
    except OSError:
        raise config.Error("cannot read notify.json") from None
    except (ValueError, RecursionError):
        return {}
    good = (isinstance(data, dict)
            and all(_channel(key, data[key]) for key in {"telegram", "push", "email"} & data.keys())
            and all(type(data.get(mark, True)) is bool for mark in MARKS))
    return data if good else {}


def _save(change):
    """The one writer of notify.json: what `change` makes of the object saved there, or nothing
    where it gives None. One lock holds the read and the write, so no two changes undo each other."""
    from . import orch
    path = config.SECRETS / "notify.json"
    try:
        config.ensure_dirs()
        with config._record_lock(path):
            data = change(_saved())
            if data is not None:
                orch.replace_file(path, (json.dumps(data, indent=2) + "\n").encode())
    except OSError as exc:
        raise config.Error(f"cannot write notify.json: {exc.strerror or type(exc).__name__}") from None


def _settings(saved):
    """Only absence chooses the default. A damaged choice must never page someone else."""
    if saved is None:
        return {"on": "discord", **MARKS}
    on = saved.get("on")
    if on in ("discord", "push") or on in ("telegram", "email") and on in saved:
        return {**MARKS, **saved}
    raise config.Error("cannot read notify.json")


def settings():
    return _settings(_saved())


def destination(data, name):
    return configured_webhook() if name == "discord" else _channel(name, data.get(name))


def new_phone():
    """A phone's login, a topic nobody guesses, as whoever knows it reads its cards."""
    groups = ("".join(secrets.choice(TOPIC_CHARS) for _ in range(4)) for _ in range(3))
    return {"topic": "ak-" + "-".join(groups)}


def configured():
    def subscribed(saved):
        data = _settings(saved)
        if data["on"] != "push" or "push" in data:
            return None     # another process was first, and its choice needs no second write
        return {**data, "push": new_phone()}

    data = settings()
    # A check and the first card must agree on one subscription.
    if data["on"] == "push" and "push" not in data:
        _save(subscribed)
        return configured()
    return destination(data, data["on"])


def choose(key, login=None):
    """Turns the mark `key` over, or sends cards to the place `key`, `login` connecting it first.
    Where another login is saved nothing changes: its page sends its first message there."""
    def chosen(saved):
        data = _settings(saved)
        if key in MARKS:
            return {**data, key: not data[key]}
        if login and data.setdefault(key, login) != login:
            return None
        return {**data, "on": key} if connected(data, key) else None

    _save(chosen)


def keep_discord(name, typed):
    from . import orch
    hook = WEBHOOK.fullmatch(typed or configured_webhook() or "")
    if name == "discord_webhook" and not (hook and int(hook[1] or 1) < 65536):
        raise config.Error("a webhook's link reads like https://discord.com/api/webhooks/1/abc")
    if name == "discord_user_id" and typed.strip("0123456789"):
        raise config.Error("a user id is only digits: Discord's Copy User ID gives it")
    try:
        if typed:
            config.ensure_dirs()
            orch.replace_file(config.SECRETS / name, f"{typed}\n".encode())
    except OSError as exc:
        raise config.Error(f"discord: {exc}") from None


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
    # No UTF-8 webhook, even a malformed one, can start with any of these bytes.
    if isinstance(place, Mail):
        return hashlib.sha256(b"\xfd" + json.dumps(astuple(place)).encode()).hexdigest()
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
                failure = {"status": _refusal(code), "error": reason, "code": code}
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
        if name := _username(answer.get("result")):
            answer = self._call("sendChatAction", chat_id=self.chat, action="typing")
            if "result" in answer:
                print(f"notify: ok (@{name})")
                return 0
        print(f"notify: fail ({answer.get('error', 'getMe: missing bot username')})", file=sys.stderr)
        return 1


def _username(user):
    name = user.get("username") if isinstance(user, dict) else None
    return name if isinstance(name, str) and re.fullmatch("[a-zA-Z0-9_]+", name) else None


def _ask_telegram(token, method, **params):
    """The Bot API's result, or a config.Error a page can show."""
    # what is no token never becomes part of an address
    answer = (Telegram(token, 0)._call(method, **params) if TELEGRAM_TOKEN.fullmatch(token)
              else {"code": 404})
    match answer.get("code"):
        case 401 | 404:
            raise config.Error("Telegram does not know this token")
        case 409:
            raise config.Error("another program already reads this bot's messages; give ak a bot of its own")
    return answer.get("result")


def telegram_bot(token):
    """The bot's name, as `t.me/<bot>` takes it."""
    if name := _username(_ask_telegram(token, "getMe")):
        return name
    raise config.Error("Telegram did not answer")


def telegram_chat(token, code, left=lambda: False):
    """The chat whose private message to the bot was `/start <code>`, from then on where cards
    go; None as long as there is none. Opening `t.me/<bot>?start=<code>` and pressing Start
    sends it. Once the page that asks is `left`, nothing more is asked or saved."""
    after = {}
    # An offset makes Telegram forget all before it, so each only passes messages read here. The
    # one looked for is never passed: where it cannot be saved, the next call finds it again.
    # A bot keeps the kinds of update it was last asked for, so messages are asked for by name.
    while not left() and (updates := _ask_telegram(
            token, "getUpdates", limit=100, allowed_updates=["message"], **after)):
        for update in updates:
            match update:
                case {"message": {"text": text, "chat": {"type": "private", "id": chat}}} if (
                        text == f"/start {code}" and _is_chat(chat)):
                    login = {"token": token, "chat": chat}
                    _save(lambda saved: None if left() else
                          {**(saved or {}), "on": "telegram", "telegram": login})
                    return chat
        after = {"offset": updates[-1]["update_id"] + 1}
    return None


@dataclass(frozen=True)
class Mail:
    address: str
    password: str = field(repr=False)
    to: str
    server: str
    port: int
    encryption: str
    user: str

    def _call(self, mail=""):
        """Stop at the first refusal. Only repeat its code, as the text can quote the login."""
        from . import notify
        if notify.sink():
            return {"status": "pending", "error": f"{notify.SINK_ENV} is set"}
        import smtplib
        import ssl
        here, step, means = "[127.0.0.1]", "", "it takes no mail"       # names no machine
        hello, unsent = (f"EHLO {here}", (250,), means), "it did not take the mail"
        try:
            tls = ssl.create_default_context()
            login = b64encode(f"\0{self.user}\0{self.password}".encode()).decode()
            steps = [hello, ("STARTTLS", (220,), "it does not encrypt")] * (self.encryption != "SSL")
            steps += [hello, (f"AUTH PLAIN {login}", (235,),
                              "it did not take the password; most mailboxes want an app password")]
            if mail:
                steps += [
                    (f"MAIL FROM:<{self.address}>", (250,), f"{self.address} was refused"),
                    (f"RCPT TO:<{self.to}>", (250, 251), f"{self.to} was refused"),     # 251: sent on
                    ("DATA", (354,), unsent), (smtplib.quotedata(mail) + "\r\n.", (250,), unsent)]
            smtp = (smtplib.SMTP_SSL(self.server, self.port, here, timeout=15, context=tls)
                    if self.encryption == "SSL"
                    else smtplib.SMTP(self.server, self.port, here, timeout=15))
            try:
                for step, wanted, means in steps:
                    smtp.send(f"{step}\r\n")
                    if (code := smtp.getreply()[0]) not in wanted:
                        break
                    if step == "STARTTLS":
                        smtp.sock = tls.wrap_socket(smtp.sock, server_hostname=self.server)
                        smtp.file = None    # what came before the encryption counts for nothing
                else:
                    return {}
            finally:
                with suppress(OSError):     # a failed goodbye must not send a delivered card again
                    smtp.quit()
        except smtplib.SMTPResponseException as exc:    # its greeting, or a line too long
            code = exc.smtp_code
        except (OSError, ValueError) as exc:
            # smtplib's own tell of a connection that stood and was lost, any other of none
            return {"status": "pending", "error": f"no encrypted connection ({type(exc).__name__})",
                    **({"code": None} if isinstance(exc, smtplib.SMTPException) else {})}
        return {"status": "pending" if code // 100 == 4 or step == "STARTTLS" else "blocked",
                "code": code, "error": f"{means} ({code})"}

    def send(self, line):
        from email import header, utils
        from email.mime.text import MIMEText
        mail = MIMEText(line, "plain", "utf-8")
        mail["From"], mail["To"], mail["Date"] = self.address, self.to, utils.formatdate()
        # Encoded whole: receivers decode what only looks encoded.
        mail["Subject"] = header.Header(" ".join(line.split()), "utf-8", header_name="Subject")
        # Gmail refuses a mail without an id, and the default one names this machine.
        mail["Message-ID"] = utils.make_msgid(domain=self.address.split("@")[1])
        return self._call(mail.as_string(maxheaderlen=75))

    def keep(self):
        """From now on cards go out from this mailbox."""
        _save(lambda was: dict(was or {}, on="email", email=asdict(self)))

    def check(self):
        if refused := self._call():
            print(f"notify: fail ({self.server}: {refused['error']})", file=sys.stderr)
            return 1
        print(f"notify: ok ({self.server} took the login)")
        return 0


def mail_address(typed):
    if not ADDRESS.fullmatch(typed):
        raise config.Error("a mail address reads like name@example.com")    # it may be a password
    return typed


def mail_login(address, password, to=None, server=None):
    """The mailbox to keep, or None if the owner must name the server."""
    address, to = mail_address(address), mail_address(to or address)
    # An app password is shown in four groups, on Google's page with no-break spaces.
    password = re.sub(r"\A(\S{4})\s(\S{4})\s(\S{4})\s(\S{4})\Z", r"\1\2\3\4", password)
    places = [(server, *at, address) for at in MAIL_PORTS] if server else _outgoing(address)
    for place in places:
        mail = Mail(address, password, to, *place)
        if not (refused := mail._call()):
            return mail
        if "code" in refused or place is places[-1]:    # a connection that stood decides
            raise config.Error(f"{mail.server}: {refused['error']}")
    return None


def _outgoing(address):
    """[(server, port, encryption, user)] of this mailbox by Thunderbird's directory, where a
    company's own domain stands under its mail exchangers'; [] where nobody knows."""
    def listed(at):
        from xml.etree.ElementTree import fromstring
        return _ask(f"{MAIL_DIRECTORY}/{at}", lambda xml: [*fromstring(xml).iter("outgoingServer")])
    def exchangers(answer):     # their domains, the preferred first; a host's own name can hold `_`
        reply = json.loads(answer)
        records = reply.get("Answer", [])
        if (type(reply["Status"]) is not int or reply["Status"] not in (0, 3) or reply.get("TC")
                or not isinstance(records, list)):     # 3: no such name, TC: cut short
            raise ValueError
        hosts = sorted((int(number), host.lower().rstrip(".")) for number, host in (
            each["data"].split() for each in records if each["type"] == 15))
        names = (host.split(".", at)[-1] for _, host in hosts for at in range(host.count(".")))
        return [each for each in dict.fromkeys(names) if each != domain and ADDRESS.fullmatch(f"a@{each}")]
    name, domain = address.split("@")[0], address.split("@")[1].lower()
    servers = listed(domain) or next(filter(None, map(listed, _ask(
        f"{MAIL_EXCHANGERS}?name={domain}&type=MX", exchangers))), ())
    known = {"%EMAILADDRESS%": address, "%EMAILLOCALPART%": name, "%EMAILDOMAIN%": domain}
    for each in servers:
        host, port, user = (re.sub("|".join(known), lambda part: known[part[0]], text.strip())
                            for text in map(each.findtext, ("hostname", "port", "username"), [""] * 3))
        said = [(part.tag, (part.text or "").strip()) for part in each]
        kinds = [text for tag, text in said if tag == "socketType" and text in ("SSL", "STARTTLS")]
        if (host and kinds and ("authentication", "password-cleartext") in said
                and port.lstrip("0") in map(str, range(1, 65536))):
            return [(host, int(port.lstrip("0")), kinds[0], user or address)]
    if servers:
        raise config.Error(f"{domain} takes no password from a program over an encrypted connection")
    return []


def _ask(url, read):
    """What `read` makes of the answer, or None where the directory has no such page."""
    from urllib.request import Request, urlopen
    try:
        with urlopen(Request(url, headers={"User-Agent": UA}), timeout=15) as response:
            if response.status == 200:
                return read(response.read())
    except Exception as exc:    # no answer, or one of a wrong shape
        if (isinstance(exc, urllib.error.HTTPError) and exc.code == 404
                and exc.url == url and url.startswith(MAIL_DIRECTORY + "/")):
            return None
    raise config.Error(f"no answer from {url}; try again")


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
    except (OSError, UnicodeError):
        return ""


def configured_webhook():
    """The owner's configured Discord webhook URL, or None."""
    return _secret(WEBHOOK_ENV, "discord_webhook")


def _scrub(exc, url):
    """The URL is the secret; scrub it in case the exception quotes it back."""
    return str(exc).replace(url, "<webhook>")


def card_payload(text, mention=True, plain=None):
    """What a page posts: `text`, then, if `mention`, the owner's mention, the only one it may
    ping.  No embed: what was asked or done stays in the seat.  Once out it is never edited:
    the owner has read it by the time it is answered (owner, 19 Oct 2026).  `plain`, when given,
    is the line channels without Discord markup send instead."""
    user_id = _secret(USER_ID_ENV, "discord_user_id") if mention else None
    payload = {"username": "agentkit",
               "content": text + (f" <@{user_id}>" if user_id else ""),
               "allowed_mentions": {"users": [user_id]} if user_id else {"parse": []}}
    if plain is not None:
        payload["plain"] = plain
    return payload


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


def _plain(payload):
    """The plain-text line for channels without Discord mentions or markup."""
    if (line := payload.get("plain")) is not None:
        return line
    line = payload["content"]
    for user in payload.get("allowed_mentions", {}).get("users", []):
        line = line.removesuffix(f" <@{user}>")
    return line


def post(url, payload, message, receipt=None):
    """POST; optionally collect a message id without putting the webhook secret in state."""
    result = receipt if receipt is not None else {}
    if isinstance(url, (Telegram, Push, Mail)):
        answer = url.send(_plain(payload))
        if "error" in answer:
            result.update(answer)
            report(f"{type(url).__name__} failed ({answer['error']})")
            return 1
        result["status"] = "delivered"
        return 0
    if not url or url.lower() == "off":
        result["status"] = "disabled"
        report(f"no webhook configured; message: {message}")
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
    body = json.dumps({k: v for k, v in payload.items() if k != "plain"}).encode()
    ctype = "application/json"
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
    if isinstance(url, (Telegram, Push, Mail)):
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
