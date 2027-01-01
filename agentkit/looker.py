"""A seat's event heard and looked at by a process already warm: who runs hooks/seat-state.sh's
and watch.start_look's look, hears every event but a Stop, which its hook writes itself, judges
the turn's end hooks/orchestrator-stop.sh hands over (`turn_end.judge`) and shows a run's step on
its seat's bar (`handback.publish_seat`).

A fresh Python spends seconds on its imports and on reading every run before it writes, looks or
judges (`watch.hook_look`).  `serve`, forked by the warm server's reader and leaving with it, or
started alone by a tick (`warm.start`), has both done, at the priority of what started it, and
reads the runs again at each wake as the menu does (`menu.run_records`).  `ask`, Python without
agentkit, hands it the look over a socket in STATE, and it forks a child per call to hear the
event (`record`, a prompt's `prompted`) and look on the runs as read, or to judge, on the runs
read again through what the looker parsed.  Anything amiss goes cold: with no looker, one older
than the install or one silent for `warm.WAIT`, `ask` does it all itself.
Never lost nor run twice: a child acts once the client says go, and the client, once it has, never
acts itself.
"""

import os
import sys


def ask(repo, seat, owner="", event="", *kind):
    """Look at that seat, the words said on stdin, the owner's where `owner` is "true": the
    looker's, else this process's own, returning once the look ends.  With the event's `kind`,
    and its own words after a NUL on stdin -- a prompt's caller after its kind, and its payload
    after its words (`prompted`) --, the event is heard there first and this returns once its
    fact is down, having printed what hearing it said, the look going on behind.  The event
    `judge`, a turn's end's payload after the NUL, returns once judged, having printed the
    answer (`turn_end.judge`).  In a session of its own: a harness ending the hook group ends
    none of it."""
    import _socket
    from warm import WAIT, hook_name, place  # beside this file: as a script, it imports no agentkit
    if os.getpgrp() != os.getpid():     # where it may, as a group leader may not
        os.setsid()
    said, *text = sys.stdin.read().split("\0")
    fact = (*kind, *text)
    state, name = place(repo)
    here = None
    try:
        here = os.open(".", os.O_RDONLY)   # the hook's directory, where a cold look runs
        os.chdir(state)        # the socket by its name: a sandbox's path is past 108 bytes
        conn = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        conn.settimeout(WAIT)
        conn.connect(hook_name(name))
        # in the environment it is heard in, as a cold hearing is: its pane, the adapters that
        # say what it means, where its harness keeps its conversations (`_take`)
        data = b"\0".join([*map(os.fsencode, (seat, owner, event, said)), b"%d" % len(fact),
                           *map(os.fsencode, fact),
                           *(key + b"=" + value for key, value in os.environb.items())])
        conn.sendall(len(data).to_bytes(4, "big") + data)     # NUL is in none of them
        if conn.recv(1) == b"R":
            conn.sendall(b"G")     # the look is the child's from here: nothing goes cold after
            try:
                conn.settimeout(None)
                # what the child says is the hook's output, until it lets go: once its fact is
                # down, or as its look ends
                while told := conn.recv(1 << 16):
                    sys.stdout.buffer.write(told)
            except OSError:
                pass
            return
    except OSError:
        pass
    if here is not None:
        os.fchdir(here)
    sys.path[0] = repo
    from agentkit import looker
    looker.take(seat, owner, event, said, fact, sys.stdout.buffer.write, _behind)


def _behind():
    """The hook goes on as this process leaves, its fact down and what it said with it: the look
    is a child's, holding none of the hook's output."""
    sys.stdout.flush()
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    if os.fork():
        os._exit(0)


