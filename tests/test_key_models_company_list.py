"""`p` on the models screen lists your companies, a line each of its listed models, `■` on and `□`
off: at first the `[defaults]` models' companies, all on.  Space turns a model, or on a name its
company's, on or off, saved at once; Esc drops a company left with none on as its list closes
(the owner, 2 Dec 2026, "Keep as built"), its releases without a score too, and those releases
from `models_off`, and the answer compares only what is on.  `a`,
or ⏎ on `+ add a company`, where Space does nothing, lists the other companies with scores,
strongest first, and ⏎ adds one all on.  On 40 cells a
company's models go on under the column where they began, or under its name where they would not
fit whole beside the names, and a count too long for its line goes on at its words.  Space on a
model that is on blinks its cell while the clock stands, its characters and all else as before,
and past motion.FADE and what moves after the list opened afresh shows it off (the owner, 28 Nov
2026).

Black-box: the program `AK_BIN` names in a terminal (tests/fixtures/akterm.py), over the
invented boards and harnesses of tests/test_key_models_on.py, Dyne's two releases, the stronger
above Bolt 3, and Fenix's one, without a score; judged by the screen, config.toml and `ak models
--json`, a blink as tests/test_key_a_press_that_changes_a_value_flashes.py judges one, the clock
in AK_MOTION_CLOCK.  Fails against /bin/false.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from fixtures.akboards import ENV, aa, lines
from fixtures.aklooks import plain
from test_key_a_press_on_the_model_grid_blinks_its_cell import cell_text, lit
import test_key_a_press_that_changes_a_value_flashes as value_flashes
from test_key_models_on import MODELS, boards as listed
from test_key_your_runs_highlight import COLOURED

SAID = ("ak compares only the models that are on. Space marks one on or off, or, on a company's "
        "name, all of them. A company with none on leaves the list.")
TITLE = "agentkit · config · your runs · new seats · models"
KEYS = "  ↑↓←→ move   ␣ mark   a add a company   esc back"
ADDING = "  ↑↓←→ move   ⏎ add   a add a company   esc back"     # on `+ add a company`
ADD_KEYS = "  ↑↓ company   ⏎ add   esc back"     # `a`'s list of the other companies


def boards():
    held = listed()
    rows = held["artificialanalysis.ai"]["rows"]
    mid = next(row for row in rows if row["model"] == "Acme Mid 5")
    for slug, name, index in (("dyne-ultra-4", "Dyne Ultra 4", 68),
                              ("dyne-lite-4-mini", "Dyne Lite 4 Mini", 55)):
        rows.append({**aa(slug, name, "high", {**mid["values"], "aa.intelligenceIndex": index}),
                     "maker": "Dyne"})
    rows.append({**aa("fenix-1", "Fenix 1", "high", {}), "maker": "Fenix"})
    return held


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class Opened(unittest.TestCase):
    """The Home these boards and harnesses are in, and opening and reading its company list."""
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        fakes["claude"].answer("models", "acme-mid-5\tAcme Mid 5\tlow medium high xhigh max\n")
        fakes["codex"].answer("models", "bolt-3\tBolt 3\tlow medium high\ncrux-2\tCrux 2\tlow\n"
                                        "crux-flash-1\tCrux Flash 1\thigh\n")
        home.write(".agentkit/state/boards.json", boards())

    def menu(self, width=100, env=ENV, **settings):
        """The menu in a terminal `width` cells wide, [defaults] running Acme Mid 5 and Crux
        Flash 1, a release without a score."""
        akconfig.write(self.home, {name: MODELS[name] for name in ("mid", "bolt", "flash")},
                       settings=settings, orchestrator="mid", workers=["flash"])
        (self.home.path / ".agentkit/state/matrix.json").unlink(missing_ok=True)
        term = Terminal(self.home, size=(width, 40), env=env)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        return term

    def open(self, width=100, last=KEYS, **settings):
        """`p` on the models screen (`menu`); the terminal and its screen, its key line `last`."""
        term = self.menu(width, **settings)
        for wait, keys in (("esc leave", ("c",)), ("Your runs", (*["Down"] * 20, "Enter")),
                           ("p models", ("p",))):
            term.wait(wait)
            term.keys(*keys)
        return term, self.whole(term, last=last)

    @staticmethod
    def whole(term, *shown, last=KEYS):
        """The screen once drawn whole, its key line `last` however it folds, holding the lines
        `shown`."""
        return lines(term.wait(lambda screen: " ".join(screen.split()).endswith(
            " ".join(last.split())) and set(shown) <= set(lines(screen))))

    def saved(self):
        held = akconfig.read(self.home)
        return held.get("companies"), held.get("models_off")


class CompanyList(Opened):
    def test_p_lists_the_defaults_companies_with_their_listed_models_on(self):
        _, shown = self.open()
        self.assertTrue(shown[0].startswith(TITLE), shown[0])
        self.assertEqual(" ".join(line.strip() for line in shown[2:4]), SAID)
        # no Crux Flash 1, without a score, nor Bolt or Dyne, no company of yours
        self.assertEqual(shown[4:12], [
            "", "›[Acme] ■ Acme Max 5  ■ Acme Mid 5", "  Crux  ■ Crux 2", "  + add a company", "",
            "  3 models on, from 2 companies · 2 more companies have benchmark scores", "", KEYS])
        self.assertEqual(self.saved(), (None, None))

    def test_space_turns_a_model_and_on_a_name_its_companys_off_and_on(self):
        term, _ = self.open()
        term.keys("Right", "Space")
        self.whole(term, "› Acme [□ Acme Max 5] ■ Acme Mid 5")
        self.assertEqual(self.saved(), (["Acme", "Crux"], ["acme-max-5"]))    # companies written
        term.keys("Space", "Left", "Space")
        self.whole(term, "›[Acme] □ Acme Max 5  □ Acme Mid 5",
                   "  1 model on, from 1 company · 2 more companies have benchmark scores")
        self.assertEqual(self.saved(), (["Acme", "Crux"], ["acme-max-5", "acme-mid-5"]))
        term.keys("Space")
        self.whole(term, "›[Acme] ■ Acme Max 5  ■ Acme Mid 5")
        self.assertEqual(self.saved(), (["Acme", "Crux"], None))

    def test_esc_drops_a_company_with_none_on_and_the_answer_compares_what_is_on(self):
        term, _ = self.open(companies=["Acme", "Crux", "Fenix"], models_off=["crux-flash-1"])
        term.keys("Right", "Space", "Down", "Left", "Space")
        self.whole(term, "›[Crux] □ Crux 2")
        self.assertEqual(self.saved(), (["Acme", "Crux", "Fenix"],
                                        ["acme-max-5", "crux-2", "crux-flash-1"]))
        term.keys("Escape")
        term.wait("p models")
        self.assertEqual(self.saved(), (["Acme"], ["acme-max-5"]))
        done = self.home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.out + done.err)
        answer = json.loads(done.out)
        self.assertEqual({row["release"] for role in ("orchestrate", "execute", "review")
                          for row in answer[role]["front"]}, {"acme-mid-5"})

    def test_a_lists_the_other_companies_strongest_first_and_enter_adds_one_all_on(self):
        term, _ = self.open(models_off=["dyne-lite-4-mini"])
        term.keys("a")
        shown = self.whole(term, last=ADD_KEYS)
        self.assertTrue(shown[0].startswith(TITLE + " · add a company"), shown[0])
        self.assertEqual(shown[2:4], ["› Dyne  2 models  Dyne Ultra 4", "  Bolt  1 model   Bolt 3"])
        term.keys("Enter")
        shown = self.whole(term)
        self.assertEqual(shown[5:9], ["  Acme  ■ Acme Max 5  ■ Acme Mid 5", "  Crux  ■ Crux 2",
                                      "›[Dyne] ■ Dyne Ultra 4  ■ Dyne Lite 4 Mini",
                                      "  + add a company"])
        self.assertEqual(self.saved(), (["Acme", "Crux", "Dyne"], None))

    def test_on_add_a_company_enter_opens_the_add_page_and_space_does_nothing(self):
        term, shown = self.open()
        self.assertEqual(shown[11], KEYS)
        term.keys("Down", "Down")
        shown = self.whole(term, "› + add a company", last=ADDING)
        self.assertEqual(shown[11], ADDING)
        term.keys("Space", "Up")      # the list still up: Up goes to Crux
        self.whole(term, "›[Crux] ■ Crux 2")
        self.assertEqual(self.saved(), (None, None))
        term.keys("Down", "Enter")
        shown = self.whole(term, last=ADD_KEYS)
        self.assertTrue(shown[0].startswith(TITLE + " · add a company"), shown[0])

    def test_a_company_written_twice_is_one_row_and_down_goes_on_past_it(self):
        term, shown = self.open(companies=["Acme", "Acme", "Crux"])
        self.assertEqual(shown[5:8], ["›[Acme] ■ Acme Max 5  ■ Acme Mid 5", "  Crux  ■ Crux 2",
                                      "  + add a company"])
        term.keys("Down")
        self.whole(term, "›[Crux] ■ Crux 2")

    def test_on_40_cells_a_companys_models_go_on_under_the_column_where_they_began(self):
        _, shown = self.open(width=40, companies=["Acme", "Dyne"])
        at = shown.index("  Dyne  ■ Dyne Ultra 4")
        self.assertEqual(shown[at:at + 3], ["  Dyne  ■ Dyne Ultra 4", "        ■ Dyne Lite 4 Mini",
                                            "  + add a company"])

    def test_on_40_cells_models_with_no_room_beside_the_names_go_on_under_their_own(self):
        held, named = boards(), "Dyne Research International"
        for row in held["artificialanalysis.ai"]["rows"]:
            row["maker"] = named if row["maker"] == "Dyne" else row["maker"]
        self.home.write(".agentkit/state/boards.json", held)
        self.addCleanup(self.home.write, ".agentkit/state/boards.json", boards())
        _, shown = self.open(width=40, companies=["Acme", named])
        at = shown.index("›[Acme]")
        self.assertEqual(shown[at:at + 5], ["›[Acme]", "  ■ Acme Max 5  ■ Acme Mid 5",
                                            f"  {named}", "  ■ Dyne Ultra 4  ■ Dyne Lite 4 Mini",
                                            "  + add a company"])

    def test_a_count_too_long_for_its_line_goes_on_at_its_words(self):
        # a 38-cell count in a 32-cell line: on 40 cells a longer one once broke as `score` / `s`
        _, shown = self.open(width=34, companies=["Acme"])
        at = shown.index("  2 models on, from 1 company")
        self.assertEqual(shown[at + 1:at + 3], ["  3 more companies have benchmark", "  scores"])



class ASpaceOnAModelBlinksItsCell(Opened):
    at = value_flashes.APressThatChangesAValueFlashes.at
    shows = value_flashes.APressThatChangesAValueFlashes.shows
    settled = value_flashes.APressThatChangesAValueFlashes.settled
    blinks = value_flashes.APressThatChangesAValueFlashes.blinks
    past = value_flashes.APressThatChangesAValueFlashes.past
    page = None         # at rest the header names `c`'s page (settled)

    def terminal(self):
        """The list in a terminal of its own on the held clock, on Acme Max 5's cell, the clock
        moved on at each look till the highlight's move there ends: one read once the clock stops
        would start there and never end."""
        term = Terminal(self.home, size=(100, 30), env={
            **COLOURED, "AK_MOTION_CLOCK": str(self.clock)})
        term.wait("esc leave")
        for keys, taken in ((("c",), "Your runs"), ((*["Down"] * 20, "Enter"), "p models"),
                            (("p",), "Acme Max 5")):
            term.keys(*keys)
            term.wait(taken)
        term.keys("Right")
        # the cell alone lit, on or off: before Right is taken the company's whole row is
        self.shows(lambda rows: self.at(self.now + 1) or any(
            cell_text(row).strip() in ("■ Acme Max 5", "□ Acme Max 5") for row in rows), term)
        return term

    def test_space_on_a_model_on_blinks_its_cell(self):
        akconfig.write(self.home, {name: MODELS[name] for name in ("mid", "bolt", "flash")},
                       orchestrator="mid", workers=["flash"])
        self.clock = self.home.root / "clock"
        self.at(1000)
        self.term = self.terminal()
        before = self.settled()
        on = next(look for row in before for char, look in row if char == "■")
        self.accent = next("48" + part[2:] for part in on if part.startswith("38;"))
        acme = next(n for n, row in enumerate(before) if "Acme Max 5" in plain(row))
        model = lit(before[acme])
        self.assertEqual(cell_text(before[acme]).strip(), "■ Acme Max 5")
        self.term.keys("Space")
        self.blinks(before, acme, model)
        self.assertEqual(cell_text(self.past(acme)[acme]).strip(), "□ Acme Max 5")


if __name__ == "__main__":
    unittest.main()
