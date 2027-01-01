"""install.sh asks one question, and one provider finishes the install.

On a machine with none of the harnesses installed, a terminal run asks once which
subscriptions the person has -- those whose program's adapter is present, or all --
and only those programs go in.  With some harnesses already installed and others
missing, it asks about the missing ones with [none], keeping the installed ones and
adding any chosen after them; with every offered program installed, or with no
terminal, it asks nothing.

Offline: section (3) of the real install.sh, run against fixture adapters and a
fixture PATH, with the answer on stdin.  The runs that look at the question
itself hold a pty, because `read -p` shows its prompt only on a terminal.  No
package, no network, no real harness, no HOME outside the fixture.
"""

import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import subprocess
import tempfile
import sys
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config

# Program name -> adapter file stem: grokbuild's binary is grok, and an answer may
# name the program.
ADAPTERS = (("claude", "claude"), ("codex", "codex"), ("muse", "muse"),
            ("grok", "grokbuild"), ("opencode", "opencode"), ("agy", "antigravity"))

# A harness that is never logged in, in the shape the real adapters answer a
# login probe with: one line saying so and the command, on a failing exit.
FAKE_ADAPTER = """#!/bin/sh
# /bin/sh, not env bash: the slice runs on a fixture PATH with no shell on it.
echo "{stem} $1" >>"$FAKE_ADAPTER_LOG"
case $1 in
  install) echo "{stem}: installed" ;;
  login) echo "{stem}: not logged in; run \\`{stem} login\\` in a terminal"; exit 1 ;;
  *) echo "fake adapter: no $1" >&2; exit 2 ;;
esac
"""


