"""When each subscription's login ends, and whose it is.

Every provider's subscriptions are asked through their harness's adapter, `login-end`: one
JSON object, `email` (whose login it is), `ends` (the epoch second it stops serving, after
which only a new login brings it back; null where the harness writes no such day down) and
`plan` (the plan it pays for, in the provider's own words; null where the login cannot tell).
The answers are kept in `state/logins.json` as {provider: {account: {email, ends, plan,
checked_at}}}, for every screen and reminder that warns before a login ends or says whose it
is, with `replaced_at` where a login replaced the one before it (`_answered`) and `out_since`
from when its harness's `auth seat` verb first refused it (`_auth`).  The tick asks `login-end`
at most once an hour, answered or not, since a login's end moves only when somebody logs in
again; but one whose meter is amber (`ending`) every time it runs, so a new login made
elsewhere shows on the ak screen at the next tick.  It asks `auth seat` every time it runs,
since that verb makes no network call; a refusal on a login that had been in keeps `out_since`
until `auth seat` says yes (kept as null so a login without `login-end` stays known) or
`renewed` runs, and `ending` reads it as ended whether `ends` is null or still ahead.  A login
never made is left alone, so unused providers in config.toml never read as ended.  One
made again on the ak screen is asked as it finishes (`renewed`), so its meter is grey as the
screen comes back.  The tick and the ak screen ask and write one at a time (`_alone`): an ask
that waited for the other's write came after it, so nothing either keeps is older than what it
replaces, and nothing merges.
"""

from contextlib import contextmanager
from datetime import date
import json
import os
import signal
import subprocess
import time

from . import config, notify, worker

FORBID_EMAILS_ENV = "AGENTKIT_FORBID_EMAILS"
ASK_EVERY = 3600    # seconds after an ask before the tick asks again
ASK_TIMEOUT = 20    # the verb reads files on this machine; one that hangs answers nothing
REMIND_WITHIN = 3 * 86400   # how near its end a login pages the owner, once a local day
WARN_WITHIN = 7 * 86400     # ... and turns its meter on the ak screen amber


def path():
    return config.STATE / "logins.json"


def read():
    """{provider: {account: {email, ends, plan, checked_at}}}: email, ends and plan as last
    answered (absent until one is), checked_at when last asked, `out_since` when `auth seat`
    first refused it, and `_answered`'s replaced_at and known where it keeps them; {} when
    nothing can be read."""
    return _read_for_update() or {}


def _read_for_update():
    """None tells writers to leave an unreadable record alone. Missing or blank starts empty."""
    record = path()
    try:
        text = record.read_text(encoding="utf-8")
        data = json.loads(text) if text.strip() else {}
    except FileNotFoundError:
        try:
            record.lstat()    # a dangling link must survive until its target returns
        except FileNotFoundError:
            return {}
        except OSError:
            pass
        return None
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else {}


@contextmanager
def _alone():
    """`logins.json` read, asked and written by one writer at a time, its asks included: each
    bounded by ASK_TIMEOUT, so the other waits seconds at most."""
    config.ensure_dirs()
    with config._record_lock(path()):
        yield


