"""`+ add a subscription` offers `another provider` under OpenCode, then every model OpenCode
runs now, as its own `/models` lists them, and after them every provider it can log in to; a
picked provider is logged in on the terminal and its models join the list.  A model and an effort
picked are added with the provider's table -- the shipped one where the shipped default has it,
else the mode OpenCode's prices say, under the name OpenCode gives it, but its own provider's,
which is OpenCode -- so nothing is typed into ak but what `/` finds in a list.  `+ add` offers a
second subscription of a provider on OpenCode and signs it in under its own account.

The pty tests run `menu.show_config` with a real `terminal.Keyboard` in a child process on a pty of
its own, through tests/test_config_matrix.py's Screen, in a temporary HOME; the failed-refresh
regression test drives `menu.config_add` directly with patched terminal and config hooks.  OpenCode's adapter
is a fake there: it logs each verb with the provider it was named, `install` puts an empty
program in a bin dir of the HOME's own, `login` on the terminal marks that provider logged in,
and `providers` lists `opencode` (OpenCode's own, which it calls OpenCode Console, free),
`zeta`, `mimo`, `anthropic` and `openai` by that mark.  The catalog is faked
too.  Nothing reads or writes the owner's ~/.agentkit or OpenCode's own home.
"""

import re
import unittest
from unittest.mock import patch

from test_a_long_models_list_says_what_it_hides import hidden
from test_config_matrix import DOWN, ENTER, ESC, Screen, highlighted
from test_provider_screen import (ADD, GIVE, ONE, PAGE, SHIPPED, TAKE, back, open_providers, pick,
                                  providers, subscriptions, title)
from agentkit import config, menu, terminal, usage

FAKE = r"""#!/usr/bin/env bash
echo "opencode $1 ${AGENTKIT_PROVIDER-}${AGENTKIT_ACCOUNT:+ $AGENTKIT_ACCOUNT}" >> "$HOME/verbs.log"
rows=("opencode"$'\t'"OpenCode Console"$'\t'"free" "zeta"$'\t'"Zeta Cloud"$'\t'"payg"
      "mimo"$'\t'"MiMo"$'\t'"payg" "anthropic"$'\t'"Anthropic"$'\t'"payg"
      "openai"$'\t'"OpenAI"$'\t'"payg")
case $1 in
  install) : > "$HOME/bin/opencode" && chmod +x "$HOME/bin/opencode" ;;
  login) [ -t 0 ] && echo "<opencode login on the terminal>" && : > "$HOME/in-$AGENTKIT_PROVIDER" ;;
  providers)
    for row in "${rows[@]}"; do [ -e "$HOME/in-${row%%$'\t'*}" ] && printf '%s\n' "$row"; done
    for row in "${rows[@]}"; do
      [ -e "$HOME/in-${row%%$'\t'*}" ] || printf '%s\t\n' "${row%$'\t'*}"
    done ;;
esac
exit 0
"""
CHILD = r"""
import os, shutil, sys
sys.path.insert(0, os.environ["MATRIX_REPO"])
from contextlib import closing
from pathlib import Path
from agentkit import config, menu, terminal, update, usage

home = Path(os.environ["HOME"])
(home / "bin").mkdir()
(home / "adapters").mkdir()
(home / "in-opencode").touch()
fake = home / "adapters" / "opencode.sh"
fake.write_text(%r)
fake.chmod(0o755)
os.environ["AGENTKIT_ADAPTER_DIR"] = str(home / "adapters")
config.harness_binary = lambda name: shutil.which(name, path=str(home / "bin")) or ""
config.catalog = lambda harness, cfg=None: [
    {"id": "opencode/rocket-1", "label": "Rocket 1", "efforts": ["high", "max"]},
    {"id": "opencode/zeta-free", "label": "Zeta Free", "efforts": ["none"]},
    {"id": "zeta/comet-2", "label": "Comet 2", "efforts": ["none"]},
    {"id": "mimo/mimo-v2.6-pro", "label": "MiMo V2.6 Pro", "efforts": ["none", "high"]},
    {"id": "anthropic/lyra-1", "label": "Lyra 1", "efforts": ["high"]},
    {"id": "openai/vega-1", "label": "Vega 1", "efforts": ["high"]}]
update.version = lambda harness: ""
update.agentkit_version = lambda: "abc1234"
update.agentkit_newer = lambda: ""
usage.account_reading = lambda prov, account=None: {"meters": [{"name": "weekly", "used": 20}]}
with closing(terminal.Keyboard()) as keyboard:
    menu.show_config(False, keyboard)
print("<left>", flush=True)
""" % (FAKE,)
THROUGH = ADD + " · OpenCode"


