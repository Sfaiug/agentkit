"""`stop` on the main screen stops its seat behind the menu, which goes on before the stop ends and
says a refusal in a notice.

Each test runs the real menu loop on a pty of its own through tests/test_close_and_info.py's
`Menu`, the stop a process of its own that waits while the test holds it; nothing here stops a
real seat, and the only processes signalled are the test's own children.
"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, menu as ak_menu, orch
from test_close_and_info import INHERITED, Menu


class StopBehindTheRow(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.hold = Path(held.name) / "hold"    # the stop waits until this is gone

    def test_the_menu_goes_on_before_the_stop_ends_and_says_its_refusal(self):
        for refuse, said in (False, "<stopped omega>"), (True, "stop: omega refused"):
            with self.subTest(refuse=refuse):
                self.hold.touch()
                menu = Menu(self, {"omega": "done", "alpha": "working"}, hold=self.hold,
                            refuse=refuse)
                menu.frame()
                menu.stop()
                menu.frame(lambda lines: "alpha" in menu.highlighted(lines))    # on to the next
                self.assertNotIn(said, menu.text())
                self.hold.unlink()
                menu.saw(said)

    def test_the_stop_process_leaves_its_refusal_as_a_notice(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = {key: value for key, value in os.environ.items() if key not in INHERITED}
        env.update({"HOME": home.name, "AGENTKIT_SESSION": "acme",
                    "AGENTKIT_TMUX_SOCKET": "agentkit-test"})
        subprocess.run(ak_menu.teardown("fix-api", False), cwd=REPO, env=env, timeout=60,
                       check=True)
        with patch.object(config, "STATE", Path(home.name) / ".agentkit" / "state"):
            self.assertEqual(orch.job_notices(),
                             ["stop: owned by seat fix-api; a seat stops only its own runs"])

    def test_a_manifest_the_stop_cannot_read_is_its_refusal(self):
        for number, manifest in enumerate(("not = toml =\n", "[launch]\nseat_env = 1\n")):
            adapters = self.hold.parent / f"adapters-{number}"
            adapters.mkdir()
            (adapters / "acme.toml").write_text(manifest)
            with self.subTest(manifest=manifest), \
                    patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}), \
                    patch.object(ak_menu, "pause") as paused, \
                    patch.object(ak_menu.subprocess, "Popen") as launched:
                ak_menu.stop_behind("fix-api", False)
                launched.assert_not_called()
                [(said,)] = [call.args for call in paused.call_args_list]
                self.assertTrue(said.startswith("stop: ") and "acme" in said, said)

    def test_a_menu_collecting_while_a_notice_is_left_loses_none(self):
        state = Path(tempfile.mkdtemp(dir=self.hold.parent))
        collected, real_open = [], open

        def collect_once_opened(path, mode="r", *args, **kwargs):
            stream = real_open(path, mode, *args, **kwargs)
            if mode == "a":
                collected.extend(orch.job_notices())    # before its line is written
            return stream
        with patch.object(config, "STATE", state), patch.object(config, "ensure_dirs"), \
                patch("builtins.open", collect_once_opened):
            orch.leave_notice("stop: acme refused")
            collected.extend(orch.job_notices())
        self.assertEqual(collected, ["stop: acme refused"])


if __name__ == "__main__":
    unittest.main()
