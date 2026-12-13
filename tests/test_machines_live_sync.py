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
from test_hover import DOWN, ESC, run, texts  # noqa: E402
from agentkit import config, menu, terminal  # noqa: E402

FIELD = DOWN + b"\r" + DOWN + DOWN, b"\r", b""      # acme's `runs at once` field, open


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
        self.stack.enter_context(patch.object(menu.machines, "itself", return_value=None))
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
        self.assertEqual((acme["builds and reviews"][1][0], acme["runs at once"][0][0]),
                         ("on", "3"))
        # Space on the draw over the new read saves, the cap set elsewhere kept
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

    def test_a_field_whose_machine_goes_draws_on_alone_and_comes_back(self):
        gone = lambda: edit(lambda cfg: cfg.pop("machines"))
        back = lambda: edit(lambda cfg: cfg.update(machines={"acme": {"work": ["tests"]}}))
        screens = run(lambda: menu.config_machines(self.held), *FIELD, gone, b"1", b"", back,
                      ESC, b"", ESC, ESC)[1]
        alone = max(number for number, screen in enumerate(screens)
                    if any(line.strip() == "1" for line in texts(screen)))
        self.assertNotIn("builds and reviews", "\n".join(texts(screens[alone])))
        # back on its first row, the field's row gone under it
        self.assertTrue(any("› builds and reviews" in "\n".join(texts(screen))
                            for screen in screens[alone:]))
        self.assertEqual(config.load()["machines"], {"acme": {"work": ["tests"]}})

    def test_a_field_saves_nothing_over_a_file_changed_under_it(self):
        path, written = config.HOME / config.CONFIG_NAME, []
        for change, typed in (
                # a cap set elsewhere, none here to take off: nothing typed is refused
                (lambda cfg: cfg["machines"]["acme"].update(max_runs=5), b""),
                # the machine removed, a number typed (drawn on alone) is refused, not written
                (lambda cfg: cfg.pop("machines"), b"4")):
            with self.subTest(typed=typed):
                config.save(self.cfg)
                self.held = menu.holding(self.cfg)
                with self.assertRaises(menu.Changed):
                    run(lambda: menu.config_machines(self.held), *FIELD,
                        lambda: (edit(change), written.append(path.read_bytes())), typed, b"",
                        b"\r")
                self.assertEqual(path.read_bytes(), written[-1])


if __name__ == "__main__":
    unittest.main()