def _ask(harness, account, provider=None):
    """The adapter's {email, ends, plan} for that account's login, or None when it said nothing
    usable: no such verb, a failure, a timeout, or anything but that object."""
    try:
        with subprocess.Popen([str(config.adapter(harness)), "login-end"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                              env={**os.environ, **config.account_env(account),
                                   **config.provider_env([provider] if provider else [])},
                              start_new_session=True) as proc:
            try:
                out = proc.communicate(timeout=ASK_TIMEOUT)[0]
            except BaseException:
                # Hung or interrupted, its readers (security, jq) die with it rather than pile up
                # a tick at a time: in their own session no ^C reaches them.  Their output
                # closes as they die; the ones a subreaper caller adopted, it reaps here, or
                # they could still be exiting once the ask has returned.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate(timeout=ASK_TIMEOUT)
                    while True:
                        os.waitpid(-proc.pid, 0)
                except (ProcessLookupError, ChildProcessError, subprocess.TimeoutExpired):
                    pass    # all gone, or one left the group still holding the output
                raise
        data = json.loads(out) if proc.returncode == 0 else None
    except (config.Error, subprocess.TimeoutExpired, OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    email, ends, plan = data.get("email"), data.get("ends"), data.get("plan")
    if any(word is not None and not (isinstance(word, str) and word) for word in (email, plan)):
        return None
    if ends is not None and (isinstance(ends, bool) or not isinstance(ends, (int, float))):
        return None
    return {"email": email, "ends": ends, "plan": plan}


def harness(cfg, provider):
    """The harness that asks and signs in `provider`'s logins: its first model's, else the one
    the shipped default runs it on, so a login whose models were all removed is still asked;
    None where neither names one."""
    return next(iter(config.provider_harnesses(cfg, provider)), None)


def _clean_email(raw):
    if isinstance(raw, str) and raw.isprintable():
        return raw.strip(" ") or None


def _clean_text(raw):
    if isinstance(raw, str) and all(ch.isprintable() or ch.isspace() for ch in raw):
        return " ".join(raw.split())
    return ""


def other_emails(cfg, provider, exclude=None, *, asker=None) -> dict[str, str]:
    """{whose login it is: its label} of `provider`'s subscriptions but `exclude`.  One that
    cannot be asked and never was is a `config.Error`: it could be the login being added."""
    if not isinstance(cfg, dict) or not provider or provider not in (cfg.get("providers") or {}):
        return {}
    who = asker or harness(cfg, provider)
    taken, cached = {}, None
    for acc in config.accounts(cfg, provider) or [config.DEFAULT_ACCOUNT]:
        if exclude is not None and acc == exclude:
            continue
        live = _ask(who, acc, provider) if who else None
        if live is None:    # an explicit null email supersedes the last known owner
            if cached is None:
                cached = read()
            live = _kept(cached, provider, acc)
            if "email" not in live:
                raise config.Error(f"cannot tell whose login {config.account_label(cfg, provider, acc)}"
                                   " is; try again")
        if isinstance(live, dict) and (email := _clean_email(live.get("email"))):
            taken.setdefault(email.casefold(), config.account_label(cfg, provider, acc))
    return taken


def forbid_env(others) -> dict[str, str]:
    lines = [f"{email}\t{label}" if (label := _clean_text(name)) else email
             for raw, name in others.items() if (email := _clean_email(raw))]
    return {FORBID_EMAILS_ENV: "\n".join(lines)}


def duplicate_of(cfg, provider, account=None, *, others=None, asker=None) -> tuple[str, str] | None:
    slot = account or config.DEFAULT_ACCOUNT
    taken = (other_emails(cfg, provider, exclude=slot, asker=asker) if others is None else
             {email.casefold(): name for raw, name in others.items() if (email := _clean_email(raw))})
    if not taken:
        return None
    live = _ask(asker or harness(cfg, provider), slot, provider)
    email = _clean_email(live.get("email")) if isinstance(live, dict) else None
    if email and email.casefold() in taken:
        return email, taken[email.casefold()]


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _known_login(login):
    """Whether this subscription has ever held a login: `auth seat` answered yes before
    (`out_since` kept as None), or `login-end` named an owner, plan or end (now or earlier in
    `known`)."""
    return ("out_since" in login
            or any(login.get(key) is not None for key in ("email", "ends", "plan"))
            or bool(login.get("known")))


def _auth(login, ok, now):
    """Keep when `auth seat` first refused a login that had been in (`out_since`), until it
    says yes (None, so a login with no `login-end` stays known); None changes nothing.  A
    refusal on a login never made is ignored, so unused providers never read as ended."""
    if ok is True:
        return login if "out_since" in login and login["out_since"] is None else {
            **login, "out_since": None}
    if ok is False and _known_login(login):
        return login if _number(login.get("out_since")) else {**login, "out_since": now}
    return login


def refresh(cfg, now=None):
    """Ask every subscription the config lists whose `login-end` was last asked ASK_EVERY ago
    or more, or whose login ends within WARN_WITHIN or has ended, and ask every listed
    subscription's `auth seat` on every run, keeping what they said; returns what is kept.

    An adapter that answers nothing, or a provider no harness names, leaves its last answer
    standing, so a briefly unrunnable one neither raises a warning nor lifts one.  A
    subscription the config no longer lists is dropped with its answer.
    """
    now = time.time() if now is None else now
    with _alone():
        old = _read_for_update()
        if old is None:
            return {}
        kept = {}
        for provider in cfg["providers"]:
            asker = harness(cfg, provider)
            for account in config.accounts(cfg, provider) or [config.DEFAULT_ACCOUNT]:
                last = _kept(old, provider, account)
                checked = last.get("checked_at")
                fresh = (_number(checked) and 0 <= now - checked < ASK_EVERY
                         and not ending(last, now))
                # the clock read once each ask answered: asks before it took their time
                login = last if fresh else _answered(
                    last, asker and _ask(asker, account, provider), now, time.time())
                ok = (worker.auth_ok(asker, seat=True, account=account, provider=provider)[0]
                      if asker else None)
                kept.setdefault(provider, {})[account] = _auth(login, ok, now)
        if kept != old:
            config._write_json(path(), kept)
    return kept


def renewed(cfg, provider, account, now=None):
    """Ask `provider`'s `account` login, just made or made again in ak, when it ends, and keep
    the answer with the rest, clearing any standing `out_since`; one that answers nothing and
    had none changes nothing, being amber still if its end was near, which the tick asks every
    time it runs."""
    asker = harness(cfg, provider)
    with _alone():
        answer = asker and _ask(asker, account, provider)
        at = time.time()    # as it answered, before a read that can take its time
        kept = _read_for_update()
        if kept is None:
            return
        last = _kept(kept, provider, account)
        if answer:
            login = _answered(last, answer, time.time() if now is None else now, at, renewed=True)
        elif _number(last.get("out_since")):
            login = _auth(last, True, at)
        else:
            return
        kept[provider] = {**_accounts(kept, provider), account: login}
        config._write_json(path(), kept)


def _answered(last, answer, now, at, renewed=False):
    """`last`, one account's of `read`'s, asked `now` and kept with `answer`, `_ask`'s, where it
    gave one at `at`.

    A login made again in ak (`renewed`), naming its owner, plan or end, over one that named
    one, or one naming another owner or plan than the last named, replaced it: `replaced_at` is
    `at`, after any reading of the old login taken while it was asked, however early the ask
    began.  It goes in the one record, so no reader ever sees it with the old login's plan.
    What an answer cannot name (null) stays `known` until it is named again, so a gap neither
    counts as a replacement nor hides the next; a new owner or login knows none.
    """
    if not answer:
        return {**last, "checked_at": now}
    known = last.get("known") if isinstance(last.get("known"), dict) else {}
    named = {**known, **{key: last[key] for key in ("email", "ends", "plan")
                         if last.get(key) is not None}}
    told = {key: value for key, value in answer.items() if value is not None}
    changed = {key for key in named.keys() & told.keys() - {"ends"} if named[key] != told[key]}
    replaced = bool(named and told) if renewed else bool(changed)
    new = "email" in changed or renewed and replaced
    known = {} if new else {key: value for key, value in named.items() if key not in told}
    login = {**last, **answer, "checked_at": now}
    login.pop("known", None)
    if renewed and "out_since" in login:
        login["out_since"] = None
    return {**login, **({"replaced_at": at} if replaced else {}),
            **({"known": known} if known else {})}


def email(login):
    """Whose `login`, one of `read`'s, is: the email it names, or once signed out (`out_since`)
    the last it named (`known`); None where neither is."""
    known = login.get("known") if _number(login.get("out_since")) else None
    return login.get("email") or (known.get("email") if isinstance(known, dict) else None)


def whose(provider, account=None):
    """The `email` of `provider`'s `account` login."""
    return email(_kept(read(), provider, account or config.DEFAULT_ACCOUNT))


def since(provider, account=None):
    """(email, plan) of `provider`'s `account` login as last answered, either None where not
    known, the plan in `login-end`'s own words: a screen names it as its harness does
    (`Harness.plan_name`); and when that login replaced the one before it (`_answered`), None
    where it replaced none known: from one read, so that time is always that plan's."""
    login = _kept(read(), provider, account or config.DEFAULT_ACCOUNT)
    return login.get("email"), login.get("plan"), login.get("replaced_at")


def _accounts(logins, provider):
    """What `logins`, one of `read`'s, keeps for `provider`: {} for none or nothing usable."""
    accounts = logins.get(provider)
    return accounts if isinstance(accounts, dict) else {}


def _kept(logins, provider, account):
    """What `logins`, one of `read`'s, keeps for that account: {} for none or nothing usable."""
    last = _accounts(logins, provider).get(account)
    return last if isinstance(last, dict) else {}


def remind(cfg, now=None):
    """Refresh, then page the owner once per subscription and local calendar day while its
    login ends within REMIND_WITHIN or has ended: `Acme II login owner@acme.test ends Mon 26
    Oct 04:47 (in 2 days). Log in again from ak.`  The day is in the page's key, so no tick or
    restart pages twice; a new login moves `ends` past the window, or to null, and it stops,
    a page the webhook has not taken yet with it, since only asking again retries one."""
    now = time.time() if now is None else now
    for provider, accounts in refresh(cfg, now).items():
        for account, login in accounts.items():
            when = ending(login, now, REMIND_WITHIN)
            if not when:
                continue
            label = config.account_label(cfg, provider, account)
            whose = f" {email(login)}" if email(login) else ""
            notify.page(f"login:{provider}:{account}:{date.fromtimestamp(now)}", f"{label} login",
                        f"{label} login{whose} {when}. Log in again from ak.")


def ending(login, now, within=WARN_WITHIN):
    """When `login`, one of `read`'s, ends -- `ends Mon 26 Oct 04:47 (in 2 days)`, or `ended
    Mon 26 Oct 04:47` -- while that is `within` seconds away or past, or since its harness's
    `auth seat` refused it (`out_since`); None for one further off or with no end written
    down."""
    if not isinstance(login, dict):
        return None
    ends = login.get("ends")
    out = login.get("out_since")
    if _number(out):
        ended = min(ends, out) if _number(ends) and ends <= now else out
        return f"ended {time.strftime('%a %d %b %H:%M', time.localtime(ended))}"
    if not _number(ends) or ends - now > within:
        return None
    at = time.strftime("%a %d %b %H:%M", time.localtime(ends))
    days = (date.fromtimestamp(ends) - date.fromtimestamp(now)).days
    soon = {0: "today", 1: "tomorrow"}.get(days, f"in {days} days")
    return f"ended {at}" if ends <= now else f"ends {at} ({soon})"