def take(seat, owner, event, said, fact, say, go, records=None):
    """That event as hooks/seat-state.sh hears it: one handed over with its `fact` is heard first
    -- a prompt by `prompted`, which `say`s the hook's output, any other by `record` --, the
    owner's word answering at that moment, and `go()` lets the hook go on; then the look.
    hooks/orchestrator-stop.sh's `judge` is judged instead, and its answer `say`d, and the
    `publish` of a run's step (`handback.redress_seat`) shown on the seat's bar, with no look."""
    if event == "judge":
        # on every run read again, as cold, never on `records`: a run at rest the looker has not
        # read since it changed can end a turn or hold it, and what the looker parsed makes the
        # read a stat a run (`record.runs`)
        from . import turn_end
        say(turn_end.judge(seat, *fact).encode())
        return
    if event == "publish":
        from . import config, handback, menu

        def read():
            # `records` predates the locks. A peer may since have replaced one of this seat's runs.
            return menu.run_records(cache=False, strict=True, seat=config.normalize_session(seat))

        handback.publish_seat(seat, None if records is None else read)
        return
    answered = ""
    if fact:
        mine = owner == "true"
        at = (prompted(seat, said if mine else None, *fact, say, records)
              if event == "UserPromptSubmit" else record(seat, event, *fact, said))
        answered = at if mine else ""
        go()
    look(seat, answered, event, said, records)


def prompted(seat, said, kind, pid, text, payload, say, records=None):
    """A prompt as hooks/seat-state.sh hears it, `said` the owner's words or None: its moment
    (`config.heard_at`) starts the turn hooks/orchestrator-stop.sh judges its end against, before
    anything may fail or run late; the seat goes on in the conversation its hook's caller `pid`
    went to (`Harness.follow`), and the prompt's news, read on `records`, is `say`d
    (`orch.prompt_news`); only then does its fact take the place of the question that news read.
    A failure following or reading the news says nothing and stops neither."""
    import contextlib
    import json
    from . import config
    at = config.heard_at(seat)
    try:
        parsed = json.loads(payload)
    except (ValueError, TypeError, RecursionError):
        parsed = None
    native = config.native_turn(parsed)
    # under the name its harness was launched with, which the stop hook reads it by
    config.write_latch(config.stop_path(seat), {"session": seat, "turn": at, "blocks": 0,
                                                **({"native_turn": native} if native else {})})
    with contextlib.suppress(Exception), contextlib.ExitStack() as after_news:
        if not isinstance(parsed, dict):
            raise TypeError
        from . import orch
        payload = parsed
        if pid:
            with contextlib.suppress(Exception):    # the seat stays put, and its news still goes
                plugin = orch.seat_plugin(config.session_record(config.resolve_session(seat)) or {})
                plugin.follow_prompt(seat, payload, int(pid), said is not None, after_news)
        news = orch.prompt_news(seat, payload.get("session_id"), said, records)
        if news:
            say(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                   "additionalContext": news}}).encode() + b"\n")
    config.record_hook_fact(config.resolve_session(seat), {
        "session": seat, "event": "UserPromptSubmit", "kind": kind, "text": text, "at": at})
    return at


def record(seat, event, kind, text, said=""):
    """The moment that seat heard an event neither a prompt nor a Stop (`config.heard_at`),
    taken first, its fact then put in place of the one standing (`config.record_hook_fact`)
    unless that one is kept.  A failed turn hands over its payload as what it `said`: its fact
    holds the words and type `lifecycle.failure_fields` reads there.  So does a tool batch, whose
    hook Muse does not wait for: on a busy machine one card's answer is heard after the next card
    went up, so its fact names the `conversation` whose record says which stands (`watch.seat_fact`).

    Claude says its prompt is idle a minute after a turn ends whether or not background work is
    in flight: a seat waiting on work it started is not idle, and the Stop that said so stands
    until that work's notification begins a turn; a question going up still replaces it.  A
    notice the seat's own manifest gives no state writes nothing, and nor does one meaning what
    the fact standing means -- a permission notice six seconds after the PermissionRequest that
    wrote its question down.  An event it marks `interrupt` always writes: the owner stopped a
    turn a harness with no prompt hook began under an earlier Stop's at_prompt, which that Stop
    does not say.  A nudged harness's `failed` event (`watch.stop_enforced`) also writes: its
    Stop writes directly, so a bare StopFailure (when its job list was unread) must still replace
    an earlier Stop.  Where nothing can say -- no record names the harness, or the asking fails,
    however late -- the event is written all the same."""
    from . import config
    at = config.heard_at(seat)      # before the classifier's imports, however long they take
    row = config.resolve_session(seat)
    fact = {"session": seat, "event": event, "kind": kind, "text": text, "at": at}
    if event in ("StopFailure", "PostToolBatch") and said:
        import json
        from . import lifecycle
        payload = json.loads(said)
        if event == "PostToolBatch":
            fact["conversation"] = payload.get("session_id")
        elif payload == {"child": True}:
            fact["child"] = True
        else:
            fact.update(lifecycle.failure_fields(payload))

    def background(standing):
        return ((event, kind) == ("Notification", "idle_prompt")
                and standing.get("event") in ("Stop", "StopFailure")
                and standing.get("kind") == "background")
    try:
        from . import watch
        harness = watch.seat_model(config.load(), row)[0]
        state, named = watch.hook_state(harness, fact)[:2]
        passive = bool(harness) and not (
            named in watch.marked_events(harness, "interrupt")
            or watch.stop_enforced(harness) and named in watch.marked_events(harness, "failed"))

        def kept(standing):
            return background(standing) or passive and state in (
                None, watch.hook_state(harness, standing)[0])
        config.record_hook_fact(row, fact, kept)
    except Exception:       # the asking failed, before the fact standing was read or as it was
        config.record_hook_fact(row, fact, background)
    return at


