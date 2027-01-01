"""A model's list holds its own catalog's efforts, as drawn on `c`. Offline."""

from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, terminal
import test_config_editor

DEEPSEEK, WONDER = "opencode/deepseek-v4.1-flash-free", "muse-wonder-1.0"
CONFIG = f"""[defaults]
orchestrator = "deepseek"
workers = ["deepseek"]

[models.deepseek]
harness = "opencode"
model = "{DEEPSEEK}"
effort = "low"
provider = "opencode"

[models.wonder]
harness = "muse"
model = "{WONDER}"
effort = "max"
provider = "meta"

[providers.opencode]
mode = "payg"
[providers.meta]
mode = "subscription"
"""
# OpenCode's own listing, in hand: the free DeepSeek with no efforts said
LISTING = [{"id": DEEPSEEK, "label": "DeepSeek V4.1 Flash Free", "efforts": []}]


class OneList(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="effort-one-list-"))
        self.addCleanup(shutil.rmtree, home)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(home), "NO_COLOR": "1", "LANG": "C", "LC_ALL": "C"}))
        os.environ.pop(config.ADAPTER_DIR_ENV, None)
        stack.enter_context(patch.object(config, "HOME", home))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, home / name.lower()))
        stack.enter_context(patch.object(config, "_ask", lambda *_: None))
        stack.enter_context(patch.object(terminal, "width", return_value=100))
        config.ensure_dirs()
        for harness, listed in (("opencode", LISTING),
                                ("muse", [{"id": WONDER, "label": WONDER, "efforts": []}])):
            with patch.object(config, "_listed", return_value=listed):
                config._keep(config._kept(harness), harness, config.DEFAULT_ACCOUNT)
        (home / config.CONFIG_NAME).write_text(CONFIG)
        self.cfg = config.load()

    def shown(self, name):
        lines, _places = menu.config_body(self.cfg, selected={
            "orchestrator": name, "workers": [name], "reviewers": [name]})
        line = next(line for line in (terminal.ANSI.sub("", line) for line in lines)
                    if line.lstrip().startswith(config.model_name(self.cfg, name) + " "))
        return line.split()[-1]

    def step(self, name, step=1):
        other = "wonder" if name == "deepseek" else "deepseek"
        config.save(self.cfg, {"orchestrator": other, "workers": [other],
                               "continue_with": {"orchestrator": [name]}})
        to = ("down", "down") if name == "wonder" else ()
        with patch.object(menu.update, "agentkit_version", return_value="test"):
            test_config_editor.Editor.drive(*to, "right", "space", "down" if step > 0 else "up", "space", "esc")
        self.cfg = config.load()
        return self.cfg["models"][name]["effort"]

    def test_deepseek_counts_and_walks_its_catalog_row(self):
        self.assertEqual(self.shown("deepseek"), "low")
        self.assertEqual(self.step("deepseek"), "high")
        self.assertEqual(self.shown("deepseek"), "high")
        self.assertEqual(self.step("deepseek"), "max")
        self.assertEqual(self.shown("deepseek"), "max")
        self.assertEqual(self.step("deepseek"), "max")      # its last: no `ultra` past it
        self.assertEqual(config.load()["models"]["deepseek"]["effort"], "max")

    def test_wonder_steps_no_further_than_max(self):
        self.assertEqual(self.shown("wonder"), "max")
        self.assertEqual(self.step("wonder"), "max")
        self.assertEqual(self.step("wonder", -1), "xhigh")


if __name__ == "__main__":
    unittest.main()
