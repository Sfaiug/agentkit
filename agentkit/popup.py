"""The terminal of a box over one tmux client: a seat's models over it (`menu.box`).

Hides that tmux wants a popup's size before it opens it, and gives its terminal to the command it
runs.  The command here only says which terminal that is and stays while this process does
(STANDS), which takes it for its own: so what worked out the size draws there too, and the box
opens filled, in one start of ak.
"""

import os
import subprocess
import tempfile
import time
from contextlib import contextmanager, suppress

from . import orch

STANDS = 'tty >"$0"; while kill -0 "$1"; do sleep 1; done 2>/dev/null'


@contextmanager
def over(name, client, wide, high, border):
    """stdin and stdout on the terminal of a box over the tmux client on the terminal `client`,
    right above its bar, till the block ends.  Where tmux opens none, that client gone or no longer
    in seat `name`, or another box over it, they stay as they were, which is no terminal.

    tmux leaves a box where it stood as its client changes size, over the bar or away from it, so
    a hook that stands as long as this box does closes it then, and no other: braces, as a box
    tmux refuses ends the commands beside it, and the hook would stay."""
    hook, resized = f"client-resized[{os.getpid()}]", f"#{{==:#{{hook_client}},{client}}}"
    with tempfile.NamedTemporaryFile() as told:
        opens = " ".join(map(orch.tmux_word, (
            "display-popup", "-E", *([] if border else ["-B"]), "-c", client,
            "-y", "S", "-w", str(wide), "-h", str(high),
            "/bin/sh", "-c", STANDS, told.name, str(os.getpid()))))
        box = subprocess.Popen(orch.tmux_argv(
            orch.socket_name(), "if-shell", "-F", "-t", f"={name}:",
            f"#{{m/r:(^|#,){client}(#,|$),#{{session_attached_list}}}}",
            f"""set-hook -g {hook} 'if-shell -F "{resized}" "display-popup -C -c {client}"' ; """
            f"if-shell -F 1 {{ {opens} }} ; set-hook -gu {hook}"),
            stdin=subprocess.DEVNULL, env=orch.tmux_env())
        name = b""
        while not name.endswith(b"\n") and box.poll() is None:
            time.sleep(0.005)
            name += told.read()
    with suppress(OSError):
        os.dup2(os.open(name.strip(), os.O_RDWR | os.O_NOCTTY), 0)
        os.dup2(0, 1)
    yield
    if box.poll() is None:
        orch.tmux_out("display-popup", "-C", "-c", client)
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)    # that terminal is gone, and what it never took
