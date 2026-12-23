"""`ak browser` refuses a word or an argument it does not take, and `mcp-register` points the
harnesses at the shared browser and the desktop by editing only their own configs, once.

A model reaches for `ak browser` with the wrong word or a stray argument; that must stop before
anything starts, a service, an install or a login.  Registration writes into files Claude Code,
Codex and their owner also write, so it adds its two servers and keeps every other key, says
which harnesses it could not register, and on a second run changes nothing.  Black-box: the
program `AK_BIN` names runs from outside through tests/fixtures/akbin.py.
"""

import json
import shlex
import sys
from pathlib import Path
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REFUSE, REFUSED, Home

USAGE = "usage: ak browser <status|login|mcp-register|install>"
MCP_URL = "http://localhost:8931/mcp"
BEGIN = "# --- agentkit browser bridge: managed by `ak browser mcp-register` ---"
END = "# --- end agentkit browser bridge ---"
UNREGISTERED = "not registered, their plugins write no MCP entry: "
HAND_WRITTEN = '# chosen by hand\nmodel = "beta"\n\n[mcp_servers.acme]\ncommand = "acme-mcp"\n'
ACME = {"type": "stdio", "command": "acme-mcp"}
# as agy writes it: a server its owner added, and the browser they turned off
AGY = {"acme": {"disabled": False, "serverUrl": "http://localhost:1/mcp"},
       "browser": {"disabled": True, "serverUrl": "http://localhost:2/mcp"}}


class Refusals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        cls.home.fake("sudo", REFUSE.format(python=shlex.quote(sys.executable), name="sudo",
                                            log=shlex.quote(str(cls.home.log("sudo")))))

    def assertNothingStarted(self):
        for tool in (*REFUSED, "sudo"):
            self.assertEqual(self.home.calls(tool), [], tool)

    def test_browser_alone_prints_its_help_and_exits_2(self):
        done = self.home.ak("browser")
        self.assertEqual(done.code, 2, done.err)
        self.assertIn(USAGE, done.out.splitlines())
        self.assertEqual(done.out, self.home.ak("browser", "-h").out)
        self.assertNothingStarted()

    def test_an_unknown_sub_verb_names_the_four_it_takes(self):
        done = self.home.ak("browser", "bogus")
        self.assertEqual(done.code, 2, done.out)
        self.assertEqual(done.err, "ak browser: unknown command 'bogus'; expected one of "
                                   "status, login, mcp-register, install\n")
        self.assertNothingStarted()

    def test_each_sub_verb_refuses_an_argument_before_doing_anything(self):
        for sub in ("status", "login", "mcp-register", "install"):
            for extra in (["extra"], ["acme", "beta"]):
                with self.subTest(sub=sub, extra=extra):
                    done = self.home.ak("browser", sub, *extra)
                    self.assertEqual(done.code, 2, done.out)
                    self.assertEqual(done.err, f"ak browser: ak browser {sub} takes no "
                                               f"arguments; got {' '.join(extra)}\n")
        self.assertFalse((self.home.path / ".claude.json").exists())
        self.assertFalse((self.home.path / ".codex").exists())
        self.assertNothingStarted()


