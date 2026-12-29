"""Ctrl-b Up and Ctrl-b Down, and a click on `↑` and `↓` of a bar: the client to the
seat above or below its own on the main screen.

Known here alone: the option of ak's own tmux server that holds the main screen's order, and how
tmux picks a seat from it.  It does so itself, so a press starts no process and waits for none.
`keep` writes the order as a client comes or goes (`orch.hook_options`) and at each tick: a seat
opened or filed elsewhere since is missing from it or in its old place until then.  Which seats are
still open tmux knows as the key is pressed.
"""

from . import orch

ORDER = "@ak_order"     # `<3><12><7>`, the seats' session ids, and the same again for the wrap
_ID = "#{s/^.//:session_id}"        # without its `$`, which would end a pattern
_OPEN = "#{W:#{P:#{?pane_dead,,1}}}"        # one whose harness exited holds a dead pane alone
# `<3>` becomes `[3]` for the client's own seat and each open one, of which the nearest is taken
_MARK = f"s/<({_ID}#{{S:#{{?{_OPEN},|{_ID},}}}})>/[\\1]/"
# The owner, 21 Dec 2026: "I want some kind of easy key binding system to swtich between
# sessions. Right now I go in a session, I go to the menu, then select the next session." and
# "it should be ctrl b arrow up and down".
_NEAREST = {"Up": rf"s/^.*\[([0-9]+)\][^[]*\[{_ID}\].*$/\1/",
            "Down": rf"s/^.*\[{_ID}\][^[]*\[([0-9]+)\].*$/\1/"}


def steps():
    """{key: the tmux command that takes the client that way}, for the key and for a click on its
    arrow.  In a session the order lacks it does nothing."""
    found = {}
    for key, nearest in _NEAREST.items():
        switch = f"switch-client -c #{{q:client_name}} -t '$#{{{_MARK};{nearest}:{ORDER}}}'"
        found[key] = (f"if-shell -F '#{{m:*<{_ID}>*,#{{{ORDER}}}}}' "
                      + orch.tmux_word("run-shell -C " + orch.tmux_word(switch)))
    return found


def bindings():
    """The two keys for `orch.server_conf`.  The switch is the binding's own command: one sent by
    another process ends the repeat by the arrow alone (`-r`)."""
    return "".join(f"bind-key -r {key} {step}\n" for key, step in steps().items())


def keep():
    """Write the order (`orch.listing`) to ak's own server; one that is not up gets nothing."""
    ids = "".join(f"<{seat['id'][1:]}>" for seat in orch.listing(reconcile=False)
                  if seat.get("id") and not seat["legacy"])
    orch.tmux_out("set-option", "-s", ORDER, ids * 2)
