"""Machines reads config.toml again on each draw (menu._reread), a hub
wake's included, while `c` holds the config: marks set elsewhere show, a save lands over the
read, a file that will not load closes the page, and a machine removed elsewhere leaves it.

In-process on tests/test_hover.py's `run`, the config held as `c` holds it."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, machines, machines_page, menu, standby, terminal  # noqa: E402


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
        self.stack.enter_context(patch.object(menu, "_held", (self.cfg, menu.NOT_READ)))
        self.stack.enter_context(patch.object(terminal, "utf8", return_value=True))
        self.held = menu.holding(self.cfg)      # as `c` holds it

    def drawn(self, *acts):
        """Both rows' marks at each draw, `acts` pressed on acme, a call made instead, then Esc."""
        rows, acts = [], iter([*acts, "back"])

        def key(_title, lines, *_args, **_kw):
            rows.append([" ".join(plain[plain.index("builds") - 2:].split()[:4])
                         for line in lines if "builds" in (plain := terminal.plain(line))])
            return (act() if callable(act := next(acts)) else act), ("machine", "acme"), None, 0
        with patch.object(menu, "matrix_key", key):
            menu.config_machines(menu._held[0])
        return rows

    def test_each_draw_reads_the_file_again_and_saves_over_it(self):
        marks = self.drawn(lambda: edit(lambda cfg: cfg.update(work=["tests"], machines={
            "acme": {"work": ["turns"], "max_runs": 3}})), "left", "space")
        self.assertEqual([marks[0][1], marks[1], marks[-1][1]], [
            "□ builds ■ tests", ["□ builds ■ tests", "■ builds □ tests"], "■ builds [■ tests]"])
        # a mark flipped on the draw over the new read saves, unknown keys kept
        self.assertEqual(config.load()["machines"]["acme"], {"work": ["turns", "tests"],
                                                             "max_runs": 3})
        # Either record can go between the draw and Enter.
        machines._write(lambda record: record.update(acme={"said": {"name": "acme-vm"}}))
        copies = []
        with patch.object(standby, "copies", return_value=copies):
            for remove in (copies.clear, lambda: machines._write(dict.clear)):
                copies.append(("acme-vm", "", "yes"))
                self.drawn(None, "right", lambda: remove() or "enter")
                self.assertNotIn("home", config.load())
        # removed elsewhere: its row goes, writing nothing back
        self.assertEqual(self.drawn(lambda: edit(lambda cfg: cfg.pop("machines")), "space")[1:],
                         [["□ builds ■ tests"]] * 2)
        self.assertNotIn("machines", config.load())
        # a file that will not load closes the page, saying why
        path = config.HOME / config.CONFIG_NAME
        with self.assertRaises(config.Error):
            self.drawn(lambda: path.write_text(path.read_text() + "\n[models.\n") and None)

    def test_the_open_line_is_drawn_again_for_the_network_only_until_it_answers(self):
        """`going` past the answer would end every wait at once: a page drawn without a stop."""
        alive, acts, waits = iter((True, False)), iter(("+", None, "back", "back")), []
        looked = SimpleNamespace(is_alive=lambda: next(alive), answer=lambda: ([], "none"))
        def key(*args, going, **_kw):
            waits.append(going is not None)
            return next(acts), args[4], None, 0
        with (patch.object(menu, "Fetch", lambda _: looked), patch.object(machines, "join_line", str),
              patch.object(menu, "matrix_key", key)):
            menu.config_machines(menu._held[0])
        self.assertEqual(waits, [False, True, False, False])     # closed, looking, found, closed

    def test_what_another_ak_saves_while_an_address_is_asked_is_kept(self):
        with (patch.object(machines, "add", lambda _: edit(lambda cfg: cfg["machines"].update(
                {"acme-new": {"work": ["turns"]}})) or ""), patch.object(
                machines_page, "show", lambda _r, add: self.assertEqual(add("acme-new", True), ""))):
            menu.config_machines(menu._held[0])
        self.assertEqual(config.load()["machines"],
                         {"acme": {"work": ["tests"]}, "acme-new": {"work": ["turns"]}})

    def test_unbroken_cut_keeps_the_blank_before_keys(self):
        with patch.object(terminal, "width", return_value=40):
            u = terminal.unbroken("    " + "x" * 246)
            self.assertTrue(all(
                (s := terminal._starts(["h", "r", *u[:n], "", "  keys"]))[3].endswith("…")
                and s.get(3 + n) == "" for n in range(1, len(u))))

    def test_wide_name_before_address_field_leaves_no_placeholder_and_aligns_cursor(self):
        drawn, got, acts = [], [], iter(("+", "click", "back", "back"))
        looked = SimpleNamespace(is_alive=lambda: False, answer=lambda: (["ak@studio.net"], ""))
        def key(*args, **_kw):
            act = next(acts)
            return act, args[4], (1 if act == "click" else None), 0
        def field(_p, _ph, around, **_kw):
            got.append(around("me@box", False))
            return terminal.ESC
        with (patch.object(menu, "Fetch", lambda _: looked), patch.object(machines, "join_line", str),
              patch.object(machines, "label", lambda *_a, **_kw: "工作站"),
              patch.object(menu, "matrix_key", key), patch.object(terminal, "field", field),
              patch.object(terminal, "frame", lambda _t, body, _k, **_kw: drawn.append(body))):
            menu.config_machines(menu._held[0])
        line = terminal.plain(next(l for body in drawn for l in body if "me@box" in l), spaced=True)
        self.assertIn("工作站   me@box", line)
        self.assertNotIn("xme@box", line)
        self.assertEqual(got[0][1], terminal.cells(line) + 1)


if __name__ == "__main__":
    unittest.main()