class Register(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        cls.claude = home.write(".claude.json", {"other": 1, "mcpServers": {"acme": ACME}})
        cls.codex = home.write(".codex/config.toml", HAND_WRITTEN)
        cls.agy = home.write(".gemini/config/mcp_config.json", {"mcpServers": AGY})
        cls.first = home.ak("browser", "mcp-register")
        cls.after_first = cls.claude.read_bytes(), cls.codex.read_bytes(), cls.agy.read_bytes()
        cls.second = home.ak("browser", "mcp-register")

    def test_claude_gets_both_servers_beside_the_keys_it_had(self):
        self.assertEqual(self.first.code, 0, self.first.err)
        data = json.loads(self.after_first[0])
        self.assertEqual(data["other"], 1)
        servers = data["mcpServers"]
        self.assertEqual(servers["acme"], ACME)
        self.assertEqual(servers["browser"], {"type": "http", "url": MCP_URL})
        desktop = servers["desktop"]
        self.assertEqual(desktop["type"], "stdio")
        self.assertTrue(desktop["args"][0].endswith("tools/desktop-mcp.py"), desktop)
        xauthority = str(self.home.path / ".local/share/browser-bridge/Xauthority")
        self.assertEqual(desktop["env"], {"DISPLAY": ":99", "XAUTHORITY": xauthority})

    def test_codex_gets_one_marked_block_after_what_was_written_by_hand(self):
        text = self.after_first[1].decode()
        self.assertTrue(text.startswith(HAND_WRITTEN), text)
        lines = text.splitlines()
        self.assertEqual(lines.count(BEGIN), 1, text)
        self.assertEqual(lines.count(END), 1, text)
        block = lines[lines.index(BEGIN):lines.index(END) + 1]
        self.assertIn("[mcp_servers.browser]", block)
        self.assertIn("[mcp_servers.desktop]", block)
        servers = tomllib.loads(text)["mcp_servers"]
        self.assertEqual(servers["acme"], {"command": "acme-mcp"})
        self.assertEqual(servers["browser"], {"url": MCP_URL})
        self.assertTrue(servers["desktop"]["args"][0].endswith("tools/desktop-mcp.py"))
        self.assertEqual(servers["desktop"]["env"]["DISPLAY"], ":99")

    def test_agy_gets_both_servers_and_one_its_owner_turned_off_stays_off(self):
        servers = json.loads(self.after_first[2])["mcpServers"]
        self.assertEqual(servers["acme"], AGY["acme"])
        self.assertEqual(servers["browser"], {"disabled": True, "serverUrl": MCP_URL})
        self.assertTrue(servers["desktop"]["args"][0].endswith("tools/desktop-mcp.py"))
        self.assertEqual(servers["desktop"]["env"]["DISPLAY"], ":99")

    def test_it_names_the_harnesses_whose_plugins_write_no_entry(self):
        named = [line for line in self.first.out.splitlines() if line.startswith(UNREGISTERED)]
        self.assertEqual(len(named), 1, self.first.out)
        harnesses = named[0][len(UNREGISTERED):].split(";")[0].split(", ")
        self.assertEqual(sorted(harnesses), ["grokbuild", "muse", "opencode"])

    def test_a_second_run_says_already_registered_and_changes_nothing(self):
        self.assertEqual(self.second.code, 0, self.second.err)
        said = [line for line in self.second.out.splitlines() if "already registered" in line]
        self.assertEqual(len(said), 3, self.second.out)
        self.assertEqual(tuple(path.read_bytes() for path in (self.claude, self.codex, self.agy)),
                         self.after_first)

    def test_a_file_agy_alone_can_read_stays_and_costs_no_other_harness_its_servers(self):
        home = Home()
        self.addCleanup(home.close)
        commented = '{\n  // mine\n  "mcpServers": {"acme": {"command": "acme-mcp"},}\n}\n'
        agy = home.write(".gemini/config/mcp_config.json", commented)
        done = home.ak("browser", "mcp-register")
        self.assertEqual(done.code, 2, done.out)
        self.assertIn(f"antigravity not registered: {agy} is not plain JSON", done.err)
        self.assertEqual(agy.read_text(encoding="utf-8"), commented)
        for path in (".claude.json", ".codex/config.toml"):
            self.assertIn(MCP_URL, (home.path / path).read_text(encoding="utf-8"))

    def test_an_entry_agy_holds_as_null_is_filled(self):
        home = Home()
        self.addCleanup(home.close)
        agy = home.write(".gemini/config/mcp_config.json", {"mcpServers": {"browser": None}})
        self.assertEqual(home.ak("browser", "mcp-register").code, 0)
        self.assertEqual(json.loads(agy.read_text(encoding="utf-8"))["mcpServers"]["browser"],
                         {"serverUrl": MCP_URL})


if __name__ == "__main__":
    unittest.main()
