"""ak knows Artificial Analysis's current models, and what replaced each older one.

`catalog.current` gives the releases none of whose rows is deprecated, strongest first, each with
its efforts, the default one and each one's numbers.  A series, one maker's releases of one
release name, whose deprecated releases name a successor takes its current variants along.  Rows
lacking release identity stand for nothing.

Offline: the stored board rows are handed in directly.  The models are invented.
"""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import boards, catalog, config

# (row slug, model, effort, release slug, release name, maker, deprecated, deprecatedTo, index)
RECORDS = [
    ("acme-7-low", "Acme 7", "low", "acme-7", "Acme 7", "Acme", False, None, 50),
    ("acme-7", "Acme 7", "max", "acme-7", "Acme 7", "Acme", False, None, 60),
    ("acme-6", "Acme 6", "max", "acme-6", "Acme 6", "Acme", True, "acme-6-5", 40),
    ("acme-6-5", "Acme 6.5", "max", "acme-6-5", "Acme 6.5", "Acme", True, "acme-7", 45),
    ("beta-3", "Beta 3", "none", "beta-3", "Beta 3", "Beta", False, None, 30),
    ("beta-3-high", "Beta 3", "high", "beta-3", "Beta 3", "Beta", False, None, 62),
    ("beta-2", "Beta 2", "high", "beta-2", "Beta 2", "Beta", False, "beta-3", 20),
    ("beta-2-low", "Beta 2", "low", "beta-2", "Beta 2", "Beta", True, "beta-3", 15),
    ("gamma-1", "Gamma 1", None, "gamma-1", "Gamma 1", "Gamma", False, None, None),
    ("delta-1-preview", "Delta 1 Preview", None, "delta-1", "Delta 1", "Delta", False, None, None),
    ("omega-1", "Omega 1", None, "omega-1", "Omega 1", "Omega", True, "omega-2", 10),
    ("omega-0", "Omega 0", None, "omega-0", "Omega 0", "Omega", True, None, 5),
    ("loop-a", "Loop A", None, "loop-a", "Loop A", "Loop", True, "loop-b", 1),
    ("loop-b", "Loop B", None, "loop-b", "Loop B", "Loop", True, "loop-a", 1)]


def aa(index):
    return {} if index is None else {"aa.intelligenceIndex": index}


def held_boards(records):
    return {catalog.BOARD: {"rows": [
        {"model": model, "effort": effort, "values": aa(index), "slug": slug,
         "release": {"slug": release, "name": release_name, "deprecatedTo": replaced_by},
         "maker": maker, "deprecated": deprecated}
        for slug, model, effort, release, release_name, maker, deprecated, replaced_by, index
        in records]}}


