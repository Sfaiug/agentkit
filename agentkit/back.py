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

import contextlib
import importlib
import os
import pkgutil
import sys
import time

import agentkit
from . import config, history, machines, notify, orch, terminal, update, versions, watch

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
        code, now = versions.git(live, "rev-parse", "--verify", "HEAD")
        error, back = versions.git(kept, "rev-parse", "--verify", "HEAD")
        if code or error:
            print(f"ak back: {now if code else back}", file=sys.stderr)
            return 1
        moved = update.restoring()
        code, base = versions.git(live, "merge-base", now, back)
        if code or base not in (now, back):
            print(f"ak back: cannot tell which of {now[:12]} and {back[:12]} is older", file=sys.stderr)
            return 1
        if base == now and now != back:
            # Older keepers swapped with the link's own folder, leaving the failed commit there.
            if back not in (update._failed(strict=True) or ()):
                print(f"ak back: cannot confirm {back[:12]} was put back", file=sys.stderr)
                return 1
            moved, back = back, now
        if moved:
            if now not in (moved, back):
                print("ak back: the install changed during the put-back", file=sys.stderr)
                return 1
            why = ""
        else:
            if wait and time.time() - os.lstat(link).st_mtime < wait:
                return 0
            if now == back:
                print("ak back: already at the kept version", file=sys.stderr)
                return 1
            moved = now
            failed, said = versions.git(live, "update-ref", update.FAILED + moved, moved)
            if failed:
                print(f"ak back: {moved[:12]} could not be marked failed: {said}", file=sys.stderr)
                return 1
        # The tick that follows even a killed keeper may neither make the move final nor
        # install a later merge. Keep the keeper runnable by swapping in a fresh checkout.
        orch.replace_file(config.STATE / update.PENDING, moved.encode())
    if now == moved:
        if not update.code_moved():
            # A manual put-back can swap out this process's own code. Load it all first.
            for module in pkgutil.walk_packages(agentkit.__path__, "agentkit."):
                importlib.import_module(module.name)
        if error := versions.switch(live, back, rollback=True):
            print(f"ak back: {error}", file=sys.stderr)
            return 1
    else:
        versions.tidy(live)    # repair the worktree records a cut after the exchange left crossed
    return _restored(live, moved, f"went back from {moved[:12]} to {back[:12]}{why}")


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
    said = f"went back to {target[:12]} after tests/live.sh failed at {commit[:12]}"
    if not _restored(live, commit, said, titles, output):
        try:    # runs are kept under the name of the checkout a link at ~/agentkit names
            history.rolled_back(live.resolve(), commit, target, time.time(), log=log)
        except Exception as exc:    # a lost measurement must not prevent the caller's hand-back
            with contextlib.suppress(Exception):    # nor must saying so, as where its reader left
                log(f"WARN ak back: could not keep the rollback: {exc}")
    return True


def _restored(live, moved, said, titles=(), output=""):
    # its version is at ~/agentkit now: the adapters every child's environment is made from
    config.REPO = live
    pending = config.STATE / update.PENDING     # each tick runs install.sh until it passes
    print(f"ak back: {said}")
    notify.page(f"back:{moved}", "ak", f"🔴 ak {said}", line=f"🔴 ak {said}", happened=True)
    if not config.server_alias():   # a client has no seat to fix it, nor a tick to tell one
        update.put_back_hand_back(moved, said, titles, output)
    versions.keep_link().unlink(missing_ok=True)
    code, output = versions.run([str(live / "install.sh")], live, **update.PINS)
    if code:
        pending.write_bytes(b"")    # an ordinary install retry: a later merge can fix it
        print(f"{output}\nak back: {live / 'install.sh'} exited {code}", file=sys.stderr)
        return 1
    pending.unlink()
    return 0
