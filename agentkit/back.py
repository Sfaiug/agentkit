"""`ak back [--when-broken]`: put ~/agentkit back at its last final version.

The first move links that version's bin/ak at `versions.keep_link` until a move is final,
and while the link is there the cron line runs it with --when-broken before each tick on a home,
or each pass on a standby, which puts the move back once `WAIT` has passed from the link's time:
the first move gives it, or on a standby the pass that made it sets it to its end.  `ak back`
puts it back at once, and so does the move itself where the version it put live reads the home
as broken and the kept one does not, or on a client where the program it put live does
not start (`update.update_agentkit`).  The commit put back first gets a ref under
`update.FAILED`, so no move goes to it again; once it is back the owner is paged, and on a home a
seat is handed it to fix (`update.put_back_hand_back`), whose merge every move then waits for.
Every later step reads and runs from the version put back at ~/agentkit.
"""

import importlib
import os
import pkgutil
import sys
import time

import agentkit
from . import config, history, machines, notify, terminal, update, versions, watch

WAIT = 2 * watch.TICK_HUNG      # where ak pages that ticks stopped ending: 36 min ones were healthy


def main(argv):
    if argv not in ([], ["--when-broken"]):
        raise config.Error("usage: ak back [--when-broken]")
    config.ensure_dirs()
    with update.moving() as lock:
        if not lock:
            print("ak back: ak is moving now; nothing is put back", file=sys.stderr)
            return 1
        if not argv:
            return put_back(" by hand")
        within, alias = terminal.format_age(WAIT), config.server_alias()
        return put_back(f": its install.sh has not passed within {within}"
                        if (config.STATE / update.PENDING).exists()
                        else f": no pass of it copied {machines.label(alias)} within {within}" if alias
                        else f": no tick of it completed within {within}", WAIT, measure=_home())


def _home():
    """Only a missing server record proves this is home. `config.server_alias` also answers
    None for a record it could not read."""
    try:
        os.lstat(config.STATE / "server")
    except OSError as exc:
        return isinstance(exc, FileNotFoundError)
    return False


def put_back(why, wait=0, *, role=(), measure=False):
    """Put back the last move once `wait` has passed from the link's time and page with `why`.
    The restored install.sh gets the same `role` arguments as the move, empty by default or
    `--client ALIAS` for the Mac bridge.  `measure` keeps it, once installed, in the history: only
    for a home's own watchdog.  The caller holds `update.MOVING`.  Return the exit code.
    """
    live, link = update.agentkit_dir().resolve(), versions.keep_link()
    with versions.holding():    # as a tick making the move final holds it
        kept = versions.kept()
        if not kept:
            print("ak back: nothing to put back: no move of ak waits to be final", file=sys.stderr)
            return 1
        if wait and time.time() - os.lstat(link).st_mtime < wait:
            return 0
        if not update.code_moved():
            # the exchange puts the other version where this process's code is, so all of it
            # loads first; where that code moved already, as under the tick that made the move,
            # the exchange puts this process's own back there
            for module in pkgutil.walk_packages(agentkit.__path__, "agentkit."):
                importlib.import_module(module.name)
        moved, back = (versions.git(path, "rev-parse", "HEAD")[1] for path in (live, kept))
        # before anything sees the version put back: a move chosen before it looks again
        # under the lock this holds (update_agentkit)
        failed, said = versions.git(live, "update-ref", update.FAILED + moved, moved)
        if failed:
            print(f"ak back: {moved[:12]} could not be marked failed: {said}", file=sys.stderr)
            return 1
        try:
            versions.exchange(live, kept)
        except OSError as exc:
            print(f"ak back: {kept} could not be swapped in for {live}: {exc}", file=sys.stderr)
            return 1
        link.unlink()
        config.REPO = live     # even the repair reads the restored adapters for its child environment
        (config.STATE / update.PENDING).touch()     # each tick runs install.sh until it passes
        versions._repair_all(live)
    said = f"went back from {moved[:12]} to {back[:12]}{why}"
    code = _restored(live, moved, said, role=role)
    if sys.platform == "darwin":    # the version replaced last there is now the one put back from
        versions.tidy(live, kept)
    if measure and not code:
        # a loss goes unsaid: opening history.log can wait for ever, as on a pipe, and a line a full
        # disk keeps in stderr's buffer makes python exit 120
        _measure(live, moved, back, lambda _line: None)
    return code


def regression(commit, target, titles, output, log):
    """Restore the last pass, even after final(). The caller holds update.MOVING."""
    live = update.agentkit_dir()
    if (update.left_as_is() or update.upgrading() or update._published() != target
            or update._git("merge-base", "--is-ancestor", commit, "HEAD")[0]
            or update._git("merge-base", "--is-ancestor", target, commit)[0]):
        return
    if versions.git(live, "update-ref", update.FAILED + commit, commit)[0]:
        log(f"WARN ak back: could not mark {commit[:12]} failed")
        return
    if why := versions.switch(live, target, rollback=True):
        log(f"WARN ak back: {why}")
        return
    config.REPO = live
    said = f"went back to {target[:12]} after tests/live.sh failed at {commit[:12]}"
    if not _restored(live, commit, said, titles, output):
        _measure(live, commit, target, log)
    return True


def _measure(live, moved, restored, log):
    """Keep a completed automatic rollback beside the merge it reversed, if that can be kept."""
    try:    # runs are kept under the name of the checkout a link at ~/agentkit names
        history.rolled_back(live.resolve(), moved, restored, time.time(), log=log)
    except Exception as exc:    # a lost measurement must not undo or fail what was restored
        history.warn(f"could not keep the rollback: {exc}", log)


def _restored(live, moved, said, titles=(), output="", role=()):
    print(f"ak back: {said}")
    notify.page(f"back:{moved}", "ak", f"🔴 ak {said}", line=f"🔴 ak {said}", happened=True)
    if _home():    # a standby's next tick after takeover must not hand back its own timeout
        update.put_back_hand_back(moved, said, titles, output)
    code, output = versions.run([str(live / "install.sh"), *role], live, **update.PINS)
    if code:
        print(f"{output}\nak back: {live / 'install.sh'} exited {code}", file=sys.stderr)
        return 1
    (config.STATE / update.PENDING).unlink()
    return 0
