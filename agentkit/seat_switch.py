"""Switch a tmux client to the previous or next open seat in main-screen order.

Hides the repeatable prefix-arrow bindings (`Up`, `Down`) emitted into `orch.server_conf`, the
live open-seat list on ak's own server in `menu.rows` (`orch.numbered` + reconciled project
filings) order skipping closed and exited seats, wrap-around neighbor selection, and the
per-client-pid `if-shell` handoff by immutable `session_id` (with atomic target-alive and
client-detach cleanup) that keeps `bind-key -r` repeatable for any valid tmux session name,
including renames or leading spaces, without leaving stale server options or tmux errors.
"""

import shlex
import sys

from . import config, orch, versions
from .popup_swap import tmux_word

# The owner, 21 Dec 2026: "I want some kind of easy key binding system to swtich between
# sessions. Right now I go in a session, I go to the menu, then select the next session." and
# "it should be ctrl b arrow up and down".
STEPS = (("Up", "prev", -1), ("Down", "next", 1))
DIRECTION = {name: step for _, name, step in STEPS}
TARGET_OPTION = "@ak_switch_"


def _entry(*args):
    return shlex.join([sys.executable, "-S", str(versions.live() / "bin" / "ak"), "seat-switch", *args])


def detach_cleanup():
    """`client-detached` hook job pruning any `@ak_switch_<pid>` whose client is no longer
    attached; `if-shell -b` so tmux waits for it on exit without blocking interactive detaches."""
    return "if-shell -b " + tmux_word(orch.tmux_format_literal(f"{_entry('prune')} >/dev/null 2>&1; true")) + " ''"


def bindings():
    """Repeatable prefix Up/Down bindings for `orch.server_conf`, then the hint naming them on
    every seat's bar (`statusbar.moves`).

    Running `switch-client` from an external process resets tmux's key table to `root`, ending
    `bind-key -r` repeat mode after the first step.  Instead, `if-shell` queues each keypress on
    the client's own command queue, invokes the unlisted `seat-switch` entry (so seat names like
    `switch`, `-h`, or `--help` are never shadowed or treated as help flags), identifies both
    current and target seats by immutable `session_id` (`$N`, immune to renames, braces, quotes,
    and leading spaces), stages the target ID in `@ak_switch_<client_pid>` (isolated from any
    replacement client reusing the same terminal), and runs `switch-client -c` inside tmux's
    repeat context only if that session still exists with a live pane, unsetting in both branches.
    """
    ak = _entry()
    opt = f"{TARGET_OPTION}#{{client_pid}}"
    alive = "##{W:##{P:##{?##{pane_dead},,1}}}"
    exists = f"##{{?##{{S:##{{?##{{&&:##{{==:##{{session_id}},##{{{opt}}}}},{alive}}},1,}}}},1,0}}"
    do_switch = f"switch-client -c ##{{q:client_name}} -t ##{{q:{opt}}} ; set-option -squ {opt}"
    middle = (f"if-shell -F '{exists}' "
              f"{{ run-shell -C {tmux_word(do_switch)} }} "
              f"{{ set-option -squ {opt} }}")
    switch = tmux_word("run-shell -C " + tmux_word(middle))
    from . import statusbar   # here, not at the top: a keypress never needs it
    return "".join(
        f"bind-key -r {key} if-shell "
        + tmux_word(f"{orch.tmux_text(ak)} {name} #{{q:session_id}} #{{q:client_name}} #{{client_pid}} >/dev/null 2>&1")
        + f" {switch}\n"
        for key, name, _ in STEPS) + "".join(
        f"set -g {option} {tmux_word(hint)}\n" for option, hint in statusbar.moves().items())


def neighbor(ordered, current_id, step):
    """The previous (`step == -1`) or next (`step == 1`) open seat dict from `current_id` in
    `ordered` (`orch.numbered`), wrapping at the ends; None with fewer than two open seats or
    when `current_id` is not in `ordered`."""
    if sum(1 for seat in ordered if not seat.get("exited")) < 2:
        return None
    ids = [seat.get("id") for seat in ordered]
    if current_id not in ids:
        return None
    pos = ids.index(current_id)
    for offset in range(1, len(ordered)):
        candidate = ordered[(pos + step * offset) % len(ordered)]
        if not candidate.get("exited"):
            return candidate
    return None


def _open_ordered():
    """Seats on ak's own tmux server in `menu.rows` (`orch.numbered`) order, reconciling older
    or unfiled records against runs the same way `orch.listing` and `menu.rows` do."""
    ours = orch.server_sessions(None, False, False)
    if sum(1 for seat in ours if not seat.get("exited")) < 2:
        return []
    kept = config.session_records()
    if any(seat["name"] in kept and "repo" not in kept[seat["name"]] for seat in ours):
        orch.session_projects(kept)
    for seat in ours:
        seat["repo"] = (kept.get(seat["name"]) or {}).get("repo")
    ordered = orch.numbered(ours, kept)
    if any(not seat.get("repo") for seat in ordered):
        from . import menu   # here, not at the top: menu imports orch
        runs = [state for _, state in menu.run_records(rest_may_lag=True)]
        orch.file_projectless(ordered, runs)
    return ordered


def prune():
    """Unset any staged `@ak_switch_<pid>` option whose client is no longer attached."""
    rc, out = orch.tmux_out("show-options", "-s")
    if rc != 0:
        return
    staged = [opt for line in out.splitlines()
              if (opt := line.split(" ", 1)[0]).startswith(TARGET_OPTION)
              and opt[len(TARGET_OPTION):].isdigit()]
    if not staged:
        return
    rc, clients = orch.tmux_out("list-clients", "-F", "#{client_pid}")
    if rc != 0:
        return
    live = set(clients.splitlines())
    for opt in staged:
        if opt[len(TARGET_OPTION):] not in live:
            orch.tmux_out("set-option", "-squ", opt)


def pick(direction, current_id, client, client_pid):
    """Stage the target seat's `session_id` in `@ak_switch_<client_pid>` on ak's own tmux server,
    verifying in the same tmux call that `(client_pid, client)` is still attached (and unsetting
    immediately if it already detached or was replaced on the same terminal)."""
    delta = DIRECTION.get(direction)
    if delta is None or not current_id or not client or not client_pid.isdigit():
        return None
    target = neighbor(_open_ordered(), current_id, delta)
    if not target or not (sid := target.get("id")) or sid == current_id:
        return None
    opt = f"{TARGET_OPTION}{client_pid}"
    rc, out = orch.tmux_out("set-option", "-s", opt, sid, ";",
                            "list-clients", "-F", "#{client_pid}\t#{client_name}")
    if rc != 0:
        return None
    if f"{client_pid}\t{client}" not in out.splitlines():
        orch.tmux_out("set-option", "-squ", opt)
        return None
    return sid


def main(argv):
    if argv == ["prune"]:
        prune()
        return 0
    if len(argv) == 4 and pick(argv[0], argv[1], argv[2], argv[3]):
        return 0
    return 1
