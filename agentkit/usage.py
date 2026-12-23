"""Subscription meters, budget, and the model pick order.

budget = fraction left / fraction of the window left, taking the minimum across the model's
non-session gate meters. Above 1 means slack to spend; below 1 means ahead of pace. It orders
no pick. A provider the harness reports no meter for at all (`[usage] none`) is neutral at 1.0;
only a failed probe is unknown. A usage-limit reset in hand adds nothing to budget or headroom:
ak never spends one by itself, and one nobody spends is not usage ak can run on.

pace = used% - elapsed% of the meter's window.  Positive means burning faster than the window
refills.  A provider's pace is the max over its meters.  It no longer ranks anything: pace_margin
decides one thing, when a payg provider is allowed in, and it never withholds a model from
anything.

Exhaustion is the one hard exclusion of usage, and it is not a knob: a meter is spent at 100%
used and not one point earlier, because a subscription is bought to be used to the end.
The worker
pick (`pick_order`) takes whatever is left in an order drawn per run among the role's marks;
the orchestrator choice (`ak orch`) ignores every number and draws one of the models marked
for it, one that still has something to spend where there is one.

Credits an adapter reports (`"credits": <number left>`) are usage left past a spent window:
such a provider is not spent, only ranked after every one with a window left (`on_credits`),
because credits cost money and the subscription is already paid.  A `"currency"` beside them,
an ISO code, says they are money in that currency; `"unlimited"` in place of the number says
nothing bounds them.
"""

import contextlib
import fcntl
import hashlib
import itertools
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from . import (cap_share, command_help, config, gitcall, history, logins, money,
               staffing, terminal, turns, usage_probe, usage_turn, worker)
from .harness import UNPAID, limited, load as harness_plugin, says

CACHE_TTL = 300
# A usage endpoint has a rate limit of its own, and everything here wants the same answer: the
# tick, every open menu, `ak usage`, every pick.  So the cadence belongs to the provider rather
# than to the caller -- nobody asks a provider's adapter again inside its cadence, whoever they
# are and whatever for, a refused worker and a spent reset included, and a second caller past
# that age waits on the first one's lock instead of making a second request.  How often that
# is is the harness's own `[usage] probe_every`, a minute where it names none; Claude's names
# fifteen, and its Retry-After outlives even that.  A minute is short enough that a row's
# reading is fresh whenever the endpoint answers: an open menu asks that often, and the tick
# asks whenever it comes round.  Only a probe that brings back no meters leaves a reading to
# age, and past half an hour the row says when it was taken.  Muse's usage call spends
# a model request, so its adapter answers from its own ten-minute cache in between
# (`harness/muse_usage.py`'s `CACHE_TTL`).
# A probe that brings back no meters keeps the reading it could not replace, and that reading
# still counts for PROBE_TRUSTED_FOR: a meter nobody could read again is not a meter nobody ever
# read, and calling one unknown is how a rate limit came to push every run onto the other
# providers.
PROBE_EVERY = 60
PROBE_TRUSTED_FOR = 6 * 3600
AS_OF_AFTER = 1800   # a reading older than this says when it was taken, on its row and under
                     # `ak usage`; a fresher one says nothing, whatever the last probe met
PROVIDER_METERS = "provider meters"
SESSION_SECS = 18000      # the 5h rolling window every harness reports as its session meter
# Percent of a window: an account with less left on any meter runs low (`running_low`),
# whatever its drain; a faster drain raises the line, a slower one never lowers it.
LOW_FLOOR = 5

# --- the usage-limit reset --------------------------------------------------------------------
# A subscription may earn "usage limit resets" that put a spent window back to 0%, of kinds
# that refill different windows; the adapter whose manifest says `[usage] reset` counts what is
# left, in its `usage` answer or with `reset-status`, and spends one with `reset`, and which
# adapter that is is its own toml's to say.
# Only the owner spends one, by hand (`replenish`): nothing here or anywhere in ak does by itself.
DRY_FOR = 3600            # how long a refusal that named no time, beside meters that name none
                          # either, parks its provider: long enough that nothing hands the same
                          # work straight back to it, short enough to cost at most an hour of a
                          # subscription that turns out to have had something left


def margin(cfg):
    """The one knob: points of pace slack.  It lets a payg provider in; it excludes nothing."""
    value = cfg.get("pace_margin", 10)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 100:
        raise config.Error("~/.agentkit/config.toml: pace_margin must be a number "
                           f"in [0, 100) (got {value!r})")
    return float(value)


def _elapsed(meter, now):
    resets_at, window = meter.get("resets_at"), meter.get("window_secs")
    for value in (resets_at, window):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return None
    return max(0.0, min(100.0, 100.0 * (window - (resets_at - now)) / window))


def _normalized(meter, now):
    """A reported meter as every reader of one expects it: with its elapsed% and its pace."""
    elapsed = _elapsed(meter, now)
    return {**{k: v for k, v in meter.items() if k != "retained"},
            "elapsed": None if elapsed is None else round(elapsed, 1),
            "pace": None if elapsed is None else round(meter["used"] - elapsed, 1),
            "exhausted": False}


def _reported(meters, now):
    """The meters an adapter's answer reports, each _normalized, and whether it reported one
    without a name and a numeric used%, which is left out."""
    meters = meters if isinstance(meters, list) else []
    read = [_normalized(meter, now) for meter in meters if isinstance(meter, dict)
            and isinstance(meter.get("name"), str) and _number(meter.get("used")) is not None]
    return read, len(read) < len(meters)


def _resets(harness, account=None, said=None):
    """The usage-limit resets that account still holds, as a reading keeps them (_reset_counts).

    Only an adapter whose manifest says `[usage] reset` has any: the others hold 0 without
    being asked, because a count nobody can spend is not an unknown.  Where its `usage` answer,
    `said`, counts them they are its, because an endpoint may take one request an ask;
    elsewhere `reset-status` counts them.  They are read beside the meters and cached with
    them, for the owner to spend by hand; they rank nothing.
    """
    if not harness_plugin(harness).usage["reset"]:
        return {"resets": 0.0}
    if _number((said or {}).get("resets")) is not None:
        return _reset_counts(said["resets"], said.get("reset_kinds"))
    said = _adapter_json(harness, "reset-status", 30, account) or {}
    return _reset_counts(said.get("available"))


def _reset_counts(count, kinds=None):
    """`resets`, a count of usage-limit resets or None when unknown, and beside a known one
    `reset_kinds` where the adapter names kinds holding any: what each refills differs by kind,
    a weekly reset beside Fable ones on one login, each `{"kind", "left", "usable"}`."""
    count = _number(count)
    if count is None:
        return {"resets": None}
    kinds = [kind for kind in kinds if isinstance(kind, dict) and _text(kind.get("kind"))
             and (_number(kind.get("left")) or 0) > 0] if isinstance(kinds, list) else []
    return {"resets": max(0.0, count), **({"reset_kinds": kinds} if kinds else {})}


def probe_refused(error):
    """The two words for a probe the endpoint would not answer, or None when it answered.

    `429` is the endpoint asking to be asked less often; a 5xx, or a probe that never came back,
    is it being briefly unreachable.  Neither says anything about the credentials the probe went
    out with, so neither may be read as a logout, and neither is a reason to throw away the
    reading it could not replace.  Nothing prints these words: a row says the reading's
    age instead, and this answer only decides whether the probe asks `auth` and whether the
    last reading stands.  A 429 is read in the harness package's words, whole
    (`harness.limited`): one inside a longer number is none.
    """
    text = str(error or "")
    if limited(text):
        return "rate limited"
    if re.search(r"\bHTTP 5[0-9][0-9]\b|timed out", text, re.I):
        return "unavailable"
    return None


def _probe(cfg, provider, now, account=None):
    try:
        harness, via = config.provider_harness(cfg, provider)
        adapter = config.adapter(harness)
    except config.Error as exc:
        return {"provider": provider, "meters": [], "error": f"unknown: {exc}",
                "pace": None, "resets": None, "exhausted": False, "probed_at": now}
    facts = harness_plugin(harness).usage
    said = None      # the adapter's own words for a call that ran; see the `auth` question below
    # one account's meters, the usual login's for none: named to the adapter, whatever a turn
    # this runs under was named, with the provider they are of
    told = {**config.account_env(account), **config.provider_env([provider])}
    argv = ["env", *(f"{k}={v}" for k, v in told.items()), str(adapter), "usage"]
    try:
        if facts["capture"]:
            # a usage call that runs a model shares the caller's deadline, descendants included
            proc = usage_probe.capture(argv)
        else:
            proc = config.run_adapter(argv, timeout=30)
        data = json.loads(proc.stdout)
        if not isinstance(data, dict):
            raise ValueError(f"expected a JSON object, got {type(data).__name__}")
        if proc.returncode != 0:
            data = {"meters": [], "error": f"unknown: {adapter.name} usage exited {proc.returncode}"}
        else:
            said = data.get("error")
        if not isinstance(data.get("meters", []), list):
            raise ValueError("expected a list of meters")
    except subprocess.TimeoutExpired:
        data = {"meters": [], "error": f"unknown: {adapter.name} usage timed out after 30s"}
    except (OSError, ValueError) as exc:
        data = {"meters": [], "error": f"unknown: {adapter.name} usage produced no JSON ({exc})"}
    # `probed_at` is when this adapter was asked, which is when an adapter that measures on
    # demand measured: the cadence below is counted from it.  A refusal is where the two part
    # company -- it has a fresh ask and no fresh measurement -- which is why `_kept` writes the
    # measurement down.
    out = {"provider": provider, "harness": harness, "via": via, "meters": [],
           "error": data.get("error"), "pace": None, **_resets(harness, account, data),
           "exhausted": False, "probed_at": now}
    if "plan" in data:
        # the plan the frame it read names, null included; an answer that read no frame has no
        # key, and keeps the reading's (`_kept`)
        out["plan"] = _text(data["plan"])
    credits = _balance_value(data.get("credits"))
    if credits is not None:
        out["credits"] = credits
        if isinstance(data.get("currency"), str) and data["currency"]:
            out["currency"] = data["currency"]
    retry = _number(data.get("retry_after"))
    if retry is not None and retry > 0:
        # The endpoint's own not-before, in seconds: `_probe_gently` writes it down beside
        # the lock, so the next ask waits for it however it arrives.  It travels with the
        # refusal, whether the reading beside it is kept or replaced.
        out["retry_after"] = retry
    if facts["strips_timestamp"]:
        # an adapter that does not say when it measured leaves that to its own plugin: until
        # something recognises this response, it is not a response with an age
        out["fetched_at"] = None
        harness_plugin(harness).usage_extra(out, data, config.STATE)
    if "plan" in out:
        out["plan_at"] = _taken(out)
    # An adapter error can accompany cached windows or a cached balance. Our own diagnostics
    # below affect only missing or malformed meters, not a genuine balance measurement.
    if not data.get("error"):
        if credits is not None:
            out["credits_at"] = _taken(out)
    elif credits is not None:
        out["probed_credits"] = None
    if not said:
        out["meters"], odd = _reported(data.get("meters"), now)
        if odd:
            out["error"] = (f"unknown: {adapter.name} reported a meter without "
                            "a name and a numeric used%")
    out["pace"] = max((meter["pace"] for meter in out["meters"] if meter["pace"] is not None),
                      default=None)
    if facts.get("none") and not out["error"] and not out["meters"]:
        # No meter is not a failed probe: a harness whose manifest says `[usage] none`
        # reads no budget at all, so the provider is neutral -- but only when the probe
        # itself ran and answered no meters.  A failed probe on any provider, metered or
        # not, stays unknown, and a metered answer is a metered provider.
        out["none"] = True
        why = data.get("none")
        out["none_reason"] = why if isinstance(why, str) and why else "no meter"
    if not out["meters"] and not out["error"] and not out.get("none"):
        out["error"] = "unknown: adapter returned no meters"
    if said and probe_refused(said) is None:
        # Only one party can say whether the credentials are the problem, and it is not the error
        # text: `token`, `401` and `login` turn up in lines a perfectly logged-in seat produces
        # too -- `HTTP 429 ...; token may be expired` is the one that read as a logout for an
        # hour.  So the harness's own `auth` verb is asked, and its `no` is the only thing that
        # ever puts `no login` on a row.  Only the adapter's own words are asked about: an
        # adapter that crashed, timed out or printed nothing usable was never reached at all, and
        # a probe the endpoint refused was asked with credentials it never complained about.
        out["logged_in"] = worker.auth_ok(harness, account=account, provider=provider)[0]
    return out


def _cached_provider(provider, account=None):
    """What the snapshot holds for this provider -- or that account of it -- right now, or {}
    when it holds nothing.

    Read off the file rather than from a caller's copy, because the whole point is to see what
    another process wrote while this one was waiting for its lock.
    """
    try:
        blob = json.loads((config.STATE / "usage.json").read_text(encoding="utf-8"))
        prov = blob["providers"][provider]
        if account is not None:
            prov = prov["accounts"][account]
    except (OSError, ValueError, TypeError, KeyError):
        return {}
    return prov if isinstance(prov, dict) else {}


def _lock(provider, account=None, kind="probe"):
    """The file one provider's probe or turn -- or one account's -- is taken under, and dated by."""
    return config.STATE / (f"{provider}-{kind}.lock" if account is None
                           else f"{provider}.{account}-{kind}.lock")


def _probe_every(cfg, provider):
    """How long one ask of this provider's adapter answers for, in seconds.

    The harness's own `[usage] probe_every` where it names one, else the host's usual minute:
    Claude's endpoint answers every token with 429 when asked too often, so it names fifteen.
    A cadence that is no cadence -- missing, unusable, or nothing -- is the minute as well.
    """
    try:
        harness, _ = config.provider_harness(cfg, provider)
    except config.Error:
        return PROBE_EVERY
    every = _number(harness_plugin(harness).usage.get("probe_every"))
    return every if every is not None and every > 0 else PROBE_EVERY


def _retry_file(provider, account=None):
    """Where the endpoint's own not-before is kept: beside the lock, per provider or account."""
    return config.STATE / (f"{provider}-probe.retry" if account is None
                           else f"{provider}.{account}-probe.retry")


def _note_retry(provider, fresh, now, account=None):
    """Write down the Retry-After this ask came back with, as an absolute not-before.

    `now` is when the answer arrived, not when the ask went out: delay seconds run from
    response receipt.  Beside the lock file rather than in the snapshot, for the same reason
    the last ask is: deleting the snapshot must not buy an earlier ask.  A write that fails
    loses only this ask's own deadline, which the cadence still bounds.
    """
    secs = _number((fresh or {}).get("retry_after"))
    if secs is None or secs <= 0:
        return
    try:
        config.ensure_dirs()
        _retry_file(provider, account).write_text(repr(now + secs))
    except (OSError, ValueError):
        pass


def _cooling(provider, account=None, every=None):
    """Whether this provider's adapter was asked at all -- answered or not -- inside `every`.

    The moment is the one its lock file holds, written under that lock as the request goes out:
    not the snapshot's `probed_at`, which a caller that began its collection earlier can write
    back over a newer one, and which goes with the snapshot when that is deleted.  Each account
    of a provider is asked on its own cadence: they are different logins.  And never before the
    Retry-After of its last refusal, which outlives the cadence: the endpoint named its own
    not-before, and that is the one that is kept.
    """
    every = PROBE_EVERY if every is None else every
    now = time.time()
    if _within(_lock(provider, account), every, now):
        return True
    try:
        until = _number(float(_retry_file(provider, account).read_text()))
    except (OSError, ValueError):
        return False
    return until is not None and now < until


def _within(path, every, now):
    """Whether the moment `path` holds is less than `every` seconds before `now`."""
    try:
        return 0 <= now - float(path.read_text()) < every
    except (OSError, ValueError):
        return False


def _logout_at(prov):
    """When a confirmed logout was last established on `prov`, or None."""
    if not isinstance(prov, dict):
        return None
    at = _number(prov.get("logged_out_at"))
    if prov.get("logged_in") is False:
        fallback = _number(prov.get("probe_failed_at"))
        if fallback is None:
            fallback = _number(prov.get("probed_at"))
        if fallback is not None:
            at = fallback if at is None else max(at, fallback)
    return at


