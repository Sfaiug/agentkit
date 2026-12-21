"""Switch a tmux client to the previous or next open seat in main-screen order.

Hides the repeatable prefix-arrow bindings (`Up`, `Down`) emitted into `orch.server_conf`, the
live open-seat list on ak's own server in `orch.numbered` order (skipping closed and exited
seats), wrap-around neighbor selection, and the per-client `if-shell` handoff that lets tmux
run `switch-client -c` inside its own repeat context so `Ctrl-b Up Up` stays repeatable.
"""

import shlex
import sys

from . import config, orch, versions
from .popup_swap import tmux_literal, tmux_word

# The owner, 21 Dec 2026: "I want some kind of easy key binding system to swtich between
# sessions. Right now I go in a session, I go to the menu, then select the next session." and
# "it should be ctrl b arrow up and down".
STEPS = (("Up", "prev", -1), ("Down", "next", 1))
DIRECTION = {name: step for _, name, step in STEPS}
TARGET_OPTION = "@ak_switch_"


def bindings():
    """Repeatable prefix Up/Down bindings for `orch.server_conf`.

    Running `switch-client` from an external process resets tmux's key table to `root`, ending
    `bind-key -r` repeat mode after the first step.  Instead, `if-shell` queues each keypress on
    the client's own command queue, asks `ak orch switch` for the target (stored in a per-client
    server option, exiting 1 for no-op), and runs `switch-client -c` inside tmux's repeat context
    so rapid and paused `Ctrl-b Up Up` repeats both step twice without leaking keys to a pane.
    """
    ak = shlex.join([sys.executable, "-S", str(versions.live() / "bin" / "ak"), "orch", "switch"])
    inner = (f"switch-client -c ##{{q:client_name}} -t =##{{q:{TARGET_OPTION}#{{client_pid}}}} ; "
             f"set-option -su {TARGET_OPTION}#{{client_pid}}")
    switch = tmux_word("run-shell -C " + tmux_word("run-shell -C " + tmux_word(inner)))
    return "".join(
        f"bind-key -r {key} if-shell "
        + tmux_word(f"{orch.tmux_text(ak)} {name} #{{q:session_name}} #{{client_pid}} >/dev/null 2>&1")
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


def pick(direction, current, client_pid):
    """Record the next/previous open seat for `client_pid` from `current` on ak's own tmux
    server, returning that seat name or None when nothing should switch."""
    delta = DIRECTION.get(direction)
    if delta is None or not current or not client_pid.isdigit():
        return None
    ours = orch.server_sessions(None, False, False)
    if sum(1 for seat in ours if not seat.get("exited")) < 2:
        return None
    kept = config.session_records()
    for seat in ours:
        seat["repo"] = (kept.get(seat["name"]) or {}).get("repo")
    target = neighbor(orch.numbered(ours, kept), current, delta)
    if not target or target == current:
        return None
    rc, _ = orch.tmux_out("set-option", "-s", f"{TARGET_OPTION}{client_pid}",
                          tmux_literal(target))
    return target if rc == 0 else None


def main(argv):
    if len(argv) == 3 and pick(argv[0], argv[1], argv[2]):
        return 0
    return 1
