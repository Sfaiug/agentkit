"""`ak back [--when-broken]`: the last move of ~/agentkit put back, by the version it replaced.

A move links that version's bin/ak at `versions.keep_link` until the move is final (`versions`),
and while the link is there the cron line runs it with --when-broken before each tick on a home,
or each pass on a standby, which puts the move back once `WAIT` has passed from the link's time:
the move gives it, and the tick or pass that made the move sets it to its own end.  `ak back`
puts it back at once, and so does the move itself where the version it put live reads the home
as broken and the one it replaced does not, or on a client where the program it put live does
not start (`update.update_agentkit`).  The commit put back first gets a ref under
`update.FAILED`, so no move goes to it again; once it is back the owner is paged, and on a home a
seat is handed it to fix (`update.put_back_hand_back`), whose merge every move then waits for.
Every later step reads and runs from the version put back at ~/agentkit.
"""

import fcntl
import importlib
import os
import pkgutil
import sys
import time

import agentkit
from . import config, notify, terminal, update, versions, watch

WAIT = 2 * watch.TICK_HUNG      # where ak pages that ticks stopped ending: 36 min ones were healthy


def main(argv):
    if argv not in ([], ["--when-broken"]):
        raise config.Error("usage: ak back [--when-broken]")
    config.ensure_dirs()
    with (config.TMP / update.MOVING).open("a") as lock:
        try:
            # never waited for: the tick after the keeper in the cron line waits for that move
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("ak back: ak is moving now; nothing is put back", file=sys.stderr)
            return 1
        if not argv:
            return put_back(" by hand")
        within, alias = terminal.format_age(WAIT), config.server_alias()
        return put_back(f": its install.sh has not passed within {within}"
                        if (config.STATE / update.PENDING).exists()
                        else f": no pass of it copied {alias} within {within}" if alias
                        else f": no tick of it completed within {within}", WAIT)


def put_back(why, wait=0):
    """The last move of ~/agentkit put back once `wait` has passed from the link's time, said and
    paged with `why`; the exit code.  Its caller holds `update.MOVING`."""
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
    return _restored(live, moved, f"went back from {moved[:12]} to {back[:12]}{why}", kept=kept)


def regression(commit, target, titles, output, log):
    """A check can outlast several moves. Restore the last pass, even after final()."""
    live = update.agentkit_dir()
    with (config.TMP / update.MOVING).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (update.left_as_is() or update.upgrading() or update._published() != target
                or update._git("merge-base", "--is-ancestor", commit, "HEAD")[0]
                or update._git("merge-base", "--is-ancestor", target, commit)[0]):
            return
        if versions.git(live, "update-ref", update.FAILED + commit, commit)[0]:
            log(f"WARN ak back: could not mark {commit[:12]} failed")
            return
        if why := update.switch(live, target, rollback=True):
            log(f"WARN ak back: {why}")
            return
        said = f"went back to {target[:12]} after tests/live.sh failed at {commit[:12]}"
        _restored(live, commit, said, titles, output)
        return True


def _restored(live, moved, said, titles=(), output="", kept=None):
    # its version is at ~/agentkit now: the adapters every child's environment is made from
    config.REPO = live
    pending = config.STATE / update.PENDING     # each tick runs install.sh until it passes
    pending.touch()
    if kept:
        versions.repair(live, kept)
    print(f"ak back: {said}")
    notify.page(f"back:{moved}", "ak", f"🔴 ak {said}", line=f"🔴 ak {said}", happened=True)
    if not config.server_alias():   # a client has no seat to fix it, nor a tick to tell one
        update.put_back_hand_back(moved, said, titles, output)
    code, output = versions.run([str(live / "install.sh")], live, **update.PINS)
    if code:
        print(f"{output}\nak back: {live / 'install.sh'} exited {code}", file=sys.stderr)
        return 1
    pending.unlink()
    return 0