class InstallQuestion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-install-question-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.adapters = self.root / "repo" / "adapters"
        self.adapters.mkdir(parents=True)
        self.bindir = self.root / "bin"
        self.bindir.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.log = self.root / "adapter.log"
        # The slice needs tr for the answer's case and whitespace.  Nothing else is
        # on PATH, so no real harness, gh or tailscale -- all present on a developer
        # box -- is in reach of the slice.
        for tool in ("tr",):
            target = shutil.which(tool)
            self.assertIsNotNone(target, f"no {tool} on this box")
            (self.bindir / tool).symlink_to(target)
        self.bash = shutil.which("bash")
        self.assertIsNotNone(self.bash, "no bash on this box")

    def adapter(self, stem):
        path = self.adapters / f"{stem}.sh"
        path.write_text(FAKE_ADAPTER.format(stem=stem))
        path.chmod(0o755)

    def binary(self, name):
        """A harness binary on PATH, so the box counts as having that harness."""
        path = self.bindir / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)

    def child_env(self):
        # a UTF-8 locale, as a newcomer's terminal has, where more than ASCII is a space
        return {**os.environ, "HOME": str(self.home), "PATH": str(self.bindir),
                "FAKE_ADAPTER_LOG": str(self.log), "LC_ALL": "C.UTF-8"}

    def slice_script(self, start, end, tty):
        """Section (3) of the real install.sh."""
        source = (REPO / "install.sh").read_text()
        begin = source.index(start)
        block = source[begin:source.index(end, begin + 1)]
        helpers = "".join(f"{line}\n" for line in source.splitlines()
                          if line.startswith(("have() ", "program() ", "sign_in() ")))
        return (
            "set -euo pipefail\n"
            f"REPO={shlex.quote(str(self.root / 'repo'))}\n"
            f"INSTALL_RERUN={shlex.quote(str(self.root / 'repo/install.sh'))}\n"
            f"AK={shlex.quote(str(self.home / '.agentkit'))}\n"
            "ROLE=server\nSANDBOX=0\nOS=Linux\n"
            f"TTY={tty}\n"
            f"{helpers}"
            f"{source[source.index('shell_quote() {'):source.index('# Keep how this')]}"
            "note() { echo \"note: $*\" >&2; }\n"
            f"{block}"
            "\nprintf 'pending:\\n%s' \"${pending:-}\"\n"
        )

    def run_slice(self, start, end, tty, answer):
        script = self.slice_script(start, end, tty)
        return subprocess.run([self.bash, "-c", script], input=answer,
                              capture_output=True, text=True, env=self.child_env(),
                              cwd=str(self.root))

    def run_harnesses(self, tty, answer):
        return self.run_slice("# --- (3) the harnesses", "\n# --- (3b)", tty, answer)

    def run_harnesses_pty(self, answer, tty=1, limit=10.0):
        """Section (3) with a terminal on stdin and stdout, playing the answer.

        `read -p` shows its prompt only on a terminal, so a pipe-driven run can
        never see the question; this one reads it off the pty.  `answer` goes
        down with the first output -- the pty holds it until the read -- or not
        at all when None.  Returns (returncode, output); a run still going at
        `limit` seconds is killed.
        """
        script = self.slice_script("# --- (3) the harnesses", "\n# --- (3b)", tty)
        master, slave = pty.openpty()
        proc = subprocess.Popen([self.bash, "-c", script], stdin=slave, stdout=slave,
                                stderr=slave, env=self.child_env(), cwd=str(self.root))
        os.close(slave)
        self.addCleanup(proc.kill)
        out, sent, started = bytearray(), answer is None, time.monotonic()
        try:
            while True:
                if time.monotonic() - started > limit:
                    proc.kill()
                    break
                ready, _, _ = select.select([master], [], [], 0.05)
                if ready:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    out += chunk
                    if not sent:
                        try:
                            os.write(master, answer.encode())
                        except OSError:
                            pass
                        sent = True
                elif proc.poll() is not None:
                    break
        finally:
            os.close(master)
        return proc.wait(timeout=10), out.decode("utf-8", "replace")

    def calls(self):
        if not self.log.exists():
            return []
        return self.log.read_text().splitlines()

    def all_adapters(self):
        for _, stem in ADAPTERS:
            self.adapter(stem)

    # --- the question ------------------------------------------------------

    def test_question_lists_the_adapters_present(self):
        # Over a pty: `read -p` shows its prompt only on a terminal, so a pipe
        # run would match the adapters' own echoes instead of the question.  The
        # names are the ones every screen gives the subscriptions, in their order.
        self.all_adapters()
        rc, question = self.run_harnesses_pty("all\n")
        self.assertEqual(rc, 0, question)
        names = list(config.NAMES.values())
        self.assertIn(f"Which subscriptions do you have ({', '.join(names)}, or all)? [all] ",
                      question)
        self.assertEqual(len(self.calls()), 12)
        # An adapter file that is not there is not offered.
        (self.adapters / "muse.sh").unlink()
        self.log.unlink()
        rc, question = self.run_harnesses_pty("all\n")
        self.assertEqual(rc, 0, question)
        names.remove(config.NAMES["meta"])
        self.assertIn(f"Which subscriptions do you have ({', '.join(names)}, or all)? [all] ",
                      question)
        self.assertNotIn("muse install", self.calls())
        self.assertNotIn("muse login", self.calls())
        self.assertEqual(len(self.calls()), 10)

    def test_all_selects_every_adapter_present(self):
        self.all_adapters()
        proc = self.run_harnesses(tty=1, answer="all\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sorted(self.calls()),
                         sorted(f"{stem} {verb}" for _, stem in ADAPTERS
                                for verb in ("install", "login")))
        # ... and only the adapters present.
        (self.adapters / "codex.sh").unlink()
        self.log.unlink()
        proc = self.run_harnesses(tty=1, answer="all\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("codex install", self.calls())
        self.assertNotIn("codex login", self.calls())
        self.assertEqual(len(self.calls()), 10)

    def test_single_choice_installs_only_it(self):
        self.all_adapters()
        proc = self.run_harnesses(tty=1, answer="grok\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.calls(), ["grokbuild install", "grokbuild login"])
        # The answer is read forgivingly: case and whitespace, even inside a
        # program's name, do not change which harness it names.
        self.log.unlink()
        proc = self.run_harnesses(tty=1, answer="  Co dex\t\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.calls(), ["codex install", "codex login"])

    def test_names_parted_by_commas_install_each_once_in_the_question_order(self):
        self.all_adapters()
        for answer, stems in (("ChatGPT, Grok\n", ["codex", "grokbuild"]),
                              (" grok,Claude , co dex,GROK,\n", ["claude", "codex", "grokbuild"])):
            self.log.unlink(missing_ok=True)
            proc = self.run_harnesses(tty=1, answer=answer)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(self.calls(), [f"{s} {v}" for s in stems for v in ("install", "login")])

    def test_one_part_naming_nothing_installs_nothing_and_is_named(self):
        self.all_adapters()
        for answer, named in (("Claude, vim\n", "vim"), (",\n", ""), (",Claude, Grok\n", ""),
                              ("Claude,,Grok\n", ""), ("Claude,  , Grok\n", "")):
            proc = self.run_harnesses(tty=1, answer=answer)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(self.calls(), [])
            self.assertIn(f"'{named}' is not one of", proc.stderr)

    def test_empty_answer_installs_everything_present(self):
        self.all_adapters()
        proc = self.run_harnesses(tty=1, answer="\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(len(self.calls()), 12)

    def test_ending_input_installs_nothing(self):
        # Ctrl-D, even after a name typed, ends input without a choice: Enter alone
        # takes the default.
        self.all_adapters()
        for answer in ("\x04", "grok\x04\x04"):
            rc, out = self.run_harnesses_pty(answer)
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.calls(), [])
            self.assertIn("no answer; installing nothing", out)

    def test_unknown_answer_installs_nothing(self):
        # A space inside a subscription's name makes it no name, and one that is not
        # ASCII any name.
        self.all_adapters()
        for answer in ("vim", "Chat GPT", "Co\u2003dex", "a\u2009ll",
                       "none", "other:", "other:none", "other:all", "1:", "1:none", "1:all"):
            proc = self.run_harnesses(tty=1, answer=f"{answer}\n")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(self.calls(), [])
            self.assertIn(f"'{answer.lower()}' is not one of", proc.stderr)

    def test_installed_harnesses_ask_about_missing_ones(self):
        # With some harnesses on PATH, a terminal run asks about the missing ones
        # with [none]; Enter keeps what is installed -- those are checked and logged
        # in -- and adds none unasked.
        self.all_adapters()
        self.binary("claude")
        self.binary("grok")
        rc, out = self.run_harnesses_pty("\n")
        self.assertEqual(rc, 0, out)
        self.assertIn(
            "Which other subscriptions do you have (ChatGPT, Muse, Gemini, MiMo, or all)? [none] ",
            out,
        )
        self.assertEqual(self.calls(), ["claude install", "claude login",
                                        "grokbuild install", "grokbuild login"])

    def test_the_closing_list_looks_at_each_installed_login_once(self):
        # With no terminal that one look is the install's only one and shows the adapter's own
        # words; after a terminal's sign-in only the list is new.
        self.all_adapters()
        self.binary("claude")
        self.binary("grok")
        (self.adapters / "claude.sh").write_text(
            '#!/bin/sh\necho "claude $1" >>"$FAKE_ADAPTER_LOG"\necho "claude: already logged in"\n')
        for tty in (0, 1):
            with self.subTest(tty=tty):
                self.log.unlink(missing_ok=True)
                if not tty:
                    proc = self.run_harnesses(tty, "")
                    self.assertEqual((proc.returncode, self.calls()), (0, []), proc.stderr)
                proc = self.run_slice("# --- (i) what this run", "# Derive the closing mode", tty, "")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(self.calls(), ["claude login", "grokbuild login"])
                report, _, pending = proc.stdout.partition("pending:\n")
                self.assertEqual(report, "" if tty else "claude: already logged in\n"
                                 "grokbuild: not logged in; run `grokbuild login` in a terminal\n")
                self.assertEqual([line.split(" -- ")[0] for line in pending.splitlines()
                                  if " login -- run " in line], ["  grok login"])

    def test_an_install_with_one_program_in_asks_about_the_others(self):
        self.all_adapters()
        self.binary("claude")
        prompt = ("Which other subscriptions do you have "
                  "(ChatGPT, Muse, Grok, Gemini, MiMo, or all)? [none] ")
        question_order = ["claude", "codex", "muse", "grokbuild", "antigravity", "opencode"]
        cases = (
            ("\n", ["claude"], None),
            ("ChatGPT, grok\n", ["claude", "codex", "grokbuild"], None),
            ("all\n", question_order, None),
            ("none\n", ["claude"], False),
            ("\x04", ["claude"], None),
            ("grok\x04\x04", ["claude"], None),
            ("claude\n", ["claude"], True),
            ("ChatGPT, vim\n", ["claude"], True),
        )
        for answer, stems, expect_bad in cases:
            with self.subTest(answer=answer):
                self.log.unlink(missing_ok=True)
                rc, out = self.run_harnesses_pty(answer)
                self.assertEqual(rc, 0, out)
                self.assertIn(prompt, out)
                self.assertEqual(
                    self.calls(),
                    [f"{s} {v}" for s in stems for v in ("install", "login")],
                )
                if expect_bad is False:
                    self.assertNotIn("is not one of", out)
                elif expect_bad is True:
                    self.assertIn("is not one of", out)

    def test_all_installed_skips_the_question(self):
        self.all_adapters()
        for bin_name, _ in ADAPTERS:
            self.binary(bin_name)
        rc, out = self.run_harnesses_pty(None)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("subscriptions do you have", out)
        self.assertEqual(
            self.calls(),
            [f"{s} {v}" for s in ("claude", "codex", "muse", "grokbuild", "antigravity", "opencode")
             for v in ("install", "login")],
        )

    def test_rerun_after_failed_install_offers_the_missing_program(self):
        # A first run answers `all` where grokbuild's install fails and leaves no `grok`.
        # The rerun lists Grok in its question so answering `grok` installs and logs it in.
        chmod_bin = shutil.which("chmod")
        self.assertIsNotNone(chmod_bin, "no chmod on this box")
        chmod = shlex.quote(chmod_bin)
        for bin_name, stem in ADAPTERS:
            path = self.adapters / f"{stem}.sh"
            if stem == "grokbuild":
                install_cmd = 'echo "grokbuild: install failed" >&2; exit 1'
            else:
                target = shlex.quote(str(self.bindir / bin_name))
                install_cmd = f"printf '#!/bin/sh\\nexit 0\\n' >{target} && {chmod} +x {target}"
            path.write_text(
                "#!/bin/sh\n"
                f'echo "{stem} $1" >>"$FAKE_ADAPTER_LOG"\n'
                "case $1 in\n"
                f"  install) {install_cmd} ;;\n"
                f'  login) echo "{stem}: not logged in"; exit 1 ;;\n'
                "esac\n"
            )
            path.chmod(0o755)
        rc, out = self.run_harnesses_pty("all\n")
        self.assertEqual(rc, 0, out)
        self.assertFalse((self.bindir / "grok").exists())
        self.assertTrue((self.bindir / "claude").exists())
        self.adapter("grokbuild")
        self.log.unlink()
        rc, out = self.run_harnesses_pty("grok\n")
        self.assertEqual(rc, 0, out)
        self.assertIn("Which other subscriptions do you have (Grok, or all)? [none] ", out)
        self.assertEqual(
            self.calls(),
            [f"{s} {v}" for s in ("claude", "codex", "muse", "antigravity", "opencode", "grokbuild")
             for v in ("install", "login")],
        )

    def test_a_file_it_cannot_run_is_no_harness(self):
        # The adapter runs the harness's file, so one of its name that cannot run is none.
        self.all_adapters()
        self.binary("claude")
        (self.bindir / "claude").chmod(0o644)
        rc, out = self.run_harnesses_pty("codex\n")
        self.assertEqual(rc, 0, out)
        self.assertIn("Which subscription", out)
        self.assertEqual(self.calls(), ["codex install", "codex login"])

    # --- no terminal -------------------------------------------------------

    def test_non_interactive_asks_nothing_and_lists_the_commands(self):
        # Over a pty too: with no one to ask for, no prompt goes out even where
        # one could be shown.
        self.all_adapters()
        rc, out = self.run_harnesses_pty(None, tty=0)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("Which subscription", out)
        self.assertEqual([call for call in self.calls() if call.endswith(" install")], [])
        for _, stem in ADAPTERS:
            self.assertIn(f"{stem} login", self.calls())
            self.assertIn(f"run `{stem} login` in a terminal", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