def _kept(cached, fresh, now):
    """`fresh` where the adapter answered with meters, else the reading it could not replace.

    An ask that brings back no meters -- a 429, a 401, a 5xx, a timeout, anything -- keeps the
    last real reading: its meters, the moment they were really measured at and their own error,
    exactly as they stood, and where the ask counted no resets either, the last count of them,
    with `resets_stale_since`, when an ask first failed to count them again.  Three things of
    the failed ask's own are recorded beside them: `probe_error` is what the endpoint said, `probe_failed_at`
    is when it said it, and `stale_since` is when this reading stopped being refreshed -- the
    first failure after the last real answer, which is the age the picker measures its trust
    in the reading against.  Only an answer with meters replaces them -- or a meterless
    harness's own answer, which is a reading with nothing to keep.  A failed ask where
    there is no reading to stand in -- meterless, or never a meter -- keeps that none and
    the ask's own error is the error.  An answer whose every meter is spent is a refusal and
    names only the window it hit: the reading's other windows stand beside it (`_beside`),
    and so does the moment they were measured at, the oldest the row now shows.
    The reading's `plan` is one value beside its meters, the last frame's to name: an answer
    holding the key read a frame and sets it, null included, its meters there or not, and
    every other keeps it.
    """
    cached = cached if isinstance(cached, dict) else {}
    if "plan" not in fresh and "plan" in cached:
        fresh = {**fresh, **{key: cached[key] for key in ("plan", "plan_at") if key in cached}}
    logout_at = _logout_at(cached)
    if fresh.get("meters") or fresh.get("none"):
        # Keep the past logout cutoff when the clock moved forward; drop it on clock step-back.
        if logout_at is not None and logout_at < now:
            fresh = {**fresh, "logged_out_at": logout_at}
        retained = _beside(cached.get("meters"), fresh.get("meters"), now)
        if not retained:
            return fresh
        # Clamp retained ages from a faster pre-step-back clock so corrected-time turns can win.
        kept_at = _taken(cached)
        if kept_at is not None and kept_at > now:
            kept_at = now
        meters = fresh["meters"].copy()
        for meter in retained:
            at = _meter_time(meter, cached, kept_at)
            meters.append({**meter, "retained": True,
                           "measured_at": min(at, now) if at is not None else None})
        asked = {name: at for name, at in _meter_asked(cached).items()
                 if any(m.get("name") == name for m in meters)}
        asked.update(_meter_asked(fresh))
        return {**fresh, "meters": meters, "fetched_at": kept_at,
                "measured_at": _taken(fresh), "probed_meters": asked}
    since = _number(cached.get("stale_since")) if cached.get("probe_error") else None
    keys = ("meters", "credits", "currency", "notes", "none", "none_reason")
    if _number(fresh.get("resets")) is None and _number(cached.get("resets")) is not None:
        # The count's age is its own: a turn refreshes the meters and a spend the count.
        fresh = {**fresh, "resets_stale_since": now}
        keys += ("resets", "reset_kinds", "resets_stale_since")
    if cached.get("meters") and not cached.get("none"):
        # Only a reading with meters has an error of its own to keep over the failed ask's.
        keys += ("measured_at", "probed_meters", "error")
    kept = {key: cached[key] for key in keys if key in cached}
    # The ask that follows is this moment's; the measurement is not, so it is written down
    # here rather than inferred from it.
    kept["fetched_at"] = _taken(cached)
    out = {**fresh, **kept, "probe_error": fresh.get("error"), "probe_failed_at": now,
           "stale_since": now if since is None else since}
    if "credits_at" in fresh and "credits" in fresh:
        out.pop("credits_at", None)
        out["probed_credits"] = {
            "credits": fresh["credits"],
            **({"currency": fresh["currency"]} if "currency" in fresh else {}),
            "at": fresh["credits_at"],
        }
    elif "credits" in out:
        out.pop("credits_at", None)
        out["probed_credits"] = None
    fresh_at = _number(fresh.get("logged_out_at"))
    if fresh.get("logged_in") is False:
        at = now if fresh_at is None else max(now, fresh_at)
        out["logged_out_at"] = at if logout_at is None else max(at, logout_at)
    elif logout_at is not None:
        out["logged_out_at"] = logout_at if fresh_at is None else max(fresh_at, logout_at)
    return out


def _beside(old, new, now):
    """The windows of `old` that stand beside `new` when every meter of it is spent.

    An answer that is all spent is a refusal: it says when the window it hit opens again and
    nothing about the others.  So the week a 5-hour refusal leaves out keeps the reading it
    had, marked `retained` when a probe merge (`_kept`) keeps it so display can hide what that
    probe did not measure while scheduling still reads it; an answer with any room in it is a
    whole reading and replaces all of `old`.  Windows are told apart by their length, because
    a refusal names its meter in its own words, not always the name its reading gives that
    window.
    """
    if not new or any(m["used"] < 100 for m in new):
        return []
    # list, not set: adapter JSON can put unhashable values in window_secs
    named = [m.get("window_secs") for m in new]
    return [m for m in old or []
            if isinstance(m, dict) and _number(m.get("used")) is not None
            and m.get("window_secs") not in named and not _past(m, now)]


def _meter_time(meter, record, stood):
    """A mixed reading's measured_at belongs only to the windows that probe measured."""
    at = _number(meter.get("measured_at"))
    if at is not None:
        return at
    return stood if meter.get("retained") else _number(record.get("measured_at", stood))


def _taken(prov):
    """When this reading was measured: its `fetched_at`, and only where no reading ever wrote
    that down the last ask's `probed_at`.  A reading that recorded neither, or neither as a
    number, has an age nobody can vouch for, which is not an age: None.
    """
    return _number(prov["fetched_at"] if "fetched_at" in prov else prov.get("probed_at"))


def _ask_probe(cfg, provider, now, account=None):
    """`_probe`, with each answered meter dated by when it was both asked and measured."""
    fresh = _probe(cfg, provider, now, account)
    probed, taken = _number(fresh.get("probed_at")), _taken(fresh)
    if (fresh.get("meters") and not fresh.get("probe_error")
            and probed is not None and taken is not None):
        at = min(probed, taken)
        fresh = {**fresh, "probed_meters": {
            m["name"]: at for m in fresh["meters"]
            if isinstance(m, dict) and isinstance(m.get("name"), str)}}
    return fresh


def _meter_asked(prov):
    """{meter_name: when a probe last asked and measured every cap of that name}, for `prov`'s
    probed meters; a turn's ask is its meters' own (`asked_at`)."""
    if not isinstance(prov, dict) or not isinstance(prov.get("probed_meters"), dict):
        return {}
    return {name: at for name, value in prov["probed_meters"].items()
            if isinstance(name, str) and (at := _number(value)) is not None}


def _probe_gently(cfg, provider, account=None, turn=False):
    """`_probe`, but at most once per cadence per provider across this whole host.

    Whoever asks -- the tick, an open menu, `ak usage`, a pick, a refused worker, a spent
    reset -- a reading younger than that is the answer, and only the first caller past it
    probes.  The cadence is the harness's own (`_probe_every`), and a Retry-After outlives
    it.  The probe writes the moment down in the provider's lock file, under that lock,
    before it asks, and every caller reads it under the same lock, so a second caller waits
    for the first one's answer instead of taking the reading from before it, or making a
    second request of an endpoint that has a rate limit of its own.  The clock is read there
    and not when the caller began: a caller reading several providers one after another asks
    each at its own moment.
    Every probe under that lock is bounded -- 30 seconds for an adapter that runs no model, Muse's own
    budget for the one that does -- so the wait for it is bounded as well, and a holder that
    dies gives the lock back with its file.

    The answer goes into the cache the moment it exists rather than when the caller has finished
    reading the other providers, because that is what the caller waiting on this lock comes back
    to read: an answer nobody can see yet is an answer nobody can be spared a request by.

    A provider that lists `accounts` is each of them read that way, every one with its own
    mark, under the provider: the provider's own fields are then the account a worker turn
    runs on next (`_gate_flags`).  What comes back is the record as the cache holds it, with
    the mark in force on it; with `turn`, inside the cadence, as a turn read it (`_read_by_turn`).
    """
    names = config.accounts(cfg, provider) if account is None else []
    if names:
        now = time.time()
        read = {name: _without_past(_probe_gently(cfg, provider, name, turn), now, "the adapter")
                for name in names}
        return _gate_flags({provider: {"provider": provider, "accounts": read}}, now, cfg)[provider]
    lock = _lock(provider, account)
    try:
        config.ensure_dirs()
        handle = lock.open("a")          # never "w": the file keeps when it was last asked
    except OSError:
        now = time.time()                # no lock to take: still one probe
        fresh = _ask_probe(cfg, provider, now, account)
        done = time.time()
        _note_retry(provider, fresh, done, account)
        if fresh.get("logged_in") is False:
            fresh = {**fresh, "logged_out_at": max(now, done)}
        cached = _cached_provider(provider, account)
        fresh = _keep_probed(provider, account, cached, fresh)
        return _onto(cached, _kept(cached, fresh, now), now)
    with handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        # Whoever we waited for has written their answer by now, and it is this one.
        cached = _cached_provider(provider, account)
        if not _cooling(provider, account, _probe_every(cfg, provider)):
            now = time.time()
            lock.write_text(repr(now))
            fresh = _ask_probe(cfg, provider, now, account)
            done = time.time()
            _note_retry(provider, fresh, done, account)
            if fresh.get("logged_in") is False:
                fresh = {**fresh, "logged_out_at": max(now, done)}
            fresh = _keep_probed(provider, account, cached, fresh)
            # The mark on disk travels with the record that replaces it (`_onto`), not the one
            # `cached` held: a mark made since, or a credit that lifted it since, is the later
            # word.
            return _patch(provider, _kept(cached, fresh, now), account)
    # out of the lock, which the turn's reading is written under (`record_turn_meters`)
    return _read_by_turn(cfg, provider, account, cached) if turn else cached


def _read_by_turn(cfg, provider, account, cached):
    """`cached`, or where a meter its harness's turns read (`turn_windows`) is spent in it and
    not past its reset, what one turn on that login read (`usage_turn`), measured as it began:
    between two asks of the endpoint a login with room is read by its own turns and seats, and
    a spent one has neither, so a window back early showed up to eighteen minutes late.

    One turn a login inside PROBE_EVERY, whoever refreshes: its lock file holds when the last
    began, written under that lock, and a caller finding it held reads what is kept rather than
    wait on the turn in flight.
    """
    try:
        harness, _ = config.provider_harness(cfg, provider)
    except config.Error:
        return cached
    windows, now = harness_plugin(harness).turn_windows, time.time()
    if not any(isinstance(m, dict) and m.get("name") in windows and not _past(m, now)
               and (_number(m.get("used")) or 0) >= 100 for m in cached.get("meters") or []):
        return cached
    # the usual login goes by None and `default`, by whether accounts are listed: one login
    lock = _lock(provider, None if account == config.DEFAULT_ACCOUNT else account, "turn")
    try:
        handle = lock.open("a")
    except OSError:
        return cached
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return cached
        began = time.time()     # under the lock, so never before the last turn began
        if _within(lock, PROBE_EVERY, began):
            return cached
        lock.write_text(repr(began))
        record_turn_meters(cfg, provider, usage_turn.meters(harness, account), account,
                           now=began, asked=True)
        # Return the latest cache entry even when a newer probe superseded this turn.
        return _cached_provider(provider, account) or cached


def _keep_probed(provider, account, cached, fresh):
    """`fresh`, its meters kept (`_keep`) when they were measured after the reading the
    snapshot holds, spent or not: an adapter's own cache read again, or a refused probe, is no
    new reading.  One read again is the snapshot's own reading, so a cap of it read as the
    snapshot holds it, beside a shared week, holds what it held there."""
    at, stood = _taken(fresh), _taken(cached)
    meters = fresh.get("meters")
    if not meters or at is None or (stood is not None and at < stood):
        return fresh
    if stood is None or at > stood:
        return {**fresh, "meters": _keep(provider, account, meters, at, "probe",
                                         {**_record(cached), **fresh})}      # as `_kept` leaves it
    if _holding_week(meters) is None:
        return fresh
    held = {_as_read(m): m["held"] for m in cached.get("meters") or []
            if isinstance(m, dict) and "held" in m}
    return {**fresh, "meters": [{**m, "held": held[_as_read(m)]} if _as_read(m) in held else m
                                for m in meters]}


def _as_read(meter):
    """Which reading of which cap a meter is: two alike hold alike."""
    return (_text(meter.get("name")), _text(meter.get("scope")), _number(meter.get("used")),
            _number(meter.get("resets_at")))


def _holding_week(meters, now=None):
    """The shared week a cap's hold is in points of among `meters`: their `weekly_all`, no
    model's own cap, still running now; None where they hold none."""
    now = time.time() if now is None else now
    return next((m for m in (meters if isinstance(meters, list) else ())
                 if isinstance(m, dict) and m.get("name") == "weekly_all"
                 and not m.get("scope") and not _past(m, now)), None)


def _keep(provider, account, meters, at, source, reading, beside=()):
    """One fresh reading's meters, each a row of history.db's `meter_readings`, with the plan
    its login is on now by `reading`, its record (`plan_on`), and the scope its provider names; and
    returned as the snapshot holds them: where they and the login's meters they stand `beside`
    hold its shared week (`_holding_week`), each model's own cap of them with the part of that
    week held for it (`cap_share.held`)."""
    account = account or config.DEFAULT_ACCOUNT
    plan = plan_on(reading, *logins.since(provider, account)[1:])
    history.keep_readings([(provider, account, meter["name"], meter["used"],
                            _number(meter.get("resets_at")), _number(meter.get("window_secs")),
                            at, source, plan, _text(meter.get("scope"))) for meter in meters])
    week = _holding_week([*meters, *beside])
    return meters if week is None else cap_share.held(provider, plan, account, week["name"],
                                                      meters, at)