def look(seat, answered, event, said, records=None):
    """`watch.hook_look` for that event as hooks/seat-state.sh hears it, on `records`: a card's
    answer is the owner's word only where they gave one."""
    import json
    from . import watch
    card = event == "PostToolUse" and bool(said)
    watch.hook_look(seat, float(answered) if answered else None, "" if card else said,
                    prompt=event == "UserPromptSubmit", card=json.loads(said) if card else None,
                    records=records)


class _Bars:
    """Attached seats' task bars, reconciled in at most one disposable fork.
    Only a fresh tmux listing confirming every bar (`statusbar.reconcile_tasks`) confirms a
    sample, so a failed write or a hook that ran between wakes cannot strand line two."""

    checking = sample = None

    def close(self):
        checking, self.checking = self.checking, None
        if checking is not None:
            checking.close()

    def stir(self, listener):
        import signal
        import socket
        from . import bar_tasks, config, menu, statusbar, update
        if self.checking is not None:
            try:
                matched = self.checking.recv(1)
            except OSError:
                return
            if not matched:
                self.sample = None
            self.close()
        if (not update.publishes() or (held := menu._RUN_RECORDS) is None
                or (tasks := bar_tasks.by_seat(held.reader.split[2])) is None):
            self.sample = None
            return
        # A writer can show an entire short probe between two otherwise identical samples.
        try:
            stamp = (config.STATE / "statusbar.lock").stat().st_mtime_ns
        except FileNotFoundError:
            stamp = None
        except OSError:
            self.sample = None
            return
        sample = stamp, {name: [(*task, getattr(task, "reason", None), getattr(task, "age", None))
                                for task in own]
                         for name, own in tasks.items() if own}
        if sample == self.sample:
            return
        checking, reply = socket.socketpair()
        try:
            checking.setblocking(False)
            pid = os.fork()
        except BaseException:
            self.sample = None
            try:
                checking.close()
            finally:
                reply.close()
            raise
        if pid == 0:
            try:
                listener.close()
                checking.close()
                signal.signal(signal.SIGCHLD, signal.SIG_DFL)
                if statusbar.reconcile_tasks(tasks, bar_tasks.read):
                    reply.sendall(b"y")
            except BaseException:
                os._exit(1)
            os._exit(0)
        self.checking, self.sample = checking, sample
        reply.close()


