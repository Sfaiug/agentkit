"""`c` -> `Your runs` is read-only history: its key line offers `␣ mark` and `esc back`, no
`p models`, and `p` there opens no page, flips no mark and writes no config.toml; Esc then goes
back to `c`.  `c` -> Models is the one place turning models on or off, so the company list `p`
opened is gone, and with it `company_add`, `models_listed` and `matrix.company_order`.
Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_your_runs_screen.py's
history, with a dead proxy, the highlight read as tests/test_key_your_runs_highlight.py reads it;
fails against /bin/false."""

import symtable
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, REPO
from fixtures.akscreen import lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import home_of
from test_key_your_runs_highlight import COLOURED
from test_key_your_runs_is_one_page import settled
from test_key_your_runs_screen import AT_100, ORCH_KEYS, TEAMS, last_line


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsHasNoPModels(unittest.TestCase):
    def test_p_does_nothing_and_esc_goes_back_to_c(self):
        home = home_of(TEAMS)
        self.addCleanup(home.close)
        config = home.path / ".agentkit/config.toml"
        # a write that leaves the same bytes is still a write: a new file or a new time
        seen = lambda: (config.stat().st_ino, config.stat().st_mtime_ns, config.read_bytes())
        term = Terminal(home, size=(100, 30), env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("agentkit · config")
        term.keys(*["Down"] * 20, "Enter")
        shown = settled(term, AT_100[3:4], tail=ORCH_KEYS)
        self.assertEqual(last_line(shown), ORCH_KEYS)
        self.assertNotIn("p models", "\n".join(shown))

        # `p` alone on nova at low, an orchestrator Space would mark, then ↓, read after it: Bolt
        # lit over the very page, its title, every mark and key as they were, shows `p` opened
        # nothing and flipped nothing, before Esc is sent
        settled(term, AT_100[4:5], "Down")
        kept = seen()
        term.keys("p")
        settled(term, AT_100[7:8], "Down")
        self.assertEqual(seen(), kept)

        term.keys("Escape")
        back = lines(term.wait(lambda s: "Your runs" in s and "your runs" not in lines(s)[0]))
        self.assertTrue(back[0].startswith("agentkit · config"), back[0])
        self.assertEqual(seen(), kept)


class TheCompanyListIsGone(unittest.TestCase):
    def test_no_company_list_company_add_models_listed_or_company_order(self):
        # read, never imported: a key runs ak from outside (tests/test_keys_run_ak_from_outside.py)
        for filename, gone in (("menu.py", {"company_list", "company_add", "models_listed",
                                            "companies_listed", "companies_body",
                                            "ADD_COMPANY", "UNKNOWN"}),
                               ("matrix.py", {"company_order"})):
            table = symtable.symtable((REPO / "agentkit" / filename).read_text(), filename, "exec")
            bound = {each.get_name() for each in table.get_symbols()
                     if each.is_assigned() or each.is_imported() or not each.is_referenced()}
            self.assertFalse(bound & gone, f"{filename}: {sorted(bound & gone)}")


if __name__ == "__main__":
    unittest.main()