def listed(lines):
    """The open step's choices as drawn, each one's columns."""
    return [re.split(r"\s{2,}", line[4:].strip()) for line in lines[2:]
            if re.match(r"[ ›]   \S", line)]


def through(screen, where=lambda lines: "  model" in lines and listed(lines)):
    """`+ add`, then `another provider`, OpenCode's, its last row: the screen `where` accepts
    under it, by default once its models and providers are listed."""
    open_providers(screen)
    pick(screen, ENTER, ADD)
    screen.press(DOWN * 20, lambda lines: "› another provider" in lines)
    return screen.press(ENTER, lambda lines: title(lines) == THROUGH and where(lines))


def verbs(screen):
    return (screen.path.parent.parent / "verbs.log").read_text().splitlines()


class AddOpenCodeProvider(unittest.TestCase):
    def test_a_provider_is_logged_in_then_its_model_added_at_its_own_mode(self):
        screen = Screen(self, child=CHILD, text=ONE)
        lines = through(screen)
        # installed, since its program was nowhere; the models it runs now, then the rest
        self.assertEqual(verbs(screen), ["opencode install ", "opencode providers "])
        self.assertEqual(listed(lines), [["Rocket 1", "OpenCode"], ["Zeta Free", "OpenCode"],
                                         ["Zeta Cloud", "zeta", "log in"],
                                         ["MiMo", "mimo", "log in"],
                                         ["Anthropic", "anthropic", "log in"],
                                         ["OpenAI", "openai", "log in"]])
        # `/` finds in the list: what is typed after it, in a name or an id
        lines = screen.press(b"/clo", lambda lines: "  model  /clo" in lines)
        self.assertEqual(listed(lines), [["Zeta Cloud", "zeta", "log in"]])
        mark = len(screen.text())
        lines = screen.press(ENTER, lambda lines: "  model" in lines and "Comet 2" in str(lines))
        # logged in on the terminal given back for it, asked whether it has that login now,
        # then asked again: its model joins the list, highlighted
        self.assertEqual(verbs(screen)[2:], ["opencode login zeta", "opencode auth zeta",
                                             "opencode providers "])
        said = screen.text()[mark:]
        login = said.index("<opencode login on the terminal>")
        self.assertLess(said.index(GIVE), login)
        self.assertLess(login, said.index(TAKE, login))
        self.assertEqual(listed(lines)[2], ["Comet 2", "Zeta Cloud"])
        self.assertTrue(highlighted(lines).startswith("›   Comet 2"), lines)
        lines = screen.press(ENTER, lambda lines: "  effort" in lines)
        self.assertIn("  model   Comet 2 · Zeta Cloud", lines)
        self.assertEqual(listed(lines), [["none"]])
        screen.press(ENTER, lambda lines: title(lines) == PAGE)
        lines = back(screen)
        # by the name OpenCode gives it on its meter, its model under OpenCode
        self.assertEqual(providers(lines), ["Claude", "Zeta Cloud"])
        shown = [line.strip() for line in lines]
        self.assertTrue(shown[shown.index("OpenCode") + 1].startswith("Comet 2"), lines)
        saved = screen.saved()
        # priced by OpenCode: pay as you go, used only once every subscription runs ahead
        self.assertEqual(saved["providers"]["zeta"], {"mode": "payg", "name": "Zeta Cloud"})
        self.assertEqual(saved["models"]["comet"], {"harness": "opencode", "model": "zeta/comet-2",
                                                    "effort": "none", "provider": "zeta"})
        self.assertEqual(saved["defaults"], {"orchestrator": "opus", "workers": ["opus"]})
        screen.leave()

    def test_opencode_s_own_model_adds_with_no_login_and_second_subscription_signs_in_under_its_account(self):
        screen = Screen(self, child=CHILD, text=ONE)
        through(screen)
        # a model's name finds it first, before the provider of that name that needs a login:
        # OpenCode's own free DeepSeek beside DeepSeek's paid one
        lines = screen.press(b"/zeta", lambda lines: "  model  /zeta" in lines)
        self.assertEqual(listed(lines), [["Zeta Free", "OpenCode"],
                                         ["Zeta Cloud", "zeta", "log in"]])
        screen.press(ENTER, lambda lines: "  effort" in lines)
        screen.press(ENTER, lambda lines: title(lines) == PAGE)
        through(screen)
        screen.press(ENTER, lambda lines: "  effort" in lines)
        screen.press(DOWN + ENTER, lambda lines: title(lines) == PAGE)
        self.assertNotIn("opencode login opencode", verbs(screen))
        saved = screen.saved()
        # OpenCode's own provider, by the harness's name rather than the one OpenCode gives it
        self.assertEqual(saved["providers"]["opencode"], {"mode": "free", "name": "OpenCode"})
        self.assertEqual(saved["models"]["zeta-free"], {
            "harness": "opencode", "model": "opencode/zeta-free", "effort": "none",
            "provider": "opencode"})
        self.assertEqual(saved["models"]["rocket"]["effort"], "max")
        # MiMo is shipped: its table as it ships, whose mode its endpoint says
        lines = through(screen)
        self.assertEqual(listed(lines)[1][:2], ["Zeta Free", "OpenCode"])   # marked as added
        screen.press(DOWN * 3 + ENTER, lambda lines: "MiMo V2.6 Pro" in str(lines))
        screen.press(ENTER, lambda lines: "  effort" in lines)
        screen.press(ENTER, lambda lines: title(lines) == PAGE)
        self.assertEqual(screen.saved()["providers"]["mimo"], SHIPPED["providers"]["mimo"])
        # no meter for OpenCode's own models, which are free; `+ add` offers a second subscription
        # of a provider on OpenCode and signs it in under its own account
        lines = open_providers(screen)
        self.assertEqual(sorted(subscriptions(lines)), ["Claude", "MiMo"])
        _, offered = pick(screen, ENTER, ADD)
        self.assertEqual(offered, ["› Claude II", "  OpenCode II", "  MiMo II", "  ChatGPT",
                                   "  Muse", "  Grok", "  Gemini", "  another provider"])
        before_verbs, mark = len(verbs(screen)), len(screen.text())
        lines = screen.press(DOWN * 2 + ENTER,
                             lambda lines: title(lines) == PAGE and "MiMo II" in subscriptions(lines))
        accounts = screen.saved()["providers"]["mimo"]["accounts"]
        self.assertEqual((len(accounts), accounts[0]), (2, "default"))
        second = accounts[1]
        self.assertTrue(second and second != "default", accounts)
        self.assertEqual(verbs(screen)[before_verbs:before_verbs + 3],
                         ["opencode login-end mimo", f"opencode login mimo {second}",
                          f"opencode auth mimo {second}"])
        said = screen.text()[mark:]
        login = said.index("<opencode login on the terminal>")
        self.assertLess(said.index(GIVE), login)
        self.assertLess(login, said.index(TAKE, login))
        back(screen)
        screen.leave()

    def test_the_name_an_older_add_gave_opencode_s_own_provider_reads_and_saves_as_opencode(self):
        older = ONE + ('\n[providers.opencode]\nmode = "subscription"\nname = "OpenCode Console"\n'
                       '\n[models.rocket]\nharness = "opencode"\nmodel = "opencode/rocket-1"\n'
                       'effort = "high"\nprovider = "opencode"\n')
        screen = Screen(self, child=CHILD, text=older)
        self.assertEqual(sorted(subscriptions(open_providers(screen))), ["Claude", "OpenCode"])
        lines = through(screen)
        self.assertEqual(listed(lines)[1][:2], ["Zeta Free", "OpenCode"])
        screen.press(DOWN + ENTER, lambda lines: "  effort" in lines)
        screen.press(ENTER, lambda lines: title(lines) == PAGE)
        self.assertEqual(screen.saved()["providers"]["opencode"],
                         {"mode": "subscription", "name": "OpenCode"})
        back(screen)
        screen.leave()

    def test_a_model_opencode_pays_for_stays_payg_whatever_its_provider_table_says(self):
        screen = Screen(self, child=CHILD, text=ONE)
        for provider in ("anthropic", "openai"):          # each logged in on a paid key
            (screen.path.parent.parent / f"in-{provider}").touch()
        # Claude's table the config holds, then Codex's as it ships: their plans pay for no
        # call OpenCode makes
        for at in (2, 3):
            through(screen)
            screen.press(DOWN * at + ENTER, lambda lines: "  effort" in lines)
            screen.press(ENTER, lambda lines: title(lines) == PAGE)
        saved = screen.saved()
        self.assertEqual(saved["providers"]["anthropic"], {"mode": "subscription"})
        self.assertEqual(saved["providers"]["openai"], SHIPPED["providers"]["openai"])
        self.assertEqual(saved["models"]["lyra"], {
            "harness": "opencode", "model": "anthropic/lyra-1", "effort": "high",
            "provider": "anthropic", "mode": "payg"})
        self.assertEqual(saved["models"]["vega"]["mode"], "payg")
        # so neither is picked while a subscription runs behind pace
        self.assertEqual(usage.pick_order(saved, {}, list(saved["models"]), quiet=True), ["opus"])
        back(screen)
        screen.leave()

    def test_esc_lets_a_find_go_then_goes_back_a_list_at_a_time_with_nothing_added(self):
        screen = Screen(self, child=CHILD, text=ONE, rows=9)
        before = screen.path.read_bytes()
        # a list longer than the screen says it can be found in, on its first model
        self.assertEqual(through(screen)[-1], "  ↑↓←→ move   ⏎ open   / find   esc back")
        lines = screen.press(b"/zz", lambda lines: "nothing here holds zz" in lines[-3])
        self.assertEqual(listed(lines), [])
        lines = screen.press(ESC, lambda lines: "  model" in lines and "/ find" in lines[-1])
        # a click on `/ find` finds as `/` does
        screen.click(lines[-1].index("/ find") + 1, len(lines),
                     lambda lines: "  model  /" in lines)
        screen.press(ESC, lambda lines: "  model" in lines and "/ find" in lines[-1])
        screen.press(ESC, lambda lines: title(lines) == ADD)     # back one list
        screen.press(ESC, lambda lines: title(lines) == PAGE)
        self.assertEqual(screen.path.read_bytes(), before)
        back(screen)
        screen.leave()

    def test_a_list_past_the_screen_counts_its_rows_out_of_view(self):
        named = lambda lines: [row[0] for row in listed(lines)]
        every = ["Rocket 1", "Zeta Free", "Zeta Cloud", "MiMo", "Anthropic", "OpenAI"]
        screen = Screen(self, child=CHILD, text=ONE, rows=10)
        lines = through(screen)
        for name in every:
            self.assertIn(name, highlighted(lines))
            first, *others = map(every.index, named(lines))
            self.assertEqual(hidden(lines), (first, len(every) - first - len(others) - 1), lines)
            lines = screen.through(DOWN)
        short = Screen(self, child=CHILD, text=ONE, rows=9)      # one line, the one typed in
        through(short)
        short.press(ENTER, lambda lines: "  effort" in lines)
        short.press(b"/zz", lambda lines: "  effort  /zz" in lines and "holds zz" in lines[-3])
        # the pointer on the last row shown, whose longer key line wraps, and a click whose note
        # takes lines of the page: the row stays shown, and the count with it
        alone = CHILD.replace("menu.show_config(False, keyboard)", "keyboard.take(); "
                              "menu.config_add(config.load(), keyboard, 'opencode')")
        narrow = Screen(self, child=alone, text=ONE, rows=12, cols=40)
        lines = narrow.frame(lambda lines: "↓ 3 more" in str(lines))
        self.assertEqual(named(lines), every[:3])
        lines = narrow.press(b"\x1b[<35;7;6M", lambda lines: "›   Zeta Cloud" in str(lines))
        self.assertEqual((named(lines), hidden(lines)), (every[:3], (0, 3)))
        # one line for the page, its heading off it: what is typed after `/` shows once two fit
        found = Screen(self, child=alone, text=ONE, rows=8, cols=40)
        found.frame(lambda lines: "↓ 5 more" in lines[1])
        found.press(b"/e", lambda lines: "  model  /e" in lines)
        efforts = ["none", "low", "medium", "high", "xhigh", "max"]
        taken = Screen(self, rows=13, child=alone.replace('["high", "max"]', str(efforts)), text=ONE + (
            '[models.rocket]\nharness = "opencode"\nprovider = "opencode"\n'
            'model = "opencode/rocket-1"\nlabel = "Rocket 1"\neffort = "medium"\n'))
        taken.frame(lambda lines: "Rocket 1" in str(lines))
        taken.press(ENTER, lambda lines: "  effort" in lines)
        lines = taken.press(b"\x1b[<0;7;7M\x1b[<0;7;7m", lambda lines: "already" in str(lines))
        self.assertEqual((named(lines), hidden(lines)), (efforts[:3], (0, 3)))

    def test_esc_while_opencode_s_list_is_asked_goes_back_one_list(self):
        held = CHILD.replace("update.version =", "import threading\n"
                             "config.catalog = lambda *_: threading.Event().wait()\n"
                             "update.version =")
        screen = Screen(self, child=held, text=ONE)
        through(screen, lambda lines: any("reading the models opencode offers" in line
                                          for line in lines))
        screen.press(ESC, lambda lines: title(lines) == ADD)

    def test_clicking_enter_key_logs_in_opens_and_adds_and_restores_hidden_highlight(self):
        screen = Screen(self, child=CHILD, text=ONE)
        through(screen)
        lines = screen.press(DOWN * 2, lambda lines: "⏎ log in" in lines[-1])
        lines = screen.click(lines[-1].index("⏎ log in") + 1, len(lines),
                             lambda lines: "Comet 2" in str(lines) and "⏎ open" in lines[-1])
        self.assertTrue(highlighted(lines).startswith("›   Comet 2"), lines)
        col, row = lines[-1].index("⏎ open") + 1, len(lines)
        # pointer onto the key line hides the highlight; the first click there only brings it back
        screen.press(f"\x1b[<35;{col};{row}M".encode(),
                     lambda lines: not any(line.startswith("›") for line in lines))
        lines = screen.click(col, row, lambda lines: any(line.startswith("›") for line in lines))
        self.assertIn("  model", lines)
        self.assertNotIn("  effort", lines)
        lines = screen.click(col, row, lambda lines: "  effort" in lines and "⏎ add" in lines[-1])
        screen.click(lines[-1].index("⏎ add") + 1, len(lines), lambda lines: title(lines) == PAGE)
        self.assertEqual(screen.saved()["models"]["comet"]["model"], "zeta/comet-2")
        back(screen)
        screen.leave()

    def test_clicking_ascii_enter_key_opens_and_adds(self):
        screen = Screen(self, child=CHILD, text=ONE, env={"LANG": "C", "LC_ALL": "C"})
        screen.press(b"", lambda lines: "Subscriptions" in str(lines))
        screen.press(DOWN * 2, lambda lines: "> Subscriptions" in str(lines))
        screen.press(ENTER, lambda lines: "+ add a subscription" in str(lines))
        screen.press(DOWN, lambda lines: "> + add a subscription" in lines)
        screen.press(ENTER, lambda lines: "another provider" in str(lines))
        screen.press(DOWN * 20, lambda lines: "> another provider" in lines)
        lines = screen.press(ENTER, lambda lines: "  model" in lines and "enter open" in lines[-1])
        lines = screen.click(lines[-1].index("enter open") + 1, len(lines),
                             lambda lines: "  effort" in lines and "enter add" in lines[-1])
        screen.click(lines[-1].index("enter add") + 1, len(lines),
                     lambda lines: "+ add a subscription" in str(lines))
        self.assertEqual(screen.saved()["models"]["rocket"]["model"], "opencode/rocket-1")
        screen.press(ESC, lambda lines: "> Subscriptions" in str(lines))
        screen.leave()

    def test_failed_refresh_after_login_keeps_its_error(self):
        cfg = {"models": {"plain": {"harness": "claude", "model": "claude-plain",
                                    "provider": "anthropic", "effort": "high"}},
               "providers": {"anthropic": {"mode": "subscription"}}}
        unlogged = [("acme", "Acme", "", "key")]
        logged = [("acme", "Acme", "payg", "key")]

        def run(providers_side_effect, catalog_side_effect, keys):
            frames = []
            def draw(title, body, keys, *, places, **kwargs):
                frames.append(body)
                return places
            with (patch.object(config, "catalog", side_effect=catalog_side_effect),
                  patch.object(config, "forget_catalog"),
                  patch.object(config, "listed_providers", side_effect=providers_side_effect),
                  patch.object(menu, "waited", side_effect=lambda work, *a, **kw: work()),
                  patch.object(menu, "_adapter_verbs", return_value=""),
                  patch.object(menu.motion.Clock, "wait", return_value=None),
                  patch.object(terminal, "layout_width", return_value=100),
                  patch.object(terminal, "height", return_value=40),
                  patch.object(terminal, "styled", side_effect=lambda text, *a, **kw: text),
                  patch.object(terminal, "frame", side_effect=draw),
                  patch.object(terminal, "read_key", side_effect=keys)):
                menu.config_add(cfg, None, "opencode")
            return " ".join(frames[-1])

        # failed provider refresh keeps its error even across a redraw (None)
        shown = run([unlogged, config.Error("provider refresh timed out")],
                    lambda *a, **kw: [],
                    [terminal.Key("enter"), None, terminal.Key("eof")])
        self.assertIn("config: provider refresh timed out", shown)
        self.assertNotIn("is not logged in", shown)

        # the next key has it asked again: a service slow to start never reads as an empty list
        shown = run([config.Error("provider list timed out"), unlogged],
                    lambda *a, **kw: [{"id": "acme/one", "label": "One", "efforts": ["none"]}],
                    [terminal.Key("down"), terminal.Key("eof")])
        self.assertIn("Acme", shown)

        # a redraw (None) before that key leaves the catalog's one ask for when a provider is ready
        shown = run([config.Error("provider list timed out"), logged],
                    [[{"id": "acme/one", "label": "One", "efforts": ["none"]}]],
                    [None, terminal.Key("down"), terminal.Key("eof")])
        self.assertIn("One", shown)

        # failed catalog refresh after login keeps its error instead of "lists no model"
        shown = run([unlogged, logged],
                    [config.Error("catalog refresh timed out")],
                    [terminal.Key("enter"), terminal.Key("eof")])
        self.assertIn("config: catalog refresh timed out", shown)
        self.assertNotIn("lists no model", shown)

        # successful refresh still reporting no mode keeps the "is not logged in" note
        shown = run([unlogged, unlogged],
                    lambda *a, **kw: [],
                    [terminal.Key("enter"), terminal.Key("eof")])
        self.assertIn("Acme is not logged in; nothing added", shown)


if __name__ == "__main__":
    unittest.main()