def serve(listener, ino, reader=None, server=None):
    """Serve until the reader or its original server goes, or where `reader` is 0, alone, its
    checkout, the install changes or the socket is no longer ours. A refused event goes cold."""
    import select
    import signal
    import time
    # turn_end, bar_tasks and statusbar too, what forks judge and reconcile with, imported once
    from . import (bar_tasks, config, gitcall, host, menu, notify, record,  # noqa: F401
                   statusbar, turn_end, update, warm)
    reader = os.getppid() if reader is None else reader

    def gone():
        if not reader:
            return not os.path.exists(__file__)
        if os.getppid() != reader:
            return True
        if server is None:
            return False
        # Even a stopped reader is reparented when the server dies.
        stat = host.proc_stat(reader)
        return stat is None or stat.ppid != server

    def leave():
        # alone, it goes on as the new code's, as the server starts its next (`warm.serve`): the
        # exec lets go of its lock
        if not reader and update.outdated() and notify.installed_at() <= time.time():
            os.execv(sys.executable, [sys.executable, warm.__file__, "look"])
        os._exit(0)

    with record.share_strings():       # alone, it parses every run itself, as the reader does
        records = menu.run_records(cache=False, rest_may_lag=True)   # no SQLite crosses a fork
    if gone() or update.outdated():
        leave()                # its server went, or was installed over, as it read
    sock = listener.getsockname()
    listener.listen()
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)   # each look reaped as it ends
    watch = select.poll()
    watch.register(listener, select.POLLIN)
    bars, due = _Bars(), time.monotonic() + menu.STIR
    while True:
        warm._resident()       # a look forked from swapped memory reads it back first
        ready = watch.poll(max(0, int((due - time.monotonic()) * 1000)))
        try:
            if gone() or update.outdated() or os.stat(sock).st_ino != ino:
                leave()
        except OSError:
            os._exit(0)
        try:
            records = menu.run_records(cache=False, rest_may_lag=True)
        except (config.Error, OSError, ValueError, TypeError, KeyError):
            pass               # as a menu's read: what cannot be read now stays as last read
        if ready:
            if gone():
                os._exit(0)    # its server went as it read: refuse the request
            try:
                conn, _ = listener.accept()
            except OSError:
                continue
            if os.fork() == 0:
                listener.close()
                bars.close()
                _take(conn, records)
            conn.close()
        if not ready or time.monotonic() >= due:
            due = time.monotonic() + menu.STIR
            try:
                bars.stir(listener)
            except (record.StopRequested, gitcall.Stopped):
                bars.close()
                raise
            except Exception:
                bars.sample = None     # a failed stat or fork is no confirmation


def _take(conn, records):
    """In a fork of the looker: the event `conn`'s client hands over, once it says go."""
    import signal
    from . import config, update, warm
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)   # what the look runs is waited on
    try:
        conn.settimeout(warm.WAIT)
        asked = conn.makefile("rb")
        fields = asked.read(int.from_bytes(asked.read(4), "big")).split(b"\0")
        seat, owner, event, said = map(os.fsdecode, fields[:4])
        count = int(fields[4])
        fact = [*map(os.fsdecode, fields[5:5 + count])]
        environ = {key: value for key, _, value in
                   (item.partition(b"=") for item in fields[5 + count:]) if key}
        if update.outdated():
            raise OSError("outdated")       # installed over while the looker read: not its look
        adapters = os.fsencode(config.ADAPTER_DIR_ENV)
        if environ.get(adapters, b"") != os.environb.get(adapters, b""):
            raise OSError("other adapters")     # what an event means is the hook's adapters' to say
        conn.sendall(b"R")
        conn.settimeout(None)   # its go or its end: one given up on as it said go would be lost
        if asked.read(1) != b"G":
            raise OSError("not taken")
    except (OSError, ValueError, IndexError):
        os._exit(1)            # the client goes cold
    os.environb.clear()
    os.environb.update(environ)

    def go():               # the client goes on
        asked.close()
        conn.close()
    try:
        take(seat, owner, event, said, fact, conn.sendall, go, records)
    except BaseException:
        sys.excepthook(*sys.exc_info())     # into the server's log; alone or cold, to nowhere
    os._exit(0)                # Python's teardown would go over all the looker holds, for nothing


if __name__ == "__main__":
    sys.path[0] = os.path.dirname(os.path.realpath(__file__))   # warm.py, by its bare name
    ask(os.path.dirname(sys.path[0]), *sys.argv[1:])
