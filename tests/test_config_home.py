"""The config lives in ~/.agentkit/config.toml, and opening the menu never pulls the repo.

Entirely offline, and nothing here touches the account's own ~/.agentkit: every case that
reads a config patches config.HOME at a throwaway directory first.  What is pinned is the
one file and the one fallback -- the home file when it is there, the checkout's shipped
config.default.toml when it is not, and the same home file max_runs() has always read, so an
install from before the models moved into it is not a broken config.  The last two cases
are about the way into a seat: install.sh copies once and overwrites nothing, and the menu's
own loop reads no version, so pressing a key for the menu can move no code anywhere.
"""

import inspect
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, orch, watch

SANDBOXED = ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE")

DEFAULT = REPO / "config.default.toml"

OWN = """max_runs = 7

[tiers]
A = ["only"]
B = ["only"]

[models.only]
harness = "claude"
model = "claude-opus-5"
effort = "xhigh"
provider = "anthropic"

[providers.anthropic]
mode = "subscription"
"""


class ConfigHome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".config-home-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "config.toml"
        patcher = patch.object(config, "HOME", self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        # AK_MAX_RUNS outranks the file, and a worker or a suite may export it: the file is under test
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("AK_MAX_RUNS", None)

    def test_load_reads_the_home_file(self):
        self.path.write_text(OWN)
        cfg = config.load()
        self.assertEqual(cfg["defaults"], {"orchestrator": "only", "workers": ["only"]})
        self.assertEqual(sorted(cfg["models"]), ["only"])
        self.assertEqual(config.model(cfg, "only")["model"], "claude-opus-5")
        # the same file, read by the same call it has always been read by
        self.assertEqual(config.max_runs(), 7)

    def test_load_falls_back_to_the_shipped_default_when_the_home_file_is_missing(self):
        self.assertFalse(self.path.exists())
        self.assertEqual(config.load(), tomllib.loads(DEFAULT.read_text()))
        # silently: a checkout nobody has installed from has nothing to fix
        self.assertEqual(config.max_runs(), config.RUN_DEFAULTS["max_runs"])

    def test_a_home_file_with_only_max_runs_still_loads_the_models(self):
        """What an install from before the config held the models leaves behind."""
        self.path.write_text("max_runs = 5\n")
        self.assertEqual(config.max_runs(), 5)
        self.assertEqual(config.load(), {**tomllib.loads(DEFAULT.read_text()), "max_runs": 5})

    def test_a_home_file_without_models_keeps_all_it_holds_through_a_save(self):
        self.path.write_text('max_runs = 7\ncustom_flag = true\nwithin = 3\n[custom_table]\nkept = 1\n')
        cfg = config.load()
        cfg["pace_margin"] = 4          # an edit on the `c` screen
        config.save(cfg)
        saved = tomllib.loads(self.path.read_text())
        self.assertEqual((saved["max_runs"], saved["custom_flag"], saved["within"],
                          saved["custom_table"], saved["pace_margin"]),
                         (7, True, 3, {"kept": 1}, 4))
        self.assertEqual(saved["models"], tomllib.loads(DEFAULT.read_text())["models"])

    def test_a_bad_setting_in_a_home_file_without_models_is_refused_naming_that_file(self):
        for text in ("money = 3\n", '[money]\ncurrency = "JPY"\n'):
            self.path.write_text(text)
            with self.assertRaises(config.Error) as raised:
                config.load()
            self.assertTrue(str(raised.exception).startswith(f"{self.path}: "), raised.exception)

    def test_leftover_companies_and_models_off_keys_are_ignored_on_load(self):
        for text in ('companies = ["Acme"]\nmodels_off = ["acme-pro-5"]\n',
                     "companies = 3\nmodels_off = ['acme-pro-5', 3]\n"):
            self.path.write_text(text)
            cfg = config.load()
            self.assertEqual(cfg["models"], tomllib.loads(DEFAULT.read_text())["models"])

    def test_a_home_file_that_configures_models_badly_is_still_an_error(self):
        """The fallback is for a file that configures no models, never for a broken one."""
        self.path.write_text('max_runs = 5\n[models.only]\nharness = "claude"\n')
        with self.assertRaises(config.Error) as raised:
            config.load()
        self.assertIn(str(self.path), str(raised.exception))
        self.assertIn("[providers]", str(raised.exception))

    def test_the_shipped_default_parses_and_names_every_model_it_offers_and_defaults_to(self):
        cfg = tomllib.loads(DEFAULT.read_text())
        # every model in the file is offered both ways, so every one of them has to be whole
        for names in (list(cfg["models"]), [cfg["defaults"]["orchestrator"]],
                      cfg["defaults"]["workers"]):
            self.assertTrue(names)
            for name in names:
                entry = config.model(cfg, name)
                for field in ("harness", "model", "effort", "provider"):
                    self.assertTrue(entry[field], (name, field))
                self.assertIn(entry["provider"], cfg["providers"])

    def test_install_copies_the_default_once_and_never_overwrites_it(self):
        text = (REPO / "install.sh").read_text()
        self.assertIn('if [ ! -e "$AK/config.toml" ]; then', text)
        self.assertIn('cp -- "$REPO/config.default.toml" "$AK/config.toml"', text)
        # the guard is the only place that names the path at all: nothing outside it writes
        guard = 'if [ ! -e "$AK/config.toml" ]; then'
        block = text.split(guard, 1)[1].split("\nfi\n", 1)[0]
        self.assertEqual(text.count("$AK/config.toml"), 1 + block.count("$AK/config.toml"))
        self.assertEqual(text.count("config.default.toml"), block.count("config.default.toml"))

    def test_the_menu_loop_reads_no_version_and_schedules_no_collection(self):
        for source in (inspect.getsource(menu.loop), inspect.getsource(orch.main)):
            self.assertNotIn("installed(", source)
            self.assertNotIn("pull", source)
            self.assertNotIn("schedule_gc(", source)
        # collection did not go away with it: the watch tick is where it is scheduled now
        self.assertIn("schedule_gc", inspect.getsource(watch.local_passes))
        for module in (orch, menu):
            text = Path(module.__file__).read_text()
            # what they say about pull requests aside, no word of pulling code
            self.assertNotRegex(text, r"pull(?!\s+request)", module.__name__)
            self.assertNotIn("orch.refresh", text, module.__name__)
        # no screen asks git what build this is but `c`, once a visit
        self.assertEqual([path.name for path in (REPO / "agentkit").rglob("*.py")
                          if "installed(" in path.read_text()], [])
        self.assertIn("agentkit_version()", inspect.getsource(menu.show_config))


if __name__ == "__main__":
    unittest.main()
