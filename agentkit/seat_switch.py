"""Switch a tmux client to the previous or next open seat in main-screen order.

Hides the repeatable prefix-arrow bindings (`Up`, `Down`) emitted into `orch.server_conf`, the
live open-seat list on ak's own server in `menu.rows` (`orch.numbered` + reconciled project
filings) order skipping closed and exited seats, wrap-around neighbor selection, and the
per-client-pid `if-shell` handoff (resolving the target to its `session_id` inside tmux, with
atomic target-alive and client-detach cleanup) that keeps `bind-key -r` repeatable for any valid
tmux session name without leaving stale server options or tmux error messages.
"""

import shlex
import sys

from . import config, guard, orch, versions
from .popup_swap import tmux_literal, tmux_word

# The owner, 21 Dec 2026: "I want some kind of easy key binding system to swtich between
# sessions. Right now I go in a session, I go to the menu, then select the next session." and
# "it should be ctrl b arrow up and down".
STEPS = (("Up", "prev", -1), ("Down", "next", 1))
DIRECTION = {name: step for _, name, step in STEPS}
TARGET_OPTION = "@ak_switch_"


def detach_cleanup():
    """`client-detached` hook job pruning any `@ak_switch_<pid>` whose client is no longer
    attached; `if-shell -b` so tmux waits for it on exit without blocking interactive detaches."""
    tmux = shlex.quote(guard.real("tmux"))
    body = (f'o=$({tmux} show-options -s 2>/dev/null '
            f'| sed -n "s/^\\({TARGET_OPTION}[0-9]*\\) .*/\\1/p"); '
            f'[ -z "$o" ] && exit 0; '
            f'live=$({tmux} list-clients -F "#{{client_pid}}" 2>/dev/null); '
            f'for k in $o; do '
            f'printf "%s\\n" "$live" | grep -qx "${{k#{TARGET_OPTION}}}" '
            f'|| {tmux} set-option -squ "$k"; done; true')
    return "if-shell -b " + tmux_word(orch.tmux_format_literal(body)) + " ''"


def bindings():
    """Repeatable prefix Up/Down bindings for `orch.server_conf`.

    Running `switch-client` from an external process resets tmux's key table to `root`, ending
    `bind-key -r` repeat mode after the first step.  Instead, `if-shell` queues each keypress on
    the client's own command queue, invokes the unlisted `seat-switch` entry (so seat names like
    `switch`, `-h`, or `--help` are never shadowed or treated as help flags), stages the target
    seat name in a per-client-pid option (`@ak_switch_<pid>`, isolated from any replacement
    client reusing the same terminal), and resolves it to its immutable `session_id` (`$N`, safe
    for session names containing braces or quotes) inside tmux's repeat context only if that
    session still exists with a live pane, unsetting the option in both branches.
    """
    ak = shlex.join([sys.executable, "-S", str(versions.live() / "bin" / "ak"), "seat-switch"])
    opt = f"{TARGET_OPTION}#{{client_pid}}"
    alive = "##{W:##{P:##{?##{pane_dead},,1}}}"
    exists = f"##{{?##{{S:##{{?##{{&&:##{{==:##{{session_name}},##{{{opt}}}}},{alive}}},1,}}}},1,0}}"
    sid = f"##{{S:##{{?##{{==:##{{session_name}},##{{{opt}}}}},\\##{{session_id}},}}}}"
    do_switch = f"switch-client -c ##{{q:client_name}} -t {sid} ; set-option -squ {opt}"
    middle = (f"if-shell -F '{exists}' "
              f"{{ run-shell -C {tmux_word(do_switch)} }} "
              f"{{ set-option -squ {opt} }}")
    switch = tmux_word("run-shell -C " + tmux_word(middle))
    return "".join(
        f"bind-key -r {key} if-shell "
        + tmux_word(f"{orch.tmux_text(ak)} {name} #{{q:session_name}} #{{q:client_name}} #{{client_pid}} >/dev/null 2>&1")
        + f" {switch}\n"
        for key, name, _ in STEPS)


def neighbor(ordered, current, step):
    """The previous (`step == -1`) or next (`step == 1`) open seat from `current` in `ordered`
    (`orch.numbered`), wrapping at the ends; None with fewer than two open seats or when
    `current` is not in `ordered`."""
    if sum(1 for seat in ordered if not seat.get("exited")) < 2:
        return None
    names = [seat["name"] for seat in ordered]
    if current not in names:
        return None
    pos = names.index(current)
    for offset in range(1, len(ordered)):
        candidate = ordered[(pos + step * offset) % len(ordered)]
        if not candidate.get("exited"):
            return candidate["name"]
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


def pick(direction, current, client, client_pid):
    """Stage the target seat in `@ak_switch_<client_pid>` on ak's own tmux server, then verify
    that `(client_pid, client)` is still attached (unsetting immediately if it already detached
    or was replaced on the same terminal)."""
    delta = DIRECTION.get(direction)
    if delta is None or not current or not client or not client_pid.isdigit():
        return None
    target = neighbor(_open_ordered(), current, delta)
    if not target or target == current:
        return None
    opt = f"{TARGET_OPTION}{client_pid}"
    rc, _ = orch.tmux_out("set-option", "-s", opt, tmux_literal(target))
    if rc != 0:
        return None
    rc, out = orch.tmux_out("list-clients", "-F", "#{client_pid}\t#{client_name}")
    if rc != 0 or f"{client_pid}\t{client}" not in out.splitlines():
        orch.tmux_out("set-option", "-squ", opt)
        return None
    return target


def main(argv):
    if len(argv) == 4 and pick(argv[0], argv[1], argv[2], argv[3]):
        return 0
    return 1