class Catalog(unittest.TestCase):
    def test_the_current_releases_strongest_first_each_with_its_efforts(self):
        held = held_boards(RECORDS)
        self.assertEqual(catalog.current(held), [
            {"slug": "beta-3", "name": "Beta 3", "maker": "Beta",
             "efforts": [{"effort": "none", "slug": "beta-3", "default": True, "values": aa(30)},
                         {"effort": "high", "slug": "beta-3-high", "default": False,
                          "values": aa(62)}]},
            {"slug": "acme-7", "name": "Acme 7", "maker": "Acme",
             "efforts": [{"effort": "low", "slug": "acme-7-low", "default": False,
                          "values": aa(50)},
                         {"effort": "max", "slug": "acme-7", "default": True, "values": aa(60)}]},
            # no index: last, by name; a release with no row of its own slug has no default
            {"slug": "delta-1", "name": "Delta 1", "maker": "Delta",
             "efforts": [{"effort": None, "slug": "delta-1-preview", "default": False,
                          "values": {}}]},
            {"slug": "gamma-1", "name": "Gamma 1", "maker": "Gamma",
             "efforts": [{"effort": None, "slug": "gamma-1", "default": True, "values": {}}]}])

    def test_a_series_goes_for_the_successor_a_deprecated_release_of_it_names(self):
        series = [      # a series: one maker's releases of one release name
            # Acme 6.5's chain leaves it for Acme 7, and takes its variant along, with the
            # release Acme 5 replaced by that variant; a retired Acme 7 preview names none
            ("acme-6-5-fast", "Acme 6.5 (Fast)", None, "acme-6-5-fast", "Acme 6.5", "Acme", False, None, 44),
            ("acme-5", "Acme 5", None, "acme-5", "Acme 5", "Acme", True, "acme-6-5-fast", 30),
            ("acme-7-preview", "Acme 7 (Preview)", None, "acme-7-preview", "Acme 7", "Acme", True, None, 55),
            # one row naming the successor is enough, whichever row comes first
            ("kappa-6-max", "Kappa 6", "max", "kappa-6", "Kappa 6", "Kappa", True, None, 21),
            ("kappa-6", "Kappa 6", "high", "kappa-6", "Kappa 6", "Kappa", True, "kappa-7", 20),
            ("kappa-6-blue", "Kappa 6 (Blue)", "max", "kappa-6-blue", "Kappa 6", "Kappa", False, None, None),
            ("kappa-7", "Kappa 7", None, "kappa-7", "Kappa 7", "Kappa", False, None, 25),
            # a successor named inside the series stays, and takes its siblings
            ("zeta-1-old", "Zeta 1", None, "zeta-1-old", "Zeta 1", "Zeta", True, "zeta-1", 8),
            ("zeta-1", "Zeta 1", None, "zeta-1", "Zeta 1", "Zeta", False, None, 9),
            ("zeta-1-fast", "Zeta 1 (Fast)", None, "zeta-1-fast", "Zeta 1", "Zeta", False, None, 7),
            # but not once another of its releases leads outside it
            ("nu-6-early", "Nu 6 (Early)", None, "nu-6-early", "Nu 6", "Nu", True, "nu-6-fast", 11),
            ("nu-6", "Nu 6", None, "nu-6", "Nu 6", "Nu", True, "nu-7", 12),
            ("nu-6-fast", "Nu 6 (Fast)", None, "nu-6-fast", "Nu 6", "Nu", False, None, 13),
            ("nu-7", "Nu 7", None, "nu-7", "Nu 7", "Nu", False, None, 14),
            # chains ending nowhere and successors that disagree take their series with no successor
            ("omega-1-fast", "Omega 1 (Fast)", None, "omega-1-fast", "Omega 1", "Omega", False, None, 6),
            ("loop-a-fast", "Loop A (Fast)", None, "loop-a-fast", "Loop A", "Loop", False, None, 2),
            ("xi-1-a", "Xi 1 (A)", None, "xi-1-a", "Xi 1", "Xi", True, "xi-2", 3),
            ("xi-1-b", "Xi 1 (B)", None, "xi-1-b", "Xi 1", "Xi", True, "xi-3", 3),
            ("xi-1-fast", "Xi 1 (Fast)", None, "xi-1-fast", "Xi 1", "Xi", False, None, 3),
            ("xi-2", "Xi 2", None, "xi-2", "Xi 2", "Xi", False, None, 4),
            ("xi-3", "Xi 3", None, "xi-3", "Xi 3", "Xi", False, None, 5),
            # a series naming no successor stays as it is: the board shows a retired model
            # beside its variant as it shows a retired preview beside its model
            ("omega-0-fast", "Omega 0 (Fast)", None, "omega-0-fast", "Omega 0", "Omega", False, None, 6),
            # another maker's release of the same name is another series
            ("acme-nova-1", "Nova 1", None, "acme-nova-1", "Nova 1", "Acme", True, "acme-nova-2", 16),
            ("acme-nova-2", "Nova 2", None, "acme-nova-2", "Nova 2", "Acme", False, None, 18),
            ("beta-nova-1", "Nova 1", None, "beta-nova-1", "Nova 1", "Beta", False, None, 17),
            # a release with no name, or one of no letter or digit or no text, is a series alone
            ("awl-1", "Awl 1", None, "awl-1", None, "Acme", True, "awl-2", 1),
            ("chisel-1", "Chisel 1", None, "chisel-1", 7, "Acme", True, "awl-2", 1),
            ("awl-2", "Awl 2", None, "awl-2", "Awl 2", "Acme", False, None, 15),
            ("bevel-1", "Bevel 1", None, "bevel-1", None, "Acme", False, None, 10),
            ("cask-1", "Cask 1", None, "cask-1", " ... ", "Acme", True, "awl-2", 1),
            ("dowel-1", "Dowel 1", None, "dowel-1", " ... ", "Acme", False, None, 19)]
        for records in (RECORDS + series, RECORDS + series[::-1]):
            self.assertEqual([release["slug"] for release in catalog.current(held_boards(records))], [
                "beta-3", "acme-7", "kappa-7", "dowel-1", "acme-nova-2", "beta-nova-1", "awl-2",
                "nu-7", "bevel-1", "zeta-1", "omega-0-fast", "xi-3", "xi-2", "delta-1", "gamma-1"])

    def test_rows_without_release_identity_stand_for_nothing(self):
        held = held_boards(RECORDS)
        for row in held[catalog.BOARD]["rows"]:
            row.pop("release")
        self.assertEqual(catalog.current(held), [])

    def test_boards_cached_reads_legacy_matrix_json_when_boards_json_is_absent(self):
        held = held_boards(RECORDS)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "matrix.json").write_text(json.dumps({**held, "matrix": {"rows": []}}))
            with patch.object(config, "STATE", state):
                self.assertEqual(boards.cached(), held)
                newer = {catalog.BOARD: {"rows": []}}
                (state / "boards.json").write_text(json.dumps(newer))
                self.assertEqual(boards.cached(), newer)


if __name__ == "__main__":
    unittest.main()
