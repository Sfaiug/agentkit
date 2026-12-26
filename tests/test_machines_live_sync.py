"""Machines and each machine's page read config.toml again on each draw (menu._reread), a hub
wake's included, while `c` holds the config: marks set elsewhere show, a save lands over the
read, a file that will not load closes the page, and a machine removed elsewhere closes its
page.  A `runs at once` field open meanwhile saves nothing over a file changed under it, and
draws on alone where its page went.

In-process on tests/test_hover.py's `run`, the config held as `c` holds it."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, menu, terminal  # noqa: E402


def edit(change):
    """Another process's write of config.toml."""
    cfg = config.load()
    change(cfg)
    config.save(cfg)


class MachinesLiveSync(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg["machines"] = {"acme": {"work": ["tests"]}}
        config.save(self.cfg)
        self.stack.enter_context(patch.object(menu, "waited", lambda work, *_a, **_kw: work()))
        self.stack.enter_context(patch.object(menu, "_held", (self.cfg, menu.NOT_READ)))
        self.held = menu.holding(self.cfg)      # as `c` holds it

    def pages(self):
        """Each page Machines opens: its `page()` by title, drawn as the test asks."""
        pages = {}
        with patch.object(menu, "config_page", lambda name, page: pages.setdefault(name, page)), \
                patch.object(terminal, "utf8", return_value=True):
            menu.config_machines(self.held)
            for row in pages["machines"]()[0][:2]:      # this one, acme
                row[2](None)
        return pages

    def test_each_draw_reads_the_file_again_and_saves_over_it(self):
        pages = self.pages()
        rows = lambda title: {label[1] if isinstance(label, tuple) else label: value
                              for label, value, *_ in pages[title]()[0]}
        marks = lambda: "".join(text for text, _ in rows("machines")["acme"][0])
        self.assertEqual(marks(), "○ runs  ● tests")
        edit(lambda cfg: cfg.update(work=["tests"], machines={"acme": {"work": ["turns"],
                                                                       "max_runs": 3}}))
        self.assertEqual(marks(), "● runs  ○ tests")
        self.assertEqual(rows("machines · this one")["builds and reviews"][1][0], "off")
        acme = rows("machines · acme")
        self.assertEqual(acme["builds and reviews"][1][0], "on")
        # Space on the draw over the new read saves, unknown keys kept
        flip = next(act for label, _, act, *_ in pages["machines · acme"]()[0]
                    if label == "tests")[1]
        self.assertEqual(flip(), "")
        self.assertEqual(config.load()["machines"]["acme"], {"work": ["turns", "tests"],
                                                             "max_runs": 3})
        # removed elsewhere: its page closes, writing nothing back
        edit(lambda cfg: cfg.pop("machines"))
        self.assertEqual(pages["machines · acme"](), ([], ""))
        self.assertNotIn("acme", rows("machines"))
        self.assertNotIn("machines", config.load())
        # a file that will not load closes each page, saying why
        path = config.HOME / config.CONFIG_NAME
        path.write_text(path.read_text() + "\n[models.\n")
        for title in ("machines", "machines · this one"):
            with self.subTest(title), self.assertRaises(config.Error):
                pages[title]()


if __name__ == "__main__":
    unittest.main()