def _adapter_json(harness, verb, timeout, account=None, words=()):
    """The one JSON object `<adapter> <verb> <words>` printed about that account, the usual
    login for none whatever the caller's was, or None when it said nothing usable."""
    try:
        proc = config.run_adapter([str(config.adapter(harness)), verb, *words], timeout=timeout,
                                  env={**os.environ, **config.account_env(account)})
        data = json.loads(proc.stdout)
    except (config.Error, subprocess.TimeoutExpired, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _number(value):
    """`value` as a float when it really is a finite number a float holds, else None -- True is
    not a 1 here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _timestamp(value):
    """`value` when it is a non-NaN number (preserving exact ints), else None."""
    return (value if isinstance(value, (int, float)) and not isinstance(value, bool)
            and value == value else None)


def _clock_time(value):
    """`value` when `time.localtime` accepts it (preserving exact ints), else None."""
    if _timestamp(value) is None or (isinstance(value, float) and not math.isfinite(value)):
        return None
    try:
        time.localtime(value)
    except (OverflowError, OSError, ValueError):
        return None
    return value


def _format_clock(value, fmt="%Y-%m-%d %H:%M"):
    """`value` formatted in local time with `fmt`, or None where `localtime`/`strftime` refuse it."""
    if _timestamp(value) is None or (isinstance(value, float) and not math.isfinite(value)):
        return None
    try:
        return time.strftime(fmt, time.localtime(value))
    except (OverflowError, OSError, ValueError):
        return None


def _text(value):
    """`value` when it is a string with something in it, else None: an adapter's odd answer
    is no column of a row SQLite refuses whole."""
    return value if isinstance(value, str) and value else None


def _past(meter, now):
    """True once this meter's window has rolled over, so its used% answers for nothing."""
    resets_at = meter.get("resets_at")
    return (isinstance(resets_at, (int, float)) and not isinstance(resets_at, bool)
            and resets_at <= now)


def _without_past(prov, now, name):
    """`prov` minus every meter whose window has rolled over, with its pace re-derived.

    Dropping past-reset meters is on purpose: display work never changes which meters `collect`
    keeps.
    """
    meters = [m for m in prov.get("meters") or [] if not _past(m, now)]
    paces = [m["pace"] for m in meters if m.get("pace") is not None]
    extra = ({"probed_meters": {k: v for k, v in _meter_asked(prov).items()
                                if any(m.get("name") == k for m in meters)}}
             if "probed_meters" in prov else {})
    if prov.get("none") and not prov.get("error"):
        return {**prov, **extra, "meters": meters, "pace": max(paces, default=None)}
    if meters or prov.get("error"):
        error = prov.get("error")
    elif prov.get("meters"):
        error = f"unknown: every meter {name} reports has already reset"
    else:   # its reading gone or never taken: it had no window to roll over
        error = f"unknown: {name} returned no meters"
    return {**prov, **extra, "meters": meters, "pace": max(paces, default=None), "error": error}


def _reread(cfg, provider, cached, now):
    """A cached provider carrying a meter past its reset, read again.

    Probing is the real answer -- the adapter reports the window that replaced it, and for
    meta, the adapter refreshes its cached model probe after a quota window resets.
    But an adapter is free to hand back the window that just rolled over, and a
    provider config.toml no longer defines has no adapter left to ask at all, so the spent
    meters are dropped from whatever comes back: nothing past its reset survives the read.

    A rolled window is no reason to ask twice inside the host's probe cadence, so this waits for
    it like everything else: until then the spent meters are simply gone, and the row says the
    window reset rather than showing a percentage that answers for a week nobody has any more.
    """
    try:
        return _without_past(_probe_gently(cfg, provider), now, "the adapter")
    except config.Error:
        return _without_past(cached, now, "the cache")


def _gate_flags(providers, now, cfg, provider=None):
    """Stamp `exhausted` at 100% used, retaining the orchestrator's reset-aware flag separately.

    The meters are cached for up to CACHE_TTL, so a flag computed when they were fetched could
    answer for a window that has since rolled over, or for an agentkit version that drew the
    line somewhere else.  Nothing decides on a cached verdict: it is re-derived on every read,
    and headroom and budget are re-derived here with it.
    """
    for name, prov in providers.items():
        # Several subscriptions: each is flagged on its own, and the provider is the one a
        # worker turn runs on next -- another account with room before the usual login,
        # the usual one only when none of them has any, then the most budget, then the
        # order the config lists them in -- so it is spent only when all of them are.
        # An account nobody could read ranks with the usual login and after it: its
        # login may be the very thing that failed, and a turn there parks on it.
        accounts = _gate_flags(_logins(cfg, name, prov), now, cfg, name)
        if accounts:
            best = min(accounts, key=lambda account: _worker_rank(account, accounts[account]))
            prov.clear()
            prov.update(accounts[best], accounts=accounts, account=best)
        # A quota the harness recorded when it refused a run is the reading at once: it is a
        # file and no request, so neither the snapshot's five minutes nor the probe's cadence
        # stands between it and a pick.  It is normalized as a probed meter is, because every
        # reader of the snapshot -- the table, the menu, the pick -- reads a probed one.  It
        # names only the window it hit, so the week beside it stays (`_beside`).
        recorded = harness_plugin(prov.get("harness")).usage_recorded(config.STATE, now)
        if recorded:
            asked = _meter_asked(prov)
            fresh = [_normalized(meter, now) for meter in recorded]
            meters = fresh + _beside(prov.get("meters"), fresh, now)
            kept = {m.get("name") for m in meters} - {m.get("name") for m in fresh}
            prov.update(meters=meters, error=None,
                        probed_meters={k: v for k, v in asked.items() if k in kept})
        # a provider that refused a worker is parked until it said it would have
        # capacity, or until the meter that showed the refusal opens a new window or falls,
        # each refusal on its own; the login is spent only where they park every model of it
        held = _in_force(prov, _marks(prov), now)
        kept = _with(prov, held)
        prov.clear()
        prov.update(kept)
        parked = bool(held) and all(any(_parks(cfg, model, prov, mark) for mark in held)
                                    for model, entry in config.model_entries(cfg).items()
                                    if entry.get("provider") == (provider or name))
        spent = False
        for meter in prov.get("meters") or []:
            resets_at = meter.get("resets_at")
            pending = (isinstance(resets_at, (int, float)) and not isinstance(resets_at, bool)
                       and resets_at > now)
            # `resets_at` is the word the adapters and the cache use; `reset_at` is the one
            # `--json` promises its readers, so it is derived here with everything else and a
            # cache written before it existed carries it too -- `null` when nobody knows.
            meter["reset_at"] = _number(resets_at)
            meter["tier_a_exhausted"] = meter["used"] >= 100 and pending
            meter["exhausted"] = meter["used"] >= 100
            spent = spent or meter["exhausted"]
        # a spent window with credits left is usage left, ranked after every window still open
        prov["on_credits"] = spent and credits_left(prov) > 0
        prov["exhausted"] = parked or (spent and not prov["on_credits"])
        split = _split_week(cfg, name, prov)
        # Derived on every read, including old caches and changes to config.toml.
        prov.pop("effective_used", None)
        prov.pop("gap", None)
        if split:
            prov["gap"] = split["gap"]
        meters = prov.get("meters") or []
        prov["pace"] = max((m["pace"] for m in meters if m.get("pace") is not None),
                           default=None)
        prov["headroom"] = provider_headroom(prov, cfg, name)
        budget, prov["budget_reason"] = provider_budget(prov, now)
        prov["budget"] = round(budget, 3)
    return providers


_WRITES = itertools.count()   # a temporary name of each writer's own; see `_write`
EARLIER = "exhausted_earlier"     # the refusals in force beside the newest, each its own fields
MARK = ("exhausted_until", "exhausted_at", "exhausted_ends", "exhausted_used", "exhausted_by",
        "exhausted_meters", "exhausted_model", EARLIER)
SCOPED = "scoped_resets"    # {scope: {"spent_at", "names"}}: the last reset of each one cap


def _write(change, fetched_at=None):
    """Read the snapshot, `change(providers, now)` it, write it back, and return what `change`
    returned -- all under the one lock every writer of the snapshot takes.

    The tick, every menu's probe thread, every `ak usage`, every probe, every refusal and every
    credit write this one file.  Each writer hands in only its own change, applied to the file
    as it stands under the lock, never to a copy it read before: a copy written back is how a
    mark a credit had lifted came back, and how a record written meanwhile went.  So the slow
    part of a write -- a probe, a credit, an adapter -- is done before the lock is taken, and
    nothing that only reads takes it at all: the file is only ever replaced whole, through a
    temporary name of this writer's own that it takes away again.

    The snapshot's own clock, `fetched_at`, stays as it is unless given.  A snapshot that was
    not there is not one anybody assembled, so it starts stale, and the next read assembles the
    rest rather than answering with one provider for five minutes.
    """
    cache = config.STATE / "usage.json"
    config.ensure_dirs()
    with cache.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Only an absent file or one read as no snapshot starts empty; any other OSError, or an
        # entry on disk whose read fails with ENOENT, leaves _write before `change`.  Review of
        # #4049, 22 Nov 2026: a mode-0200 snapshot with meters and a parking mark, then
        # `usage.answered` for another provider, left `{"fetched_at": 0.0, "providers": {}}`.
        try:
            blob = json.loads(cache.read_text(encoding="utf-8"))
            providers = dict(blob["providers"])
        except FileNotFoundError:
            try:
                cache.lstat()
            except FileNotFoundError:
                blob, providers = {}, {}
            else:
                raise
        except (ValueError, TypeError, KeyError):
            blob, providers = {}, {}
        out = change(providers, time.time())
        if fetched_at is None:
            fetched_at = _number(blob.get("fetched_at"))
        tmp = cache.with_suffix(f".tmp-{os.getpid()}-{next(_WRITES)}")
        try:
            tmp.write_text(json.dumps({"fetched_at": fetched_at or 0.0, "providers": providers}))
            tmp.replace(cache)
        finally:
            tmp.unlink(missing_ok=True)
    return out


def _record(value):
    return value if isinstance(value, dict) else {}


def account_reading(prov, account=None):
    """One login's reading. With accounts, the top level is a worker pick (_gate_flags)."""
    prov = _record(prov)
    if account is None:
        account = config.DEFAULT_ACCOUNT
    if "accounts" in prov:
        return _record(_record(prov["accounts"]).get(account))
    return prov if account == config.DEFAULT_ACCOUNT else {}


def _onto(old, new, now):
    """`new`, a writer's reading, over `old`, the record the file holds: with `old`'s mark, and
    the later of the two's last resets (`_last_resets`).

    A mark is made by the refusal that makes it (`mark_exhausted`) and by nothing else, so any
    mark on another writer's reading is the file's from when that reading began, and is not
    written back.  Each mark the file holds stays while it is in force against what is written
    (`_in_force`): its deadline, or a fresh window with room, ends it as it ends every mark,
    and so does the record's last reset (`_lifts`).  A reading knows nothing of a reset spent
    while it was asked, so the file's stays: without it, a refusal made before the credit and
    written after that reading would park its models to its deadline.
    """
    record = {**new, **_last_resets(old, new)}
    return _with(record, _in_force(record, [mark for mark in _marks(old)
                                            if not _lifts(record, mark)], now))


def _last_resets(*records):
    """The latest reset `records` hold of the login (`reset_spent_at`) and of each scope
    (`SCOPED`), as a record's fields: none where none was spent."""
    def at(credit):
        return _number(_record(credit).get("spent_at")) or 0

    spent = max(_number(_record(each).get("reset_spent_at")) or 0 for each in records)
    scoped = {}
    for each in records:
        for scope, credit in _record(_record(each).get(SCOPED)).items():
            if at(credit) > at(scoped.get(scope)):
                scoped[scope] = credit
    return {**({"reset_spent_at": spent} if spent else {}), **({SCOPED: scoped} if scoped else {})}


def _lifts(record, mark):
    """Whether a reset spent on `record` lifts the refusal `mark`: one made since refused
    the window that credit opened, and stays; one made then or before refused what it replaced.

    A credit of the login (`reset_spent_at`) refilled every cap of it, so lifts that refusal.
    A credit of a scope (`SCOPED`) refilled that cap alone, so lifts it only where it can have
    come from that cap: its meters (`exhausted_meters`) name none, a meter of that scope, or a
    name that cap had when the credit was spent, as a mark made before marks named scopes does.
    Nothing is read from the meters, as what a credit read back may be missing or partial: a
    refusal it leaves ends as any refusal does (`_in_force`).
    """
    def before(credit_at):
        return credit_at is not None and (_number(mark.get("exhausted_at")) or 0) <= credit_at

    named = mark.get("exhausted_meters")
    named = named if isinstance(named, list) else []
    return before(_number(record.get("reset_spent_at"))) or any(
        before(_number(credit.get("spent_at"))) and (not named or any(
            r[1:] == [scope] if isinstance(r, list) else r in (credit.get("names") or [])
            for r in named))
        for scope, credit in _record(record.get(SCOPED)).items() if isinstance(credit, dict))


def _store(cfg, providers, now, fetched_at=None, counted=None):
    """Write what `collect` answers, derived from the cache as it stands now, and return it.

    Every probe, credit, refusal and turn has written its own change the moment it had it, so
    the file holds each of them, a mark made while this read was under way included, and
    `providers` -- this read's own copies, taken before its probes and credits went out -- can
    be older than any: a copy stands in only for a record the file does not hold.  What the
    read itself adds is derived here from the record the file holds: the accounts the config
    lists, the meters past their reset dropped, the reset counts it asked for where none is
    written yet (`counted`, by provider, of the account it asked about), and the flags
    (`_gate_flags`).  A provider the config no longer has goes.
    """
    def rolled(record):
        past = any(_past(meter, now) for meter in record.get("meters") or [])
        return _without_past(record, now, "the adapter") if past else dict(record)

    def change(disk, _):
        for name in [name for name in disk if name not in cfg["providers"]]:
            del disk[name]
        for name, mine in providers.items():
            prov = rolled(disk[name] if isinstance(disk.get(name), dict) else mine)
            listed = config.accounts(cfg, name)
            if listed:
                theirs, ours = _record(prov.get("accounts")), _record(mine.get("accounts"))
                prov["accounts"] = {account: rolled(_record(theirs.get(account))
                                                    or _record(ours.get(account)))
                                    for account in listed}
            asked = mine.get("account")
            record = prov["accounts"][asked] if listed and asked in prov["accounts"] else prov
            if name in (counted or {}) and _number(record.get("resets")) is None:
                # a count written since -- the one a credit left -- is the later word
                record.update(counted[name])
            disk[name] = prov
        return _gate_flags({name: disk[name] for name in providers}, now, cfg)
    return _write(change, fetched_at)


def _patch(provider, prov, account=None, *, mark=None, keep_balance=False):
    """Put one freshly read provider -- or account of one -- into the cache as it stands now,
    leaving the others and their age alone, and return the record as written.

    fetched_at stays put for exactly the reason `collect` keeps it when it re-reads one
    provider: reading one must not stamp the others, which were not read, as newly measured.
    `mark` is a refusal's change instead of a reading: those fields go onto the record the
    file holds, or onto `prov` where it holds none, beside the refusals in force there --
    unless that record's last reset lifts it (`_lifts`), however late the refusal is written.
    `keep_balance` is for a meter-only write (a reset or turn): it carries the latest
    display-established balance (or its absence) from the disk row for that same account
    instead of letting a stale pre-call snapshot supply one.
    """
    def change(providers, now):
        old = _record(providers.get(provider))
        theirs = _record(old.get("accounts"))
        mine = old if account is None else _record(theirs.get(account))
        base = mine or prov
        if mark and _lifts(base, mark):
            return base
        incoming = _carry_balance(mine, prov) if keep_balance and not mark else prov
        record = (_with(base, [mark, *_in_force(base, _marks(base), now)]) if mark
                  else _onto(mine, incoming, now))
        providers[provider] = (record if account is None
                               else {**old, "accounts": {**theirs, account: record}})
        return record
    try:
        return _write(change)
    except OSError:
        return change({}, time.time())   # a cache that cannot be written costs a re-probe


def _fresh_window(prov, mark, now):
    """Whether the meter that showed the refusal `mark` records now has room again: a later
    reset, or a lower reading asked after the refusal.

    That meter is the one `mark_exhausted` named (`exhausted_by`, as `_names` reads it).  Another
    meter's new window says nothing of the refusal: the 5-hour session rolling over under a weekly
    refusal leaves that week as spent as it was, and neither does Opus's cap of Fable's name.
    A mark that names none ends at its deadline alone, as does one made before marks named
    scopes whose name caps of two scopes share: which of them it was, and so whose reset and
    level it kept under that name, is recorded nowhere.
    Only reported reset times identify a replacement, and inside the same window only a reading
    asked after the refusal that fell by more than a point of jitter counts: a meter below 100
    that never fell is not permission to be refused again.
    """
    by = mark.get("exhausted_by") if isinstance(mark, dict) else None
    name = by[0] if isinstance(by, list) and len(by) == 2 else by
    if not isinstance(prov, dict) or not isinstance(name, str) or not name:
        return False
    matched = [m for m in prov.get("meters") or [] if isinstance(m, dict) and _names(by, m)]
    if len({_key(m) for m in matched}) != 1:
        return False
    ends = mark.get("exhausted_ends")
    old = _number(ends.get(name)) if isinstance(ends, dict) else None
    levels = mark.get("exhausted_used")
    at = _number(mark.get("exhausted_at"))
    probed = _meter_asked(prov).get(name)
    # Marks written before `exhausted_used` existed named a meter only at 100%+.
    stood = (_number(levels.get(name)) if isinstance(levels, dict)
             else 100.0 if "exhausted_used" not in mark else None)

    def cleared(m):
        used = _number(m.get("used"))
        if used is None or used >= 100 or _past(m, now):
            return False
        end = _number(m.get("resets_at"))
        if old is not None and end is not None and end > old:
            return True
        asked = _number(m.get("asked_at", probed))
        return (at is not None and asked is not None and asked > at
                and stood is not None and round(stood - used, 6) > 1)

    return any(cleared(m) for m in matched)


def _marks(record):
    """The refusals `record` holds, newest first, each its own `MARK` fields: the one on it,
    then those still in force beside it when it was made (`EARLIER`)."""
    if not isinstance(record, dict):
        return []
    earlier = record.get(EARLIER) if isinstance(record.get(EARLIER), list) else []
    return [{key: mark[key] for key in MARK if key in mark and key != EARLIER}
            for mark in [record, *earlier]
            if isinstance(mark, dict) and _number(mark.get("exhausted_until")) is not None]


def _in_force(prov, marks, now):
    """Those of `marks` still in force against `prov`, the reading: each until its own deadline.

    A provider that has just refused a worker is parked until it says it has capacity again,
    and the meters it reports meanwhile are not that answer: the one that is, is the time the
    refusal itself named.  Once that time is behind us the mark is gone and the probe decides.
    A new window with room on the meter that showed the refusal, or an asked reading where that
    meter has fallen, ends it sooner and is that same answer (`_fresh_window`).  Two refusals
    are two answers: neither ends the other, nor parks the models only the other was meant for.
    """
    return [mark for mark in marks
            if mark["exhausted_until"] > now and not _fresh_window(prov, mark, now)]


def _with(prov, marks):
    """`prov` holding `marks`, newest first: the newest one's fields its own, the rest beside."""
    record = {key: value for key, value in prov.items() if key not in MARK}
    if marks:
        record.update(marks[0])
    if marks[1:]:
        record[EARLIER] = marks[1:]
    return record


def _on_disk(cfg):
    """The config as config.toml holds it now: what says which providers and accounts exist
    wherever this module reads or writes the snapshot.

    A caller can hold its copy for hours -- a menu sitting in `c`, an `ak run` -- and a read
    lays the file out for the providers and accounts it takes to exist: one with a copy from
    before an account was added read the provider as one login over both accounts' readings.
    `cfg`, the caller's copy, stands in only where there is no such file, or it cannot be read.
    """
    try:
        return _config_now(cfg)
    except (OSError, config.Error):
        return cfg


def _config_now(cfg):
    """The config as config.toml holds it now, `cfg` where there is no such file; one that
    cannot be read raises, a symlink loop too, which `Path.exists` calls no file."""
    try:
        (config.HOME / config.CONFIG_NAME).stat()
    except FileNotFoundError:
        return cfg
    return config.load()


def collect(cfg, *, refresh=False):
    """Providers keyed by name, from a <=5 min cache.

    A meter can outlive its own window inside those five minutes, so whoever owns one is read
    again before anything is answered: the cache never reports a meter past its reset.  A cold
    read is held to the same rule -- an adapter is free to report a window that has already
    rolled over -- so nothing past its reset survives into the output or into the cache.

    No read spends a usage-limit reset; only the owner does (`replenish`).  Muse's adapter
    still owns its longer probe cache: reading it does not force a paid request.

    A refresh is not a licence to probe, and neither is deleting state/usage.json:
    `_probe_gently` holds every caller to one request per provider per its harness's cadence,
    so what either really bypasses is this snapshot, not the adapters behind it. The snapshot's own
    `fetched_at` is when it was last assembled, which is what the five minutes above are
    counted from.
    """
    cfg = _on_disk(cfg)
    cache = config.STATE / "usage.json"
    now = time.time()
    try:
        blob = json.loads(cache.read_text(encoding="utf-8"))
        if not isinstance(blob, dict):
            blob = {}
    except (OSError, ValueError):
        blob = {}
    if not refresh:
        try:
            if now - blob.get("fetched_at", 0) <= CACHE_TTL and isinstance(blob["providers"], dict):
                # a provider the config no longer has is neither read again nor shown, however
                # fresh its cached reading
                providers = {name: prov for name, prov in blob["providers"].items()
                             if name in cfg["providers"]}
                # ... and so is one read before the config listed the accounts it lists now
                rolled = [name for name, prov in providers.items()
                          if any(_past(m, now) for record in [prov, *_record(prov.get("accounts")).values()]
                                 for m in _record(record).get("meters") or [])
                          or list(prov.get("accounts") or []) != config.accounts(cfg, name)]
                for name in rolled:
                    providers[name] = _reread(cfg, name, providers[name], now)
                missing = [name for name, prov in providers.items()
                           if _number(prov.get("resets")) is None]
                counted = {}
                for name in missing:
                    try:
                        harness, _ = config.provider_harness(cfg, name)
                    except config.Error:
                        continue      # a provider no harness runs: nothing to ask
                    counted[name] = _resets(harness, providers[name].get("account"))
                    providers[name].update(counted[name])
                if rolled or missing:
                    # fetched_at stays put: re-reading one provider must not extend the cache
                    # over the others, which were not re-read
                    providers = _store(cfg, providers, now, counted=counted)
                return Readings(_gate_flags(providers, now, cfg))
        except (OSError, ValueError, TypeError, KeyError):
            pass
    providers = {name: _without_past(_probe_gently(cfg, name, turn=refresh), now, "the adapter")
                 for name in cfg["providers"]}
    # What is answered is what was written, a mark another worker made meanwhile included.
    providers = _store(cfg, providers, now, now)
    return Readings(_gate_flags(providers, now, cfg))


def held(cfg):
    """What `collect` answers from the snapshot, however old, asking no adapter and waiting on
    none, so a screen is up at once: a provider the config no longer has left out, a meter past
    its reset dropped, each account's too, and the flags derived again.  {} with none held; the
    menu's probe and the tick keep it current."""
    now, providers = time.time(), {}
    for name, prov in staffing._cached_providers().items():
        if name not in cfg["providers"] or not isinstance(prov, dict):
            continue
        listed = config.accounts(cfg, name)
        if listed:
            # An empty entry could put an unread login ahead of a working spare on a seat move.
            providers[name] = {"accounts": {
                account: _without_past(record, now, "the cache")
                for account in listed if (record := account_reading(prov, account))}}
        else:
            providers[name] = _without_past(account_reading(prov), now, "the cache")
    return Readings(_gate_flags(providers, now, cfg))


class Readings(dict):
    """A usage read this module made, and beside it `harnesses`: why each harness cannot run.

    An attribute and not a key, so the providers stay exactly the providers for everything
    that compares, stores or prints them.  `collect` leaves it empty; a pick's `readiness`
    fills it, and `asked_at` with when it began asking.
    """
    harnesses = {}
    asked_at = 0.0


def readiness(cfg, providers):
    """`providers`, with the harness of every model the config offers asked if it can run now.

    Asked on every pick and never kept with the meters: a login comes and goes between two
    probes, the credential a turn uses is not always the one the usage call used, one
    provider's models can sit on more than one harness, and a provider the snapshot does not
    carry yet is still one a pick can reach.  Only a read this module made is asked about: a
    stand-in for the usage layer was made by nothing on this machine, and is taken as it stands.
    """
    if not isinstance(providers, Readings):
        return providers
    read = Readings(providers)
    read.harnesses, read.asked_at = {}, time.time()
    for name in config.offered(cfg):
        entry = cfg["models"][name]
        if _asked(cfg, entry) not in read.harnesses:
            read.harnesses[_asked(cfg, entry)] = harness_unready(
                entry["harness"], accounts=config.accounts(cfg, entry["provider"]) or (None,),
                provider=entry["provider"])
    return read


def _asked(cfg, entry):
    """Where `readiness` keeps a model's answer: by its harness, and by its provider too where
    the answer can differ by provider -- it lists accounts, or the harness runs several
    providers' models (OpenCode): those logins are its own, and another's say nothing of it."""
    if (config.accounts(cfg, entry["provider"])
            or len(config.harness_providers(cfg, entry["harness"])) > 1):
        return entry["harness"], entry["provider"]
    return entry["harness"]


def harness_unready(harness, accounts=(None,), provider=None):
    """Why this harness cannot run a turn here, or None when nothing says it cannot.

    Not installed is `config.harness_present` saying no: its adapter missing, or its program
    nowhere to be found.  Not logged in is its own `auth` verb saying no for every one of
    `accounts`, the usual login for None: a turn runs on any of them.  `provider` is the
    provider those logins are of, every one the config runs on that harness for None
    (worker.auth_ok).  No answer withholds nothing.
    """
    if not config.harness_present(harness):
        return f"{harness} is not installed"
    if all(worker.auth_ok(harness, account=account, provider=provider)[0] is False
           for account in accounts):
        return f"{harness} is not logged in"
    return None


def uses_resets(cfg, provider):
    """Whether a model of this provider's is on, so a usage-limit reset has something to refill."""
    return any(entry.get("provider") == provider for entry in config.model_entries(cfg).values())


def replenish(cfg, provider, account=None, kind=None):
    """Spend one usage-limit reset on this provider -- or that account of it -- of `kind` where
    its reading names kinds (`reset_kinds`), and read its meters back.

    The owner's act, by hand, and only theirs: nothing in ak calls it by itself.
    A worker or a seat refused for quota waits for its window or moves to another account,
    exactly as when no reset is held.  The meters are read first, at most once in the harness's
    cadence like any read, and the count that read brought back is the one spent from.  The
    adapter says `reset` only for a credit that really went, and says it even when the re-read
    afterwards fails.  A provider whose models were all removed spends nothing: a cached
    reading still names its harness, but no worker is left to use a credit.  `account` is the
    one whose week goes back to 0%; for none it is the one a turn runs on next.

    Returns (was a credit really spent, the resets left in hand).
    """
    cfg = _on_disk(cfg)
    now = time.time()
    prov = _without_past(_probe_gently(cfg, provider, account), now, "the adapter")
    if account is not None:
        prov = {**prov, "account": account}
    available = _number(prov.get("resets"))
    if not uses_resets(cfg, provider):
        return False, available or 0.0
    harness = prov.get("harness")
    if not harness_plugin(harness).usage["reset"] or not available or available <= 0:
        return False, available or 0.0
    result = _adapter_json(harness, "reset", 60, prov.get("account"),
                           words=[kind] if kind else []) or {}
    if result.get("code") != "reset":
        return False, available
    spent_at = time.time()
    # The reading in hand is of the window the credit just replaced, so it goes, as a rolled
    # window does (`_reread`), and a mark it carried may go (`_lifts`).  What replaced
    # it is what the spend itself read back: `reset` asks the meters once the credit has gone,
    # so that is a fresh reading and no second request, and what a refused probe wrote down
    # about the old one (`_kept`) goes with it.  That is every meter where it answers `meters`,
    # as a probe reads them -- a reset of one model's own cap moves the week too -- and
    # otherwise the week alone; without either the meters wait for the next probe.  No probe
    # follows the spend here: one refused would put back the reading the credit replaced.
    # Where the provider lists accounts the credit went to one of them, the one a turn runs on
    # next whose reading the provider's own fields are (`_gate_flags`), and that account's
    # record is the one refilled.  The meters it answers are a probe's reading, kept as one
    # (`_keep`) as given, at the spend: the next probe may be a quarter of an hour off, and what
    # the login used until then would be in no fit.  The week alone names no meter: the cache's,
    # and `_keep` keeps no reading for the spend -- that reset-time sample is not kept in
    # history, and the owner, 21 Nov 2026, left that so.
    account = prov.get("account")
    back, _ = _reported(result.get("meters"), now)
    back = _keep(provider, account, back, spent_at, "probe", prov)
    weekly, used, until = _weekly(prov), result.get("weekly_used"), result.get("resets_at")
    if not back and weekly and _number(used) is not None and _number(until) is not None:
        back = [_normalized({**weekly, "used": used, "resets_at": until}, now)]
    kept = {key: value for key, value in prov.items()
            if key not in ("accounts", "account", "resets", "reset_kinds", "resets_stale_since")
            and (not back or key not in ("fetched_at", "measured_at", "probed_meters",
                                         "probe_error", "probe_failed_at", "stale_since"))}
    fresh = _without_past({**kept, "meters": back}, now, "the adapter")
    # The resets left are the ones the spend came back with, by kind where it names them, and
    # where it names none the kind spent holds one less.
    left = _number(result.get("available"))
    left = max(0.0, available - 1 if left is None else left)
    kinds = result.get("reset_kinds")
    if not isinstance(kinds, list):
        kinds = [{**held, "left": held["left"] - 1} if held["kind"] == kind else held
                 for held in prov.get("reset_kinds") or []]
    fresh.update(_reset_counts(left, kinds))
    fresh["notes"] = [*(prov.get("notes") or []), f"usage-limit reset applied ({left:.0f} left)"]
    # A kind that is the scope of a cap in this reading (`Fable`) refilled that cap alone; any
    # other refilled the login.  Writing this record lifts each mark made before the credit
    # went of what it refilled (`_lifts`), one a worker made while this read was under way
    # included.
    names = [m["name"] for m in prov.get("meters") or []
             if kind and m.get("scope") == kind and isinstance(m.get("name"), str)]
    if names:
        fresh[SCOPED] = {**_record(fresh.get(SCOPED)),
                         kind: {"spent_at": spent_at, "names": names}}
    else:
        fresh["reset_spent_at"] = spent_at
    fresh = _patch(provider, fresh, account, keep_balance=True)
    if account is not None:
        fresh = {**fresh, "accounts": {**_record(prov.get("accounts")), account: fresh},
                 "account": account}
    return True, _number(fresh.get("resets")) or 0.0


def _next_window(prov, now):
    """The soonest of this provider's windows still to roll over, or None when none does.

    Every window it reports, the 5h session one included: the session meter is a gate in its
    own right, so a provider refusing with a spent session and a half-empty week has capacity
    again in minutes, not at the end of the week.  Taking the soonest of them can let a
    provider back before it really has anything -- it is then refused once more and parked
    again -- and that is the side to be wrong on: withholding a subscription that has
    something left is the more expensive mistake.
    """
    ends = [_number(m.get("resets_at")) for m in prov.get("meters") or []]
    return min([end for end in ends if end is not None and end > now], default=None)


def _scoped_meters(meters, words):
    """The meters of `meters` whose scope `words` names as `<scope> limit` (ignoring case),
    where `words` names exactly one such scope; empty otherwise.  A shorter scope inside a
    longer scope's match (`Fable` inside `Team Fable limit`) is that longer mention, not a
    second one."""
    if not isinstance(words, str) or not words:
        return []
    scopes = {scope for meter in meters
              if (scope := _text(meter.get("scope"))) and scope.strip()}
    hits = []
    for scope in scopes:
        name = r"\s+".join(map(re.escape, scope.split()))
        for match in re.finditer(rf"(?<![\w-]){name}\s+limit(?!\w)", words, re.IGNORECASE):
            hits.append((match.start(), match.end(), scope))
    matched = {scope for start, end, scope in hits
               if not any(other_start <= start and end <= other_end
                          and (other_start, other_end) != (start, end)
                          for other_start, other_end, _ in hits)}
    if len(matched) != 1:
        return []
    scope = next(iter(matched))
    return [meter for meter in meters if meter.get("scope") == scope]


def _dated_reset(meters, words, now):
    """The latest future `resets_at` among `meters` whose value, rounded to the nearest minute
    and read in the zone `words` names, falls on that yearless reset's month, day, hour and
    minute; None when `words` names none, the host cannot read that zone, or no meter matches."""
    named = turns.dated_reset(words)
    if named is None:
        return None
    target, tz = named[:4], named[4]
    matched = []
    for meter in meters:
        end = _number(meter.get("resets_at"))
        if end is None or end <= now:
            continue
        try:
            # A reading on 10 Dec 2026 held a Fable week resetting at 11:59:59 UTC beside a
            # shared week resetting at 12:00:00, so match to the nearest minute while keeping
            # the meter's own epoch as the deadline.
            at = datetime.fromtimestamp(round(end / 60) * 60, tz)
        except (OverflowError, OSError, ValueError):
            continue
        if (at.month, at.day, at.hour, at.minute) == target:
            matched.append(end)
    return max(matched, default=None)


def _refusal_mark(cfg, provider, prov, until, model, words, now):
    """The refusal mark `mark_exhausted` books on reading `prov` for a failed turn of `model`."""
    # A subscription that ended or is unpaid runs no model, and what it had left is gone until a
    # reading says otherwise.  The owner, 14 Dec 2026: "it is still showing as that it has some
    # usage left, even though it doesn't".
    ended = any(says(words or "", word) for word in UNPAID)
    if ended:
        prov, model = {**prov, "meters": []}, None
    meters = [meter for meter in prov.get("meters") or []
              if isinstance(meter, dict) and isinstance(meter.get("name"), str)]
    said = _number(until) is not None and until > now
    if not said:
        matched = _dated_reset(meters, words, now)
        if matched is not None:
            until, said = matched, True
        else:
            until = _next_window(prov, now) or now + DRY_FOR
    scoped = _scoped_meters(meters, words)
    gating = (scoped if scoped
              else _gating_meters(cfg, model, {provider: {"meters": meters}})[0] if model
              else meters)
    ends, levels, shown = {}, {}, []
    for meter in meters:
        used = _number(meter.get("used"))
        if used is not None:
            levels[meter["name"]] = used
        end = _number(meter.get("resets_at"))
        if end is not None:
            ends[meter["name"]] = end
            # the refusal shows on a meter spent as it came, of several the last to reset,
            # and never on a session -- or a window that does not say it is none -- when the
            # refusal outlasts one
            if meter in gating and (used or 0) >= 100 and not (
                    _number(meter.get("window_secs")) in (SESSION_SECS, None)
                    and until - now > SESSION_SECS):
                shown.append((end, meter["name"], meter))
    if not said and not shown:
        until = min(until, now + DRY_FOR)
    _, name, showed = max(shown, key=lambda each: each[:2], default=(0, None, None))
    if showed:
        # where caps of two scopes share its name, its own: the one `_fresh_window` reads there
        levels[name], ends[name] = _number(showed["used"]), _number(showed["resets_at"])
    by = _identity(showed) if showed else None
    named = [by] if by else [_identity(meter) for meter in gating]
    return {"exhausted_until": float(until),
            "exhausted_at": float(now), "exhausted_ends": ends,
            "exhausted_used": levels, "exhausted_by": by,
            **({"meters": [], "credits": None, "probed_credits": None} if ended else {}),
            "exhausted_meters": named if (scoped or model) else None,
            **({"exhausted_model": model} if model and not named else {})}


def with_refusal(cfg, provider, reading, until=None, model=None, words=None, now=None):
    """`reading` as `mark_exhausted` would leave it once this refusal is booked, without writing
    the cache."""
    now = time.time() if now is None else now
    base = _record(reading)
    mark = _refusal_mark(cfg, provider, base, until, model, words, now)
    if _lifts(base, mark):
        return base
    return _with(base, [mark, *_in_force(base, _marks(base), now)])


def mark_exhausted(cfg, provider, until=None, account=None, model=None, words=None):
    """Park a provider -- or that account of it -- that has just refused a turn of `model`,
    until it says it has capacity again.

    `until` is the harness's own "try again at", when its refusal named one; failing a future
    `until`, a yearless `resets <month> <day>, <hour>[:<minute>]am|pm (<zone>)` in `words`
    (`turns.dated_reset`) is matched to the latest future meter whose `resets_at`, rounded to
    the nearest minute in that zone, falls on that moment, and booked as a time the refusal
    said; otherwise the soonest of the provider's own windows still to roll over, which is its
    other way of saying the same thing -- but `DRY_FOR` at most where no meter shows the
    refusal: a window with
    room did not refuse, so its reset is no deadline, and a week's there withheld a
    subscription with room for days.  A refusal beside meters that name no time at all is
    still a refusal, so it parks the provider for `DRY_FOR` rather than for nothing: a
    provider left eligible after refusing is handed the same work again, and again.

    The mark lives in the usage cache beside the meters, so `pick_order` excludes this
    provider for every later pick in every run, and it is dropped the moment the deadline has
    passed, or the meter that showed the refusal reports a later reset or an asked fall with
    room; a refusal no meter showed waits for its deadline.  An account's mark
    is its own: the provider stays eligible on its other accounts.  Returns the deadline
    recorded.

    The refusal shows on a meter gating `model`, and the mark records the meters it can have
    come from (`exhausted_meters`): that one, or with none showing it, every meter gating
    `model`.  It parks only the models those all gate (`_parks`), so a refusal of Fable's own
    cap leaves Opus to its meters.  Where `words` names exactly one scope carried by meters of
    this reading (`<scope> limit`, ignoring case), those meters stand in place of `model`'s
    gates: a seat whose record moved on from Fable before its harness did still books Fable's
    refusal on Fable's cap rather than on Opus's shared week.  A mark made without a model --
    and with no such scope named -- records None, and parks every model.  Where the reading
    holds no meter gating `model` -- as on a meterless provider -- the list is empty, parking
    every model as well, and the mark records `model` itself (`exhausted_model`) so a turn of
    that model answered since can end it (`answered`).  The owner, 26 Nov 2026, of unparking:
    "I want you to also apply to every other harness. All should work the same way with ak."
    """
    now = time.time()
    try:
        prov = collect(cfg).get(provider) or {}
    except config.Error:
        prov = {}
    if account is not None:
        prov = (prov.get("accounts") or {}).get(account) or {}
    mark = _refusal_mark(cfg, provider, prov, until, model, words, now)
    _patch(provider, prov, account, mark=mark)
    return mark["exhausted_until"]


def answered(cfg, provider, account, model, at):
    """A turn of `model`, begun at `at`, was answered on `account`, that login of `provider`:
    each refusal parked there that no meter showed, made before `at`, whose every meter it can
    have come from (`exhausted_meters`) gates `model` in that login's reading, was wrong, and
    goes; one made without a model (None there) goes as one naming this model's meters does,
    and one whose list is empty goes where its `exhausted_model` is `model`.  Returns whether
    one went.

    Nothing else ends such a mark before its time, right or wrong.  On 19 Nov 2026 a login 25%
    used was parked for another login's refusal, and through that hour twenty seats waited for
    usage, one of them answering the owner on that very login: "even this session says out of
    usage".  Asked on 20 Nov whether ak should unpark an account as soon as a session finishes
    a turn on it, the owner said "Yes, build it"; on 21 Nov, "Keep trying".

    One change under `_write`, as `mark_exhausted`'s is: config.toml is read there, and a
    refusal written meanwhile is seen.  A mark made without a model is of no model in
    particular: it says the login refuses whatever is asked of it, so the answer shows it as
    wrong as one naming this model's meters: asked on 26 Nov 2026 whether to leave such a mark
    alone, as no caller makes one today, the owner said "Build it".  A mark whose list is empty
    because the reading held no meter gating its model -- as on a meterless provider -- carries
    that model's name (`exhausted_model`) and goes when that model answers, a name of another
    type than a string read as none; the owner, 26 Nov 2026, of unparking: "I want you to also
    apply to every other harness. All should work the same way with ak."  One with an empty list
    and no name or another model's name, one without
    `exhausted_meters` (made before marks named any), or one naming a meter the reading no
    longer holds can be another model's refusal, of which this answer says nothing, so it
    stays; a list naming meters is judged by its meters alone, and one a meter showed stays
    (`_fresh_window` ends it).  What the change raises -- a model config.toml no longer has, a
    config.toml that cannot be read, a reading of another shape -- is the caller's, and the
    file is then as it was: the caller's copy of the config standing in (`_on_disk`), or a
    reading of another shape read as an empty one, would unpark on what nobody can say gates
    `model`.  So the reading is read as stored, absent the only empty one.
    """
    def change(providers, _):
        here = _config_now(cfg)
        login = _placed(here, provider, account)
        prov = providers.get(provider, {})
        record = prov if login is None else prov.get("accounts", {}).get(login, {})
        reading = {provider: {"meters": record.get("meters", [])}}
        gating = [_identity(m) for m in _gating_meters(here, model, reading)[0]]

        def wrong(mark):
            made = _number(mark.get("exhausted_at"))
            if (mark.get("exhausted_by") is not None or made is None or not made < at
                    or "exhausted_meters" not in mark):
                return False
            named = mark["exhausted_meters"]
            if named is None:
                return True
            if not isinstance(named, list):
                return False
            if named:
                return all(r in gating for r in named)
            who = mark.get("exhausted_model")
            return isinstance(who, str) and who == model

        marks = _marks(record)
        kept = [mark for mark in marks if not wrong(mark)]
        if len(kept) == len(marks):
            return False
        record = _with(record, kept)
        providers[provider] = (record if login is None
                               else {**prov, "accounts": {**prov["accounts"], login: record}})
        return True
    return _write(change)


def _placed(cfg, provider, account):
    """Where the snapshot keeps `account`, a login of `provider`, as `cfg` lists its accounts:
    the usual login goes by two names, None and `default`, and is kept under `default` where
    the provider lists it, else as the provider's own record (None)."""
    if account not in (None, config.DEFAULT_ACCOUNT):
        return account
    listed = config.accounts(cfg, provider)
    return config.DEFAULT_ACCOUNT if config.DEFAULT_ACCOUNT in listed else None


def record_turn_meters(cfg, provider, meters, account=None, now=None, asked=False):
    """The meters a worker turn, or a seat's status render (`watch.hook_meters`), reported about
    the account it ran on become that reading.

    A file and no request, so neither the snapshot's five minutes nor any probe stands
    between it and the menu, `ak usage` and the next pick. The endpoint's own cadence
    is untouched -- no ask went out, so none is written down, and a meter the turn
    does not carry keeps refreshing on it. Only the caps the turn carries (`_key`) are
    replaced, and only on that account: a turn never moves another login's meters. A
    turn that said nothing changes nothing, and an older reading never replaces a
    newer one: the write shares the probe's own lock, so a probe in flight cannot
    write back the reading from before the turn. Returns whether anything was written.
    `asked`: ak ran the turn to read them (`_read_by_turn`), so they were asked for as it
    began, as a probe's are, and a fall they show ends a refusal's mark (`_fresh_window`).

    The reading is kept where config.toml now says (`_on_disk`, `_placed`): a turn begun
    before accounts were added still reports about the login it ran on.
    """
    cfg = _on_disk(cfg)
    account = _placed(cfg, provider, account)
    if not isinstance(meters, list) or not meters:
        return False
    fresh = [m for m in meters if isinstance(m, dict) and isinstance(m.get("name"), str)
             and _number(m.get("used")) is not None]
    if not fresh:
        return False
    measured = _number(now) if now is not None else time.time()
    if measured is None:
        measured = time.time()
    # `_probe_gently` reads its `cached` under this same lock, so sharing it puts the
    # two writes in one order: its refusal can only keep a reading this turn wrote,
    # never write back the one from before it. Nothing is written to the lock file
    # itself: no ask went out, so the endpoint's own cadence must not move.
    try:
        config.ensure_dirs()
        handle = _lock(provider, account).open("a")
    except OSError:
        handle = None
    if handle is None:
        return _record_turn_meters(cfg, provider, fresh, account, measured, asked)
    with handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        return _record_turn_meters(cfg, provider, fresh, account, measured, asked)


def _record_turn_meters(cfg, provider, fresh, account, measured, asked):
    """The read-modify-write itself, with the account's probe lock held."""
    cached = _cached_provider(provider, account)
    cached = cached if isinstance(cached, dict) else {}
    logout_at = _logout_at(cached)
    # A turn measured at or before a confirmed logout cannot reopen or update windows.
    if logout_at is not None and measured <= logout_at:
        return False
    # The measurement, not the ask: a refused probe's `probed_at` is fresh and its
    # reading is not, so `fetched_at` is the age where there is one; on a `_beside` merge,
    # freshly probed (non-retained) meters carry their own `measured_at` age.
    stood = _number(cached.get("fetched_at"))
    if stood is None:
        stood = _number(cached.get("probed_at"))
    probed_at = _number(cached.get("measured_at"))
    # Each meter is as old as the turn that wrote it, else as the reading, and one it lacks has
    # none: a turn newer on one window leaves another open to an older turn's reading of it.
    old = [{**m, "measured_at": _meter_time(m, cached, stood)}
           for m in (cached.get("meters") if isinstance(cached.get("meters"), list) else [])
           if isinstance(m, dict) and isinstance(m.get("name"), str)]
    held = {_key(m): m["measured_at"] for m in old}
    fresh = [m for m in fresh if (at := held.get(_key(m))) is None or measured > at]
    if not fresh:
        return False
    turned = {_key(m) for m in fresh}
    fresh = _keep(provider, account, fresh, measured, "turn", cached,
                  beside=[m for m in old if _key(m) not in turned])
    # Normalized as a probed meter is, because every reader of the snapshot reads one.  A turn
    # asks of each cap it reads, not of every cap of its name as a probe does (`_meter_asked`),
    # so its ask is that meter's own, and a cap of that name it did not read keeps the probe's.
    new = {_key(m): {**_normalized(m, measured), "measured_at": measured,
                     **({"asked_at": measured} if asked else {})} for m in fresh}
    names = {m["name"] for m in fresh}
    stamps = _meter_asked(cached)
    probed = {name: at for name, at in stamps.items() if name not in names}
    # This turn clears the failed probe below. Only its own meters become current again.
    if _windows_hidden(cached):
        for meter in old:
            meter["retained"] = True
    merged = [new.get(_key(m)) or ({"asked_at": stamps[m["name"]], **m}
                                   if m["name"] in names and m["name"] in stamps else m)
              for m in old]
    merged += [meter for key, meter in new.items() if key not in held]
    prov = dict(cached)
    if logout_at is not None:
        prov["logged_out_at"] = logout_at
    prov.setdefault("provider", provider)
    if "harness" not in prov or "via" not in prov:
        try:
            harness, via = config.provider_harness(cfg, provider)
            prov.setdefault("harness", harness)
            prov.setdefault("via", via)
        except config.Error:
            pass
    prov.update(meters=merged,
                probed_at=max(at for at in (measured, stood, probed_at) if at is not None),
                probed_meters=probed, error=None,
                pace=max((m["pace"] for m in merged if m.get("pace") is not None), default=None))
    for key in ("fetched_at", "measured_at", "probe_error", "probe_failed_at", "stale_since",
                "logged_in"):
        prov.pop(key, None)
    _patch(provider, prov, account, keep_balance=True)
    return True


def _worker_rank(account, reading, cfg=None, model=None):
    """Where an account stands for a worker turn, lowest first: one on credits after every one
    with a window left, the usual login too, and one whose budget is unknown with the usual
    login and after it.

    For a `model`, on what that model reads there alone, so another model's spent cap leaves the
    login room, and one running low on it after every one that is not.  Unknown is then only a
    reading ak cannot read, which may be logged out and is no safer than one running low; one
    giving the model no budget still says what its 5h window has left.  Among logins alike in
    that, one where a meter not gating the model is spent goes first: its week is left to this
    model alone, while a login whose cap has room keeps its week for the model that cap gates.
    """
    if model is None:
        spent, credits, low, kept = reading["exhausted"], reading["on_credits"], False, True
        unknown, budget = reading["budget_reason"] is not None, reading["budget"]
    else:
        read = {config.model(cfg, model)["provider"]: reading}
        spent, credits = model_exhausted(cfg, model, read)[0], on_credits(cfg, model, read)
        unknown = bool(reading.get("error")) or _stale(reading, time.time())
        low, budget = unknown or bool(model_low(cfg, model, read)), model_budget(cfg, model, read)[0]
        # The meters themselves, not their names: two caps of different scopes may share one.
        gating = _gating_meters(cfg, model, read)[0]
        kept = not any(m not in gating and m.get("used", 0) >= 100
                       for m in reading.get("meters") or [])
    usual = account == config.DEFAULT_ACCOUNT or (unknown and not spent)
    group = 1 if usual else (0 if not spent else 2)
    return (spent, credits, low, group, kept, unknown, -budget)


def account(cfg, provider, model=None):
    """(the account a worker turn on this provider runs on, whether it has room left).

    The one `_gate_flags` put first: another account with room before the usual login,
    the usual one only when none of them has any, then the most budget, then the order
    the config lists them in; for a `model`, the one `_login` chooses for it.  (None, None)
    for a provider that lists no accounts, which is asked nothing: it is one login, exactly
    as it always was.
    """
    names = config.accounts(_on_disk(cfg), provider)
    if not names:
        return None, None
    prov = collect(cfg).get(provider) or {}
    if prov.get("account") in names:
        if model is None:
            return prov["account"], not prov.get("exhausted")
        best, reading = _login(cfg, provider, model, prov)
        return best, not model_exhausted(cfg, model, {provider: reading})[0]
    spare = next((a for a in names if a != config.DEFAULT_ACCOUNT), names[0])
    return spare, not prov.get("exhausted")


def _logins(cfg, provider, prov):
    """{account: its reading} for each login of `provider` that `cfg` lists and `prov`, the
    provider's reading, holds, in the order listed: {} for a provider listing none, which is
    one login read off its own reading."""
    held = _record(prov.get("accounts"))
    return {account: {k: v for k, v in held[account].items() if k != "accounts"}
            for account in config.accounts(cfg, provider)
            if isinstance(held.get(account), dict)}


def _login(cfg, provider, model, prov):
    """(the login a worker turn of `model` runs on, its reading), among the logins config.toml
    lists now that `prov`, its provider's reading, holds; (None, None) for none.

    The first on what that model reads there (`_worker_rank`).  For a turn launched from a
    seat on this provider, the seat's own login only once the others are spent or cannot
    authenticate.  The logins are config.toml's and not `cfg`'s, a copy its caller can hold
    for hours, and those the reading holds: a snapshot or a raw cache can still carry a login
    removed since, and none of a login added since.
    """
    readings = _logins(_on_disk(cfg), provider, prov)
    if not readings:
        return None, None

    def spent(account):
        return model_exhausted(cfg, model, {provider: readings[account]})[0]

    order = sorted(readings, key=lambda a: _worker_rank(a, readings[a], cfg, model))
    best = order[0]
    state = getattr(gitcall._RUN_CONTEXT, "state", {})
    try:
        if "launched_session" in state or "session" in state:
            # An explicit no-seat launch survives a resume inside another seat; read only the
            # raw record so a post-launch edit to unrelated seat fields never aborts the run.
            name = state.get("launched_session", state.get("session"))
            seat = config.resolved_record(name) if name else None
        else:
            seat = config.active_session(cfg)
    except config.Error:
        seat = None
    orch = seat.get("orchestrator") if isinstance(seat, dict) else None
    if isinstance(orch, str) and config.model_entries(cfg).get(orch, {}).get("provider") == provider:
        own = seat.get("account") or config.DEFAULT_ACCOUNT
        if isinstance(own, str) and own in readings:
            harness = config.model(cfg, model)["harness"]
            best = next((a for a in order if a != own and not spent(a)
                         and worker.auth_ok(harness, account=a, provider=provider)[0]
                         is not False), own)
    return best, readings[best]


def _worker_reading(cfg, name, providers):
    """`providers` with `name`'s provider read off the login a worker turn of `name` runs on
    (`_login`), where config.toml lists one that `prov` holds; the provider's own reading
    otherwise, its `accounts` left out."""
    provider = config.model(cfg, name)["provider"]
    prov = providers.get(provider)
    if not isinstance(prov, dict) or "accounts" not in prov:
        return providers
    reading = _login(cfg, provider, name, prov)[1]
    if reading is None:
        reading = {key: value for key, value in prov.items() if key != "accounts"}
    return {**providers, provider: reading}


def _read(cfg, name, providers):
    """`providers` as this model is read off them, its provider's `accounts` left out: what
    every reader of the model's meters, and of the mark and credits beside them, reads.

    A provider listing several logins is read off the one `_gate_flags` put first on every
    model's meters, where a login whose week is spent ranks with one where only another
    model's cap is: this model was called spent there though a turn of it runs, with room,
    on another (`_login`).  So where it is spent on its provider's reading and not on that
    login, that login is read; anywhere else the provider's reading stands, and a reading
    of one login, which holds no `accounts`, asks config.toml nothing.
    """
    provider = config.model(cfg, name)["provider"]
    prov = providers.get(provider)
    if not isinstance(prov, dict) or "accounts" not in prov:
        return providers
    here = {**providers, provider: {key: value for key, value in prov.items()
                                    if key != "accounts"}}
    if not model_exhausted(cfg, name, here)[0]:
        return here
    reading = _login(cfg, provider, name, prov)[1]
    if reading is None or model_exhausted(cfg, name, {provider: reading})[0]:
        return here
    return {**providers, provider: reading}


def _split_week(cfg, provider, prov):
    """The shared/scoped gap, only when config and both real meters describe a split."""
    entries = [e for e in config.model_entries(cfg).values() if e.get("provider") == provider]
    claimed = {e["meter"] for e in entries if e.get("meter")}
    if len(claimed) != 1 or not any(not e.get("meter") for e in entries):
        return None
    scoped_name = next(iter(claimed))
    meters = {m["name"]: m for m in prov.get("meters") or []
              if m.get("window_secs") != SESSION_SECS}
    week, scoped = meters.get("weekly_all"), meters.get(scoped_name)
    if week is None or scoped is None or scoped_name == "weekly_all":
        return None
    gap = week["used"] - scoped["used"]
    return {"all_used": week["used"], "gap": gap, "scoped": scoped, "week": week}


def caps(cfg, name, meter):
    """Whether `meter`'s `scope` names that model: each word of it is a word of the model's id or
    of the name every screen shows it by (`Fable` names `acme-fable-5-2`)."""
    own = f"{cfg['models'][name].get('model') or ''} {config.model_name(cfg, name)}"
    own, scope = (set(re.findall(r"[^\W_]+", str(text).lower())) for text in (own, meter["scope"]))
    return bool(scope) and scope <= own


def _gating_meters(cfg, name, providers, now=None):
    """The meters that actually constrain this model.

    Never a cap that is another model's: `weekly_scoped` is Fable's, so it must not gate Opus
    -- otherwise the orchestrator fallback from Fable to Opus could never fire.  A cap is the
    model's its provider names in its `scope` (`caps`); without a
    `scope`, the model's whose `meter` claims it.  Of the rest, a model naming a `meter` is
    gated by that one, the shared weekly_all and the 5h session window, which every model of
    the subscription runs inside; any other model by all of them.  Read where `_read` reads it.

    The shared week a cap's hold is in points of (`_holding_week`) reads as used by the part of
    it held for each cap of another model (`_leaving`): Opus turns had taken the part of the
    week Fable's cap needed, and on seven of eleven weeks to 26 Nov 2026 a login's week ended
    at 0% left with 33% to 95% of Fable's cap unspent.
    """
    providers = _read(cfg, name, providers)
    entry = config.model(cfg, name)
    every = providers.get(entry["provider"], {}).get("meters", [])
    meters = [m for m in every if not m.get("scope") or caps(cfg, name, m)]
    week = _holding_week(meters, now)
    meters = [_leaving(m, [cap for cap in every if cap not in meters], now) if m is week else m
              for m in meters]
    want = entry.get("meter")
    if want:
        return [m for m in meters if m["name"] in (want, "weekly_all")
                or m.get("window_secs") == SESSION_SECS], want
    claimed = {e["meter"] for n, e in config.model_entries(cfg).items()
               if n != name and e.get("meter") and e.get("provider") == entry["provider"]}
    return [m for m in meters if m.get("scope") or m["name"] not in claimed], PROVIDER_METERS


def _leaving(week, caps, now=None):
    """`week`, a login's shared week, as a model none of `caps` gates reads it: used as well by
    the points of it each holds for its own model (`held`), at most 100, with `read`, what it
    read, and `held_for`, whose that part is; as read where they hold none.  A copy, so no
    reading changes: the held part decides what a model may spend, never what a meter says."""
    now = time.time() if now is None else now   # a cap whose window has rolled over holds nothing
    used = _number(week.get("used")) if isinstance(week, dict) else None
    holding = [cap for cap in (caps if isinstance(caps, list) else ())
               if isinstance(cap, dict) and _text(cap.get("scope"))
               and (_number(cap.get("held")) or 0) > 0 and not _past(cap, now)]
    if not holding or used is None or used >= 100:
        return week
    total = used + sum(cap["held"] for cap in holding)
    until = {}
    if total >= 100:
        ends = sorted({e for cap in holding if (e := _clock_time(cap.get("resets_at"))) is not None and e > now})
        first = next((end for end in ends
                      if used + sum(cap["held"] for cap in holding if not _past(cap, end)) < 100), None)
        until = {"held_until": min((t for t in (first, _clock_time(week.get("resets_at")))
                                    if t is not None and t > now), default=None)}
    return {**week, "used": min(100, total), "read": week["used"], **until,
            "held_for": " and ".join(dict.fromkeys(str(cap["scope"]) for cap in holding))}


def unheld(providers):
    """`providers` as they are read, each login's too: no cap holding a part of its week
    (`held`).  How a seat reads them spent, which the held part neither refuses nor parks -- the
    owner, 12 Nov 2026: "Regardless of remaining usage I want to be able to switch model and
    effort of any role" -- and wherever the provider alone decides: its credits, its refusal."""
    def bare(reading):     # a provider, a login or a meter; whatever else, a bad reading as it is
        if not isinstance(reading, dict):
            return reading
        meters, logins = reading.get("meters"), reading.get("accounts")
        return {**{k: v for k, v in reading.items() if k != "held"},
                **({"meters": [bare(m) for m in meters]} if isinstance(meters, list) else {}),
                **({"accounts": {account: bare(login) for account, login in logins.items()}}
                   if isinstance(logins, dict) else {})}
    return {name: bare(prov) for name, prov in providers.items()}


def _seen(meter):
    """What `meter` read: the week as read where a model reads it with a part held (`_leaving`)."""
    return meter.get("read", meter.get("used", 0))


def _identity(meter):
    """Which cap a meter is: its name and whose it is, for two caps of different scopes may
    share a name."""
    return [meter.get("name"), meter.get("scope")]


def _key(meter):
    """`_identity` as a dict's key: two caps sharing a name are two keys."""
    return tuple(_identity(meter))


def _names(recorded, meter):
    """Whether `recorded`, a meter a mark names, is `meter`: its `_identity`, or its name alone
    in a mark made before marks named scopes."""
    return recorded in (meter.get("name"), _identity(meter))


def _parks(cfg, name, prov, mark):
    """Whether the refusal `mark` on `prov`, a reading of this model's provider, can have been
    meant for this model: each meter it can have come from (`mark_exhausted`) can be one gating it.

    The mark names meters (`_names`), not the model refused, so it reads whatever config.toml
    says whose each meter is by now.  One naming none -- made without a model, or before marks
    named any -- or a meter this reading no longer holds parks every model: whose it was, nobody
    knows.
    """
    recorded = mark.get("exhausted_meters")
    meters = [m for m in prov.get("meters") or [] if isinstance(m, dict)]

    def named(among):
        return all(any(_names(r, m) for m in among) for r in recorded)

    if not isinstance(recorded, list) or not named(meters):
        return True
    provider = config.model(cfg, name)["provider"]
    return named(_gating_meters(cfg, name, {provider: {"meters": meters}})[0])


def model_pace(cfg, name, providers):
    """(pace, label) for the payg rule (`pick_order`); pace None when nothing is reported."""
    meters, label = _gating_meters(cfg, name, providers)
    paces = [m["pace"] for m in meters if m.get("pace") is not None]
    if not meters and label != PROVIDER_METERS:
        return None, f"{label} (not reported)"
    if not paces:
        return None, label
    worst = max(meters, key=lambda m: (m.get("pace") is not None, m.get("pace") or 0.0))
    detail = label if label == PROVIDER_METERS else f"{label} {_seen(worst)}%"
    return max(paces), detail


def _headroom(weekly):
    """Meters left: what is unspent of this week.  A reset in hand adds nothing: one nobody
    spends is not usage ak can run on.  None means nothing is reported, which is never the
    same as nothing being left.
    """
    if weekly is None or _number(weekly.get("used")) is None:
        return None
    return round(max(0.0, (100.0 - weekly["used"]) / 100.0), 3)


def _weekly(prov):
    """This provider's tightest weekly meter: the one furthest along, the 5h window aside.

    The session meter refills four or five times a day, so it says nothing about the week and
    is not what a week's capacity is counted from; it still gates on its own, at 100% used.
    """
    return _worst([m for m in prov.get("meters") or [] if m.get("window_secs") != SESSION_SECS])


def legible(prov, now):
    """This provider's meters a number can actually be read from: a numeric used% in a window
    that has not rolled over.  A cache holds whatever was written to it, so meters that are no
    list of meters give none rather than stop the screen reading them."""
    meters = prov.get("meters") if isinstance(prov, dict) else None
    return [m for m in meters if isinstance(m, dict) and _number(m.get("used")) is not None
            and not _past(m, now)] if isinstance(meters, list) else []


def readable(prov, now):
    """This provider's weekly meters a number can actually be read from (`legible`), the 5h
    session aside: what a bar can be drawn from, and what the shared week is chosen among."""
    return [m for m in legible(prov, now) if m.get("window_secs") != SESSION_SECS]


def _windows_hidden(row):
    return bool(row.get("probe_error") or row.get("probe_failed_at") is not None
                or row.get("logged_in") is False)


def read_since(prov, at):
    """Whether that login's meters read now, or were last read after `at`: a cancelled one keeps
    its last beside the failure to read it (`_kept`)."""
    taken = _taken(prov) if prov.get("probe_error") else None
    return bool(prov.get("meters")) and (taken is None or taken > at)


def _balance_value(value):
    return "unlimited" if value == "unlimited" else _number(value)


def _display_balance(record):
    """The display-established balance of `record`, or None when hidden or absent.

    Returns `{"credits", "at", ...}` (with `"currency"` when set), reusing one rule for
    `display_reading` and meter-only updates carrying the latest disk balance.
    """
    row = _record(record)
    has_probed = "probed_credits" in row
    probed = row.get("probed_credits")
    if (row.get("logged_in") is False or (has_probed and not isinstance(probed, dict))
            or (not has_probed and _windows_hidden(row))):
        return None
    source = probed if has_probed else row
    credits = _balance_value(source.get("credits"))
    if credits is None:
        return None
    currency = _text(source.get("currency"))
    if has_probed:
        at = _number(source.get("at"))
    elif "credits_at" in row:
        at = _number(row.get("credits_at"))
    elif "measured_at" in row:
        at = _number(row.get("measured_at"))
    else:
        at = _taken(row)
    return {"credits": credits, **({"currency": currency} if currency else {}), "at": at}


def _carry_balance(old, new):
    """Carry the latest display-established balance (or its absence) from `old` onto `new`
    for a meter-only update, leaving `new`'s scheduler fields untouched."""
    balance = _display_balance(old)
    out = {k: v for k, v in new.items() if k not in ("probed_credits", "credits_at")}
    if balance is not None:
        out["probed_credits"] = balance
    elif "credits" in out:
        out["probed_credits"] = None
    return out


def display_reading(record, now=None):
    """The human view of one account's reading at `now`, without mutating `record`.

    Only windows and balances this probe actually established are shown: a failed probe or
    confirmed logout hides old windows and balances, a window `_beside` kept for scheduling
    (`retained`) stays hidden even after the measured window beside it rolls over, and a
    genuine balance from a probe with no usable meters stays valid at its own measurement time
    across later session-only turns, rollovers and resets.  Where `_beside` merged a spent
    reading with retained windows, `fetched_at` is restored to the fresh probe's own
    `measured_at` so `as_of` reports its age rather than the retained window's.
    """
    now = time.time() if now is None else now
    out = dict(_record(record))
    hidden = _windows_hidden(out)
    meters = ([] if hidden
              else [dict(m) for m in legible(out, now) if not m.get("retained")])
    out["meters"] = meters
    out["pace"] = max((m["pace"] for m in meters if m.get("pace") is not None), default=None)
    balance = _display_balance(out)
    for key in ("probed_credits", "credits", "currency", "credits_at"):
        out.pop(key, None)
    if balance is not None:
        out["credits"] = balance["credits"]
        if "currency" in balance:
            out["currency"] = balance["currency"]
        out["credits_at"] = balance["at"]
    has_measured = "measured_at" in out
    measured = _number(out.pop("measured_at", None))
    if not meters:
        out["fetched_at"] = balance["at"] if balance is not None else None
    elif has_measured:
        out["fetched_at"] = measured
    return out


def shared_week(cfg, provider, prov, now=None):
    """The weekly meter every model of this provider draws on, or None when none can be read.

    A meter whose provider names its owner (`scope`) or that a `meter` in config.toml claims is
    one model's own cap -- Fable's `weekly_scoped` -- so the week that is neither is the shared
    one, and that is the provider's number.  A scoped meter's percentage is never shown as the
    provider's: a menu reading `Claude 41% left` off Fable's cap while the account page says
    52% is wrong on its face.  So when every week that can be read is somebody's private cap
    there is no shared week at all, and this says None rather than borrowing one of them: a row
    that cannot be drawn is better than a wrong one.
    The picker is unaffected -- it reads each model's own gates (`_gating_meters`).

    The menu's row and the table's row (`rows`) both read this one answer, so the two can never
    disagree about which week they are naming.
    """
    return _worst([m for m in readable(prov, time.time() if now is None else now)
                   if not _own_cap(cfg, provider, m)])


def _own_cap(cfg, provider, meter):
    """Whether this meter of `provider` is one model's own cap: its provider names its owner
    (`scope`), or a `meter` in config.toml claims it."""
    return bool(meter.get("scope")) or any(
        entry.get("provider") == provider and entry.get("meter") == meter.get("name")
        for entry in config.model_entries(cfg).values() if entry.get("meter"))


def _as_shared(cfg, provider, prov, week, evidence=None):
    """This login as its row in `ak usage` reads it: `week`, its shared week, its one weekly
    meter beside its 5h session, or the login as it is where it has none.  It is spent as its
    flags say unless the only meters spent in `evidence` (default `prov`) are models' own caps:
    Opus still runs on a login whose Fable cap is full, even when that cap is hidden from
    display.  Only the row: the pick, `--json` and each model's gate read the flags as they
    are."""
    meters = prov.get("meters") or []
    spent = [m for m in (prov if evidence is None else evidence).get("meters") or []
             if m.get("exhausted")]
    capped = bool(spent) and all(_own_cap(cfg, provider, m) for m in spent)
    if week is None:
        return ({**prov, "exhausted": False, "on_credits": False}
                if capped and not any(m.get("exhausted") for m in meters) else prov)
    return {**prov, "meters": [week, *(m for m in meters if m.get("window_secs") == SESSION_SECS)],
            **({"exhausted": False, "on_credits": False} if capped else {})}


def _row_view(cfg, name, prov, now):
    """(display_reading, shared_week, row_reading, week_meter, session_meter) for one login."""
    view = display_reading(prov, now)
    shared = shared_week(cfg, name, view, now)
    shown = _as_shared(cfg, name, view, shared, prov)
    week = _weekly(shown)
    session = _worst([m for m in shown.get("meters") or []
                      if m.get("window_secs") == SESSION_SECS])
    return view, shared, shown, week, session


def _display_age(view, meters, now):
    """`as_of` for the oldest dated measurement among `meters` in `view`, or ""."""
    times = [at for m in meters
             if (at := _number(m["measured_at"]) if "measured_at" in m else _taken(view))
             is not None]
    return as_of({"fetched_at": min(times)}, now) if times else ""


def provider_headroom(prov, cfg, provider=None):
    """Worker headroom, from the tightest real weekly meter.

    Read from the meters rather than from `prov["headroom"]`, which a cache written by another
    version of agentkit -- or by hand -- is free not to carry.
    """
    return _headroom(_weekly(prov))


def _stale(prov, now):
    """Whether a reading no probe has been able to refresh has stopped answering for anything.

    A refused probe keeps the last reading and it still counts, because a week's meter does not
    move fast and a provider whose meter was rate limited has not stopped holding a
    subscription: calling it unknown is exactly how a rate limit came to push every run onto the
    other providers.  Once the refusals have run on for PROBE_TRUSTED_FOR nobody can say what it
    has left any more, and unknown is then the honest answer rather than the expensive one.
    """
    prov = prov if isinstance(prov, dict) else {}
    since = _number(prov.get("stale_since"))
    return bool(prov.get("probe_error")) and (since is None
                                              or not 0 <= now - since <= PROBE_TRUSTED_FOR)


def resets_held(prov, now):
    """The usage-limit resets `prov`, one login's reading, says it holds, or None where it has no
    count, or one no ask could renew for so long (PROBE_TRUSTED_FOR) that nobody can say."""
    since = _number(prov.get("resets_stale_since"))
    if since is not None and not 0 <= now - since <= PROBE_TRUSTED_FOR:
        return None
    return _number(prov.get("resets"))


def trusted_for(cfg, name, prov, now):
    """Whether `prov`, one login's reading, can be trusted at `now` for what `name` has left: a
    meter of it gating `name` is `legible` and the reading not `_stale`, or it is a meterless
    harness's answer with no failure beside it.  A login never read, a reading of another
    model's cap alone, or of a window rolled over, cannot."""
    if not isinstance(prov, dict):
        return False
    if prov.get("none") and not (prov.get("error") or prov.get("probe_error")):
        return True
    meters = [m for m in legible(prov, now) if isinstance(m.get("name"), str)]
    provider = config.model(cfg, name)["provider"]
    return not _stale(prov, now) and bool(
        _gating_meters(cfg, name, {provider: {"meters": meters}}, now)[0])


def failed_without_window(cfg, name, prov, now):
    """Whether `prov`, one login's reading, records a failed refresh (`error`, `probe_error`)
    and is not `trusted_for` `name` at `now` -- a `none` kept beside the failure included:
    such a reading says nothing of what the login has left.  One that never failed and a
    failure beside a window still trusted -- a 429 on a current week, a warning about
    another cap -- answer False."""
    return (isinstance(prov, dict) and bool(prov.get("error") or prov.get("probe_error"))
            and not trusted_for(cfg, name, prov, now))


def _budget(prov, weekly, now=None):
    """(budget, unknown reason), using current window time rather than cached elapsed%.
    A usage-limit reset in hand adds nothing: ak never spends one by itself."""
    now = time.time() if now is None else now
    if prov.get("error"):
        return 0.0, str(prov["error"])
    if _stale(prov, now):
        return 0.0, str(prov["probe_error"])
    if weekly is None or _number(weekly.get("used")) is None:
        return 0.0, "no weekly meter reported"
    resets_at, window = (_number(weekly.get(k)) for k in ("resets_at", "window_secs"))
    if resets_at is None or window is None or resets_at <= 0 or window <= 0:
        return 0.0, "gate meter has no valid reset time or window length"
    left = max(0.0, min(1.0, (100.0 - weekly["used"]) / 100.0))
    remaining = max(0.0, min(1.0, (resets_at - now) / window))
    if remaining == 0:
        return 0.0, "gate window has reset; awaiting fresh meters"
    return left / remaining, None


def credits_left(prov):
    """The credits this provider -- or account -- still holds, inf for `unlimited`, 0.0 for none
    or none known."""
    if isinstance(prov, dict) and prov.get("credits") == "unlimited":
        return math.inf
    value = _number(prov.get("credits")) if isinstance(prov, dict) else None
    return value if value is not None and value > 0 else 0.0


# the sign of a currency nobody misreads by it, else its ISO code: `CAD 12.40 credits left`
SIGNS = {"USD": "$", "EUR": "€", "GBP": "£"}


def amount(code, value):
    """`$200`, `$19.99`: `value` after the sign of currency `code`, or without UTF-8 after its ISO
    code, `EUR 18`, as the Money page names the currency (menu.money_value); whole where it is
    whole, else to the cent."""
    value = Decimal(str(value))
    digits = f"{value:,.{0 if value == value.to_integral_value() else 2}f}"
    return f"{SIGNS[code]}{digits}" if terminal.utf8() else f"{code} {digits}"


def credits_note(prov):
    """`62,469 credits left`, or `$12.40 credits left` in a `currency`, `unlimited credits`, or
    "" for none."""
    if not credits_left(prov):
        return ""
    if credits_left(prov) == math.inf:
        return "unlimited credits"
    unit = prov.get("currency")
    if unit:
        sign = SIGNS.get(unit, f"{unit} ")
        return f"{sign}{credits_left(prov):,.2f}".removesuffix(".00") + " credits left"
    left = int(credits_left(prov))
    return f"{left:,} credit{'' if left == 1 else 's'} left"


def on_credits(cfg, name, providers):
    """Whether this model runs on its provider's credits: a meter gating it, as read (`unheld`),
    is spent.  The provider spends them only past a full window, never for a part held.

    Credits cost money and the subscription is already paid, so every pick puts such a model
    after every model with a window left; it is spent only once the credits are gone too.
    """
    providers = _read(cfg, name, unheld(providers))
    prov = providers.get(config.model(cfg, name)["provider"])
    return bool(credits_left(prov)) and any(m.get("used", 0) >= 100
                                            for m in _gating_meters(cfg, name, providers)[0])


def provider_budget(prov, now=None):
    """The smallest non-session budget; every gate must support the spending rate."""
    now = time.time() if now is None else now
    if prov.get("none") and not prov.get("error"):
        return 1.0, None   # meterless but answering: neutral, never unknown
    budgets = [_budget(prov, meter, now) for meter in prov.get("meters") or []
               if meter.get("window_secs") != SESSION_SECS]
    return min(budgets, key=lambda value: (value[1] is None, value[0]),
               default=_budget(prov, None, now))


def model_budget(cfg, name, providers, now=None):
    """(budget, unknown reason) from this worker's tightest budget."""
    providers = _worker_reading(cfg, name, providers)
    meters, _ = _gating_meters(cfg, name, providers)
    prov = providers.get(config.model(cfg, name)["provider"], {})
    return provider_budget({**prov, "meters": meters}, now)


def parked_until(cfg, name, prov, now=None):
    """The latest deadline of a refusal in force on `prov`, one login's reading, that parks
    `name`, or None when none does."""
    now = time.time() if now is None else now
    return max((mark["exhausted_until"] for mark in _in_force(prov, _marks(prov), now)
                if _parks(cfg, name, prov, mark)), default=None)


def back_at(cfg, name, prov, now=None):
    """When `prov`, one login's reading, has `name` back: the latest of its spent gating meters'
    resets and of its parking refusals in force, or None where neither names a time ahead."""
    now = time.time() if now is None else now
    provider = config.model(cfg, name)["provider"]
    reading = {k: v for k, v in prov.items() if k != "accounts"} if isinstance(prov, dict) else {}
    spent = [m for m in _gating_meters(cfg, name, {provider: reading}, now=now)[0]
             if (_number(m.get("used")) or 0) >= 100]
    parked = parked_until(cfg, name, reading, now)
    if credits_left(reading):
        full = [m for m in spent if _seen(m) >= 100]
        spent = [] if any(not _past(m, parked or now) for m in full) else [m for m in spent if m not in full]
    ends = [*(m.get("held_until", m.get("resets_at")) for m in spent), parked]
    return max((t for raw in ends if (t := _timestamp(raw)) is not None and t > now), default=None)


def model_exhausted(cfg, name, providers, *, reading=None):
    """(exhausted, why) for the meters gating this model: one of them reads 100% used.

    Or its provider refused a worker outright, which is the same answer from the only party
    that really knows: a meter below 100 is not permission to be refused again.  Where the
    provider's reading holds several logins and the worker's login is parked, the text names
    the soonest of those logins' returns (`back_at`).

    Tier B requires a later probe before spending a full meter again, even without a reset
    timestamp. Tier A retains its existing cached flags in `model_spent`.

    Credits left keep it out of usage only past a meter that read 100% (`on_credits`): one that
    only the part of the week held for another model's cap fills spends that part, credits or not.
    """
    read = _worker_reading(cfg, name, providers) if reading is None else reading
    meters, _ = _gating_meters(cfg, name, read)
    provider = config.model(cfg, name)["provider"]
    prov = read.get(provider, {})
    now = time.time()
    until = parked_until(cfg, name, prov, now)
    if until is not None:
        logins = _logins(_on_disk(cfg), provider, _record(providers.get(provider)))
        if len(logins) > 1:
            until = min((t for login in logins.values() if (t := back_at(cfg, name, login, now)) is not None),
                        default=None)
        when = _format_clock(until)
        return True, f"{provider} ran dry; nothing is picked on it" + (f" until {when}" if when else "")
    spent = [m for m in meters if m["used"] >= 100]
    full = [m for m in spent if _seen(m) >= 100]
    if not spent or full and credits_left(prov):
        return False, None
    if not full:     # the shared week, which only the part held for a cap fills (`_leaving`)
        week = spent[0]
        return True, f"{week['name']} {week['read']}% used, the rest held for {week['held_for']}"
    worst = max(full, key=lambda m: m["used"])
    return True, f"{worst['name']} {worst['used']}% used >= 100"


def running_low(meters, every):
    """How low these meters run: 0 when none runs low, else higher the less the tightest meter
    has left, capped where nothing is left.

    A meter, the 5h session window too, runs low when it has less room than LOW_FLOOR or than
    its own drain so far eats in `every` seconds, until ak reads it again: what one turn will
    spend nobody knows before it ends, and the drain read so far is what there is.  What is
    left is the least whole percent left on any of these meters, 0% at or past 100% used.
    """
    valid = [(m, left) for m in meters if (left := _left(m.get("used"))) is not None]
    if not any(100.0 - m["used"] < max(LOW_FLOOR, (_rate(m) or 0.0) * every / 3600.0)
               for m, _ in valid):
        return 0
    return 101 - round(min(left for _, left in valid))


def model_low(cfg, name, providers):
    """`running_low` for the meters gating this model, at its provider's probe cadence, read off
    the login a worker turn of it runs on (`_worker_reading`) where its provider lists several."""
    providers = _worker_reading(cfg, name, providers)
    meters, _ = _gating_meters(cfg, name, providers)
    return running_low(meters, _probe_every(cfg, config.model(cfg, name)["provider"]))


def spent_meter(cfg, name, providers):
    """The worst meter gating this model that reads 100% used, or None. The models screen
    dims a spent model even when its reset is unknown, leaving its marks alone.
    As `model_spent`, it reads them as read (`unheld`): a part held refuses no seat."""
    providers = _read(cfg, name, unheld(providers))
    if on_credits(cfg, name, providers):
        return None
    spent = [m for m in _gating_meters(cfg, name, providers)[0] if m.get("used", 0) >= 100]
    return max(spent, key=lambda m: m["used"]) if spent else None


def unready(cfg, name, providers):
    """Why this model cannot run a turn here, or None when nothing says so: what its harness said,
    so a named or saved model is refused or handed over as one whose harness cannot run.

    Read off the `harnesses` a pick's `readiness` asked; a read that carries none withholds
    nothing, as a turn goes ahead on an `auth` verb that said nothing.
    """
    # 9 Dec 2026: [models.*] (via c -> Models) is the sole runtime on/off switch; models_off/companies no longer block configured models.
    return getattr(providers, "harnesses", {}).get(_asked(cfg, config.model(cfg, name)))


def model_spent(cfg, name, providers):
    """(spent, why) for the orchestrator choice: this model has nothing left to spend at all.

    The meters gating the model, the used side only -- that choice does not read pace, because
    being ahead of pace is not a reason to refuse the seat the user works from -- as read
    (`unheld`), off the login a seat reads: a part held for another model's cap refuses no seat.
    """
    providers = _read(cfg, name, unheld(providers))
    watched, label = _gating_meters(cfg, name, providers)
    spent = [m for m in watched if m.get("tier_a_exhausted", m.get("exhausted"))]
    left = credits_note(providers.get(config.model(cfg, name)["provider"]))
    if spent:
        worst = max(spent, key=lambda m: m["used"])
        if left:
            return False, f"{worst['name']} {worst['used']}% used, {left}"
        return True, f"{worst['name']} {worst['used']}% used >= 100"
    if not watched:
        return False, f"{label} (not reported)"
    worst = max(watched, key=lambda m: m["used"])
    return False, f"{worst['name']} {worst['used']}% used < 100"


def marked(cfg, workers=None, role="executor", reviewers=None):
    """The list a pick for `role` reads: `workers` where given, else the role's selection."""
    if workers is None:
        workers, reviewers = config.role_groups(cfg, reviewers=reviewers)
        if role == "reviewer" and reviewers is not None:
            workers = reviewers
    return (list(workers) if workers is not None else
            config.reviewers(cfg) if role == "reviewer" else config.workers(cfg))


class _Order(list):
    """A `pick_order` list carrying `reads`: the per-model login readings it picked on, so a
    caller checking budget beside the pick (`staffing._budgeted`) reads the same login."""

    def __init__(self, items, reads):
        super().__init__(items)
        self.reads = reads


def _candidates(cfg, providers, names, rule=None):
    """(candidates, reads, gates) for `names` in `config.offered`: models not spent, narrowed by
    `rule(candidates, reads)` where given, then payg left out while any subscription model is
    below pace (`margin`)."""
    limit = margin(cfg)

    def mode(name):
        entry = config.model(cfg, name)
        return (harness_plugin(entry["harness"]).mode(entry) or entry.get("mode")
                or cfg["providers"][entry["provider"]].get("mode", "subscription"))

    reads = {n: _worker_reading(cfg, n, providers) for n in names}
    gates = {n: model_exhausted(cfg, n, providers, reading=reads[n]) for n in names}
    candidates = [n for n in names if not gates[n][0]]
    if rule is not None:
        candidates = rule(candidates, reads)
    # A marked payg model takes no half of the draw while a marked subscription model has room:
    # it bills by the token.  Asked on 16 Dec 2026 whether it should be drawn like any other
    # mark ("exec if multiple, then choose randomly 50/50"), the owner: "Leave all four".
    subs = [n for n in candidates if mode(n) != "payg"]
    if any((pace := model_pace(cfg, n, reads[n])[0]) is None or pace <= limit for n in subs):
        candidates = subs
    return candidates, reads, gates


def pick_order(cfg, providers, workers=None, *, role="executor", orchestrator=None, quiet=False,
               repo=None, skip=(), reviewers=None, draw=None, rule=None):
    """The workers for a role in an order drawn from a text, the role and each one's name alone,
    a model on credits (`on_credits`) after every one with a window left, low or not, and within
    each of those one running low (`model_low`) after every one that is not, with more left first
    among those running low; nothing else orders them, and the lab rule over it is
    `staffing.best_pair`'s.  One whose meters report nothing is not running low; among those not
    running low, and among those running low with the same whole percent left, the draw alone
    orders them: nothing waits for a meter that is not spent.  The owner, 24 Nov 2026: "exec if
    multiple, then choose randomly 50/50 no preferance".  The text is `AK_PICK_DRAW` where the
    environment sets it, the tests' seam, else `draw`, else the id of the run this thread serves
    (`gitcall._RUN_CONTEXT`): so every pick for one run, in whichever process, gives one order,
    and across runs each of N candidates comes first about one time in N.  With no text, or an
    empty one -- a pick for no run -- they come as the role's marks list them (`marked`).

    The exclusion is a gate meter at 100%
    used with no credits left; `skip` names models a caller leaves out before any of this reads
    the list, as is a name the config no longer offers (`config.offered`): a run's saved lists
    outlive the config, and a mark retired since leaves the run the others it allowed.  `rule`,
    where given, takes the unspent candidates and their `reads` and returns those that stay,
    before payg models are left out.  payg
    providers are the exception: they cost money, so they stay out while any subscription model
    is still below pace, and a subscription model whose meters report nothing counts as below
    it.  Where the harness's own config says what a model is paid from, that outranks the
    model's own `mode`, which outranks its provider's.

    Each role stays within its selection.  `quiet` keeps the exclusions and each candidate's
    unknown budget off stderr for JSON output, whose providers already carry them as
    structured fields.
    """
    offered = config.offered(cfg)
    tier_b = [n for n in marked(cfg, workers, role, reviewers) if n in offered and n not in skip]
    candidates, reads, gates = _candidates(cfg, providers, tier_b, rule)
    if not quiet:
        for name, (exhausted, reason) in gates.items():
            if exhausted:
                print(f"pick {role}: {name} excluded: {reason}", file=sys.stderr)
        now = time.time()
        for name in candidates:
            budget, reason = model_budget(cfg, name, reads[name], now)
            if reason is not None:
                provider = config.model(cfg, name)["provider"]
                print(f"pick {role}: {name} ({provider}) budget {budget:g} unknown: "
                      f"{reason.removeprefix('unknown: ')}", file=sys.stderr)
    # the environment's own bytes, not the text a locale decodes them to: every process handed
    # the same AK_PICK_DRAW draws alike
    text = os.environb.get(b"AK_PICK_DRAW")
    if text is None:
        text = (draw if draw is not None else
                getattr(gitcall._RUN_CONTEXT, "state", {}).get("run_id") or "").encode()

    def drawn(name):     # not `hash`, which each process salts anew
        return hashlib.sha256(text + f"\0{role}\0{name}".encode()).digest() if text else b""

    def rank(name):
        read = reads[name]
        return (on_credits(cfg, name, read), model_low(cfg, name, read), drawn(name))

    # The owner, 24 Nov 2026: "we dont want exec or revie rounds to abort becuase usage ran out
    # [...] like when 1% remaining, pick the other, unless the other also 1%".  The 1% was an
    # example, and 1% of a five-hour window is less than one turn takes: running low is
    # `model_low`'s line, ak's one, LOW_FLOOR or what the drain eats until ak reads it again.
    return _Order(sorted(candidates, key=rank), reads)


# `resets` is when the shared week opens again, the same answer the menu row gives after that
# same word, off the same meter.  The usage-limit credits that used to hold that heading are
# `resets held`, which is what every note about them already says in longer words.  `left`
# names no week, because not every window is one: MiMo's plan runs thirty days.  No cell says
# what a week holds at token list prices: the owner, 24 Nov 2026, "token prices and usage of a
# meter are completely different. Instead, we want to know how much is the user paying per
# month", which `a month` says.
HEADERS = ("provider", "model(s)", "left", "a month", "resets", "week elapsed",
           "session", "resets held", "headroom", "budget", "outlook")
MONTH = 52 / 12 * 7 * 86400     # the weeks a month's price pays for
# The columns a migration added that a query here reads as `{added[<table>.<column>]}`.
ADDED = ("meter_readings.scope",)


def _select(query, *args):
    """What `query` finds in history.db; nothing where it cannot answer, as before a table is.
    Its `{added[<table>.<column>]}` of a column ADDED names is that column, or NULL in a
    history.db no write has added it to yet, as a read connection adds no column.  Looked for in
    the query's own read: a write adding it and a row between a look and the query left that
    row's column unread."""
    try:
        with contextlib.closing(history._connect(readonly=True)) as db:
            db.execute("BEGIN")     # one snapshot for the look and the query; in WAL no write waits
            added = {name: name.split(".")[1] if db.execute(
                         "SELECT 1 FROM pragma_table_info(?) WHERE name = ?",
                         name.split(".")).fetchone() else "NULL"
                     for name in ADDED}
            return db.execute(query.format(added=added), args).fetchall()
    except (OSError, sqlite3.Error):
        return []


def _now():
    """The moment `ak usage` reports at.  An answer key names its clock in `AK_USAGE_CLOCK`, a
    file of Unix seconds read anew each time, so it reaches whatever program the key runs;
    unset, the real clock."""
    clock = os.environ.get("AK_USAGE_CLOCK")
    return float(Path(clock).read_text()) if clock else time.time()


def _pct(value):
    return "-" if value is None else f"{value:.0f}%"


def _left(used):
    """What a meter at `used`% has left, in the menu's polarity, or None when it reports nothing."""
    used = _number(used)
    return None if used is None else max(0.0, min(100.0, 100.0 - used))


def _num(value, places):
    return "-" if value is None else f"{value:.{places}f}"


def plan(provider, account=None):
    """The plan `provider`'s login `account` (None, its usual one) is on now (`plan_on`)."""
    # A login's plan is read where its adapter names one, never chosen by hand.  The owner, 12 Dec
    # 2026: "On each login the user should be able to chose what the sub type is, or ak reads it
    # itself if possible even better"; asked whether to still build the choice: "Don't build it".
    return plan_on(account_reading(_cached_provider(provider), account),
                   *logins.since(provider, account)[1:])


def plan_on(reading, named, replaced):
    """The plan of a login: what its `reading` last named (`_kept`), null included, where that
    was since the login `replaced` the one before it, else the one `named` by `login-end`, or
    None.  ChatGPT's login goes on naming the plan it was made on for days after a change."""
    at, replaced = _number(reading.get("plan_at")), _number(replaced)
    if "plan" in reading and (replaced is None or at is not None and at > replaced):
        return _text(reading["plan"])
    return _text(named)


def marked_providers(cfg):
    """The providers that have a model marked for a role:
    as `[defaults]`'s orchestrator, a worker or a reviewer, or as a seat record's own.
    Computed once per report so two logins of one provider never disagree."""
    used = config.marked_models(cfg, continued=False)
    return {cfg["models"][name]["provider"] for name in config.offered(cfg) if name in used}


def no_use_read(cfg, provider, account, prov, cost, marked, now):
    """Whether the login `account` of `provider` (None, its usual one), `prov` its reading, priced
    at `cost` and its provider `marked`, shows no use read in the MONTH up to `now`: the readings
    ak keeps of the meter that is its shared week now (`shared_week`) up to `now` begin a MONTH
    back or more, and none taken in that MONTH has `used` above 0.  A model's own cap of that
    meter's name (`scope`) is no reading of it.  The provider's meter, not ak's turns: older
    turn rows name no model, and what the owner uses a login for outside ak is use.  Only what
    was read: a stretch nobody read changes nothing, as a meter spent and reset in it was not.
    A login with no shared week, its 5h session alone, is never said so: which of its other
    readings are that login's own cannot be told from what is kept.  The owner, 24 Nov 2026,
    asked whether to leave that: "Leave it"."""
    week = shared_week(cfg, provider, prov, now)
    if cost is None or not marked or week is None:
        return False
    since = now - MONTH
    [(old, spent)] = _select(
        "SELECT MIN(at) <= ?, MAX(at >= ? AND used > 0) FROM meter_readings WHERE provider = ? "
        "AND account = ? AND meter = ? AND {added[meter_readings.scope]} IS NULL AND at <= ?",
        since, since, provider, account or config.DEFAULT_ACCOUNT, week["name"],
        now) or [(None, None)]
    return bool(old) and not spent


def _month(code, cost, marked, no_use):
    """`a month`'s cell: `cost` in currency `code` (`amount`), with `no role marks its models`
    where a priced login's provider has no model on and marked, else `no use read in a month`
    where its month shows none (`no_use_read`); `-` for no price."""
    if cost is None:
        return "-"
    note = ("no role marks its models" if not marked
            else "no use read in a month" if no_use else None)
    return amount(code, cost) + (f"{terminal.separator()}{note}" if note else "")


def _budget_label(value, reason):
    if reason is not None:
        return "unknown"
    value = round(value, 1)
    return f"{value:.1f} " + ("slack" if value > 1 else "ahead" if value < 1 else "in step")


def _worst(meters):
    """The meter of this set that is furthest along, or None when there is no set."""
    return max(meters, key=lambda m: m["used"], default=None)


def reset_when(meter, now=None):
    """When this meter's window opens again, in the reader's own time: `Fri 14:00`, or `in 3d`.

    More than six days out, in a window longer than a week, it is a date, `23 Oct`: a weekday
    that far off reads as this week's, and a 30-day plan's reset is not.  A weekly window keeps
    its weekday, since it can never be further off than that.  A meter that names no moment
    but says how long it still has to run -- `resets_in` seconds -- gives the duration instead,
    because that is still an answer.  One that says neither says nothing: a guessed reset is
    the one number here nobody could check.  The menu prints this after the word `resets` and
    the table under that heading, so both say the same thing.
    """
    now = time.time() if now is None else now
    meter = meter if isinstance(meter, dict) else {}
    at = _number(meter.get("resets_at"))
    if at is not None and at > now:
        try:
            when = time.localtime(at)
            window = _number(meter.get("window_secs"))
            if at - now > 6 * 86400 and not (window and window <= 7 * 86400):
                return f"{when.tm_mday} {time.strftime('%b', when)}"
            return time.strftime("%a %H:%M", when)
        except (OverflowError, OSError, ValueError):
            return ""
    secs = _number(meter.get("resets_in"))
    return f"in {terminal.format_age(secs)}" if secs and secs > 0 else ""


def as_of(prov, now=None):
    """`as of HH:MM` when this reading is older than half an hour, else "".

    The menu row and the notes under `ak usage` both say the reading's age off this one
    answer, so the two can never disagree about when it was taken.  A probe the endpoint
    refused says nothing about that at all: the reading it could not replace stands as it
    was, and past half an hour its age says the rest.  The moment is the reading's own
    `fetched_at`, and only where no reading ever wrote that down is the last ask's
    `probed_at` any answer; a reading that wrote neither, or neither as a number, has no
    age to say.  The weekday joins the hour when the reading is not from today, in the
    reader's own time, as `resets` is.
    """
    now = time.time() if now is None else now
    prov = prov if isinstance(prov, dict) else {}
    taken = _taken(prov)
    if taken is None or now - taken <= AS_OF_AFTER:
        return ""
    try:
        then, today = time.localtime(taken), time.localtime(now)
        if (then.tm_year, then.tm_mon, then.tm_mday) == (today.tm_year, today.tm_mon,
                                                         today.tm_mday):
            return time.strftime("as of %H:%M", then)
        return time.strftime("as of %a %H:%M", then)
    except (OverflowError, OSError, ValueError):
        return ""


def refusal_text(prov, text):
    """Whether these words are the refusal talking, and so say nothing anywhere.

    A lone error is displayable whatever its words -- `? muse usage timed out after 30s`
    is the adapter's own line for a probe that failed.  But beside `probe_error` the same
    words are the endpoint refusing: the first refused probe leaves them as the reading's
    error with nothing kept, and a later one keeps them with the reading.  The row and
    `ak usage` print no such words; the reading's age says the rest.
    """
    return prov.get("probe_error") is not None and probe_refused(text) is not None


def _rate(meter):
    """Used% per hour, as this window has actually been spent, or None when it cannot be seen.

    A window nothing has been spent in yet -- no elapsed time, or none reported -- has no rate
    to project from, and a made-up one would be the one number here nobody could check.
    """
    elapsed, window = _number(meter.get("elapsed")), _number(meter.get("window_secs"))
    if elapsed is None or window is None or elapsed <= 0 or window <= 0:
        return None
    return _seen(meter) / (elapsed / 100.0 * window / 3600.0)


def outlook(prov):
    """When this provider runs dry, at the rate it has been spent since its window opened.

    The observed drain rate is the only thing there is to go on, and headroom is what it has
    left to eat.  When that outlasts the window there is nothing
    to warn about -- the meter refills before the rate empties it -- and that is `on track`.  A
    provider that reports no week, or no time to have spent one in, says so rather than being
    guessed at, and a spent one says that outright.
    """
    if prov.get("exhausted"):
        return "exhausted"
    if prov.get("on_credits"):
        return "on credits"
    week = _weekly(prov)
    room = _headroom(week)
    if prov.get("error") or room is None:
        return "unknown"
    rate = _rate(week)
    if rate is None:
        return "-"
    if rate <= 0:
        return "on track"           # nothing spent yet: this week ends before the rate bites
    hours = room * 100.0 / rate
    window_left = (100.0 - week["elapsed"]) / 100.0 * week["window_secs"] / 3600.0
    return "on track" if hours >= window_left else f"runs out in ~{max(1, round(hours / 24))}d"


def _accounts(cfg, providers):
    """(label, provider, record, account) per provider, and per account of one that lists
    several: the account None for a provider with one login."""
    for name, prov in providers.items():
        if not isinstance(prov, dict):
            continue
        accounts = prov.get("accounts")
        if isinstance(accounts, dict) and accounts:
            yield from ((config.account_label(cfg, name, account), name,
                         record if isinstance(record, dict) else {}, account)
                        for account, record in accounts.items())
        else:
            yield config.account_label(cfg, name, None), name, prov, None


def rows(cfg, providers):
    """One row per provider, in plain words: what is left of its week and session, and how long.

    Every number reads the shared week (`_as_shared`), the one the menu row names; a row with
    no shared week reads the tightest weekly meter.  `a month` is what one login of its plan
    costs in `[money] currency` (money.price), `-` where it has no price there or no plan is
    read, with `no role marks its models` where its provider has no model on and marked
    (`marked_providers`), else `no use read in a month` where `no_use_read`.  A provider with
    several accounts is a row per account, `Claude II`, each on its own meters and its own plan.
    """
    now, used = _now(), marked_providers(cfg)
    code, out = money.currency(cfg), []
    for label, name, prov, account in _accounts(cfg, providers):
        _, shared, shown, week, session = _row_view(cfg, name, prov, now)
        models = ", ".join(n for n, e in config.model_entries(cfg).items()
                           if e.get("provider") == name)
        on = plan(name, account)
        cost = None if on is None else money.price(cfg, name, on, code)
        marked = name in used
        out.append((label, models or "-", _pct(_left(week["used"] if week else None)),
                    _month(code, cost, marked,
                           no_use_read(cfg, name, account, prov, cost, marked, now)),
                    reset_when(shared, now) or "-",
                    _pct(week["elapsed"] if week else None),
                    _pct(_left(session["used"] if session else None)),
                    _num(resets_held(prov, now), 0),
                    _num(provider_headroom(shown, cfg, name), 1),
                    _budget_label(*provider_budget(shown, now)), outlook(shown)))
    return out


def review_pair(cfg, providers):
    """The first runnable pair in the loop's pick order."""
    try:
        executor, reviewer = staffing.pick_models(cfg, providers, None, None, lambda _: None,
                                             quiet=True)
    except turns.QuotaDry:
        return None
    return {"executor": executor, "reviewer": reviewer,
            "self_reviewed": staffing.same_model(cfg, executor, reviewer)}


def _kept_rows(cfg, name, prov, now):
    """[(label, pct)] under `left` for the part of this login's shared week `_leaving` holds for
    caps, empty where `left` is not that week or nothing is held."""
    view, shared, _, _, _ = _row_view(cfg, name, prov, now)
    if shared is None or shared is not _holding_week(view.get("meters"), now):
        return []
    held = _leaving(shared, prov.get("meters"), now)
    if "held_for" not in held:
        return []
    return [(terminal.plain(f"kept for {held['held_for']}"), _pct(held["used"] - held["read"]))]


def render(cfg, providers, order, *, repo=None):
    now = _now()
    table = [HEADERS] + rows(cfg, providers)
    # read off each login's full meters before _as_shared drops scoped caps: shows why another
    # model leaves part of what `left` reads for the cap's model
    kept = [_kept_rows(cfg, name, prov, now) for _, name, prov, _ in _accounts(cfg, providers)]
    kept_need = max((2 + terminal.cells(label) + 2 for held_rows in kept for label, _ in held_rows),
                    default=0)
    widths = [max(terminal.cells(row[i]) for row in table) for i in range(len(HEADERS))]
    width = terminal.width()
    if width >= 60 and sum(widths) + len(widths) - 1 > width:
        table[0] = ("provider", "model(s)", "left", "month", "resets", "elapsed",
                    "session", "held", "room", "budget", "outlook")
        widths = [max(terminal.cells(row[i]) for row in table) for i in range(len(HEADERS))]
    if sum(widths) + len(widths) - 1 <= width:
        # widen `model(s)` for held sub-rows only while the table still fits, never pushing
        # other logins out of the table into cards
        extra = kept_need - (widths[0] + 1 + widths[1] + 1)
        if extra > 0 and sum(widths) + len(widths) - 1 + extra <= width:
            widths[1] += extra
        left_col = widths[0] + 1 + widths[1] + 1
        lines = [terminal.styled(" ".join(terminal.pad(cell, w)
                                          for cell, w in zip(table[0], widths)).rstrip(), "dim")]
        for row, held_rows in zip(table[1:], kept):
            lines.append(" ".join(terminal.pad(cell, w) for cell, w in zip(row, widths)).rstrip())
            for label, value in held_rows:
                gap = left_col - 2 - terminal.cells(label)
                if gap >= 2:
                    lines.append(f"  {label}{' ' * gap}{value}")
                else:
                    for part in terminal.wrap(label, max(1, width - 2)):
                        lines.append("  " + part)
                    lines.append(" " * left_col + value)
    else:
        # The full headings and all the meters still fit on a phone, as aligned label/value
        # pairs under each provider. Nothing is silently cut to squeeze a row.
        lines = []
        sep = " · " if terminal.utf8() else " - "
        base_label = max(terminal.cells(label) for label in HEADERS[2:])
        # leave room for values so a long cap scope folds onto its own line instead of crushing them
        max_label = max(base_label, width - 20)
        cards = [(row[0], row[1], [(HEADERS[2], row[2]), *held_rows, *zip(HEADERS[3:], row[3:])])
                 for row, held_rows in zip(table[1:], kept)]
        label_width = max((terminal.cells(label) for _, _, pairs in cards for label, _ in pairs
                           if terminal.cells(label) <= max_label), default=base_label)
        pad_width = 2 + label_width + 2
        value_room = max(1, width - pad_width)
        for name, models, pairs in cards:
            if lines:
                lines.append("")
            lines.extend(terminal.styled(line, "bold")
                         for line in terminal.wrap(f"{name}{sep}{models}", width))
            for label, value in pairs:
                wrapped = terminal.wrap(value, value_room)
                if terminal.cells(label) <= label_width:
                    prefix = "  " + terminal.pad(label, label_width) + "  "
                    for n, part in enumerate(wrapped):
                        lines.append((prefix if n == 0 else " " * pad_width) + part)
                else:
                    for part in terminal.wrap(label, max(1, width - 2)):
                        lines.append("  " + part)
                    for part in wrapped:
                        lines.append(" " * pad_width + part)
    for name, prov in providers.items():
        split = _split_week(cfg, name, prov)
        if split is None:
            continue
        shown_split = _split_week(cfg, name, display_reading(prov, now))
        if shown_split is not None:
            scoped, gap = shown_split["scoped"], shown_split["gap"]
            # the same polarity as the column; the gap stays in points of the week spent
            lines += [f"{config.provider_name(cfg, name)}: "
                      f"weekly_all {_pct(_left(shown_split['all_used']))} left, "
                      f"{scoped['name']} {_pct(_left(scoped['used']))} left, gap {gap:g}"]
        models = [(n, e) for n, e in config.model_entries(cfg).items()
                  if e.get("provider") == name]
        budgets = [(n, model_budget(cfg, n, providers, now)) for n, _ in models]
        if len({value for _, value in budgets}) > 1:
            lines.append("  budget: " + "; ".join(f"{n} {_budget_label(*value)}"
                                                  for n, value in budgets))
    # a row reads the shared week, so a cap its provider names for one model, its week's or its
    # 5h window's, is said under the table, in the menu row's words (`menu.scoped_notes`)
    lines += [f"{label}: {meter['scope']} {_pct(_left(meter['used']))} left"
              for label, _, prov, _ in _accounts(cfg, providers)
              for meter in display_reading(prov, now)["meters"] if meter.get("scope")]
    # the numbers say the provider is unknown; only the adapter can say why -- and a
    # refusal is not a why, so an error that only says the probe was refused says nothing
    lines += [f"note: {name} {prov['error']}" for name, _, prov, _ in _accounts(cfg, providers)
              if prov.get("error") and not refusal_text(prov, prov["error"])]
    # ... and a reading older than half an hour says when it was taken, in the menu row's
    # own words -- while a displayed meter of it remains; a probe the endpoint would not answer
    # says nothing about that at all
    for label, name, prov, account in _accounts(cfg, providers):
        view, _, _, week, session = _row_view(cfg, name, prov, now)
        displayed = [m for m in (week, session) if m is not None]
        displayed += [m for m in view["meters"] if m.get("scope")]
        if account in (None, providers[name].get("account")) and _split_week(cfg, name, prov):
            shown_split = _split_week(cfg, name, view)
            if shown_split is not None:
                displayed += [shown_split["week"], shown_split["scoped"]]
        note = _display_age(view, displayed, now)
        if note:
            lines.append(terminal.styled(f"note: {label} {note}", "dim"))
    # a reset the owner spent, for as long as the meters it went and re-read stay cached
    lines += [f"{config.provider_name(cfg, name)}: {note}" for name, prov in providers.items()
              for note in prov.get("notes") or []]
    lines += [f"{name}: {note}" for name, _, prov, _ in _accounts(cfg, providers)
              if (note := credits_note(display_reading(prov, now)))]
    lines.append("drawn per run among: "
                 + (", ".join(order) if order else "(none: every worker's provider is exhausted)"))
    pair = review_pair(cfg, providers)
    if pair:
        lines.append(f"review: {pair['executor']} by {pair['reviewer']}"
                     + (", self-reviewed" if pair.get("self_reviewed") else ""))
    return "\n".join(part for line in lines for part in
                     ([line] if terminal.cells(terminal.plain(line)) <= width else
                      terminal.wrap(line, width)))


def week_names(cfg, providers):
    """{provider: {account: the name of its login's shared week (`shared_week`), None where it
    has none}} of each login of `providers` (`_accounts`): the meter its readings are of."""
    meters = {name: {} for name in providers}
    for _, name, prov, account in _accounts(cfg, providers):
        meters[name][account] = (shared_week(cfg, name, prov) or {}).get("name")
    return meters


def main(argv):
    if command_help.show("usage", argv):
        return 0
    as_json = "--json" in argv
    for arg in argv:
        if arg != "--json":
            raise config.Error(f"usage: ak usage [--json]  (got {arg!r})")
    cfg = config.load()
    providers = collect(cfg)
    repo = Path.cwd().name
    order = pick_order(cfg, providers, quiet=as_json, repo=repo)
    if as_json:
        now = _now()
        used = marked_providers(cfg)
        code = money.currency(cfg)
        for _, name, prov, account in _accounts(cfg, providers):
            prov["plan"] = plan(name, account)
            # the plan it shows priced, not the plan read again: a probe meanwhile may change it
            prov["price"] = money.price(cfg, name, prov["plan"], code)
            prov["marked"] = name in used
            prov["no_use_read"] = no_use_read(cfg, name, account, prov, prov["price"],
                                              prov["marked"], now)
        json.dump({"providers": providers, "pick_order": order,
                   "review": review_pair(cfg, providers)}, sys.stdout, indent=2)
        print()
    else:
        print(render(cfg, providers, order, repo=repo))
    return 0
