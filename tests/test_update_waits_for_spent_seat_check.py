"""A spent seat check holds its harness's upgrade till that window resets. Offline, fake clock."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, orch, update, usage

T, HOUR = 1_000_000.0, update.ASK_EVERY
RESET = T + 5 * HOUR    # within the day RETRY_AFTER would wait
MANIFEST = '[update]\nversion = ["{0}", "--version"]\nupgrade = ["{0}", "upgrade"]\n' \
           'revert = ["{0}", "install", "{{version}}"]\nlatest = ["{0}", "latest"]\n'
HARNESS = """#!/bin/sh
at={root}/$(basename "$0"); case "$1" in --version) cat "$at.installed" ;;
  latest) cat "$at.released" ;; install) echo "$2" >"$at.installed" ;;
  upgrade) echo upgrade >>"$at.calls"; cp "$at.released" "$at.installed" ;; esac
"""
# as tests/acceptance.sh and smoke.sh leave them: failed labels, spent ones and their resets
LIVE = """cat {root}/failed >>"$AK_LIVE_FAILED"; cat {root}/spent >>"$AK_LIVE_FAILED.spent"
cat {root}/until >>"$AK_LIVE_FAILED.spent-until"; exit "$(cat {root}/exit)"
"""
UPGRADING = "{} 1.0.0 is behind {}: upgrading it in the background"
WAITS = "{} 1.0.0 is behind {}: waits for its spent window until " + usage._format_clock(RESET)
FAILED = "WARN the background upgrade of acme failed:"


class WaitsForSpentSeatCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-spent-seat-check-")
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        names = ("acme", "beta")
        self.write(**{"agentkit/tests/live.sh": LIVE.format(root=root)},
                   **{f"adapters/{name}.toml": MANIFEST.format(name) for name in names},
                   **{f"bin/{name}": HARNESS.format(root=root) for name in names},
                   **{f"{name}.{kind}": release for name in names
                      for kind, release in (("installed", "1.0.0"), ("released", "2.0.0"))},
                   exit="0", failed="", spent="6h acme", until=f"6h acme\t{RESET}")
        cfg = {"models": {f"{name}-model": {"harness": name, "provider": "acme"} for name in names},
               "providers": {"acme": {}}}
        self.dirty, self.now, stack = "", T, ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(root), "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
            config.ADAPTER_DIR_ENV: str(root / "adapters")}))
        stack.enter_context(patch.multiple(config, REPO=root / "agentkit", load=lambda: cfg, **{
            name: root / ".agentkit" / name.lower()
            for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE")}))
        stack.enter_context(patch.multiple(
            update, working_sessions=lambda *_a, **_kw: [], update_self=lambda: 0,
            start=update.background, left_as_is=lambda: self.dirty,
            time=Mock(wraps=time, time=lambda: self.now)))
        stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        config.ensure_dirs()
        self.asked = config.STATE / "harness-latest.json"
        self.asked.write_text(json.dumps({"acme": {"found": "2.0.0"},
                                          "beta": {"asked": T, "found": "2.0.0"}}))
        self.until = config.STATE / update.HARNESS_GATES / "acme" / "spent_until"

    def write(self, **files):
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(f"{text}\n")
            (self.root / name).chmod(0o755)

    def tick(self, now, log=None):
        said, self.now = [], now
        update.keep_current(log or said.append, now=now)
        return said

    def test_bad_utf8_on_another_line_cannot_hide_a_skipped_seat_check(self):
        self.write(**{"agentkit/tests/live.sh": r"""
printf '6h acme\n\377\n' >"$AK_LIVE_FAILED.spent"
printf '\377\n6h beta\n' >"$AK_LIVE_FAILED.skipped"
"""})
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(update.main([]), 1)
        for name in ("acme", "beta"):
            self.assertIn(f"6h {name}", err.getvalue())
            self.assertEqual((self.root / f"{name}.installed").read_text(), "1.0.0\n")

    def test_damaged_failure_labels_cannot_prove_a_standing_fault(self):
        self.write(spent="", exit="1")
        (self.root / "failed").write_bytes(b"6d\n6h acme\xff\n")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(update.main([]), 1)
        self.assertEqual((self.root / "acme.installed").read_text(), "1.0.0\n")

    def test_a_spent_seat_check_waits_for_its_reset_then_retries_once(self):
        self.assertEqual(self.tick(T), [UPGRADING.format("acme", "2.0.0")])
        self.assertEqual((self.tick(T + 180)[0], self.until.read_text()), (FAILED, f"{RESET:.0f}"))
        # it waits, said once, and another harness moves in that tick
        self.assertEqual(self.tick(T + HOUR), [WAITS.format("acme", "2.0.0"),
                                               UPGRADING.format("beta", "2.0.0")])
        self.assertEqual(self.tick(T + HOUR + 180)[0], "the background upgrade of beta:")
        self.assertEqual(self.tick(T + 2 * HOUR), [])
        # its reset starts it again, its day not up, once the checkout is main again
        self.dirty = "dirty"
        self.assertTrue(self.tick(RESET)[0].endswith("not dirty: its gates test it"))
        self.dirty = ""
        self.write(failed="6h acme", spent="", until="", exit="1")     # red, but not spent
        self.assertEqual(self.tick(RESET + HOUR), [UPGRADING.format("acme", "2.0.0")])
        self.assertEqual(self.tick(RESET + HOUR + 180)[0], FAILED)
        self.assertEqual(self.tick(RESET + 2 * HOUR), [])              # its day, not its reset
        self.assertEqual((self.root / "acme.calls").read_text(), "upgrade\n" * 2)

    def test_a_newer_release_waits_too_and_a_manual_update_that_passes_clears_it(self):
        update._write_state(self.until, f"{RESET:.0f}")
        self.write(**{"acme.released": "2.0.1"})
        self.asked.write_text(json.dumps({"acme": {"found": "2.0.1", "tried": "2.0.0",
                                                   "started": T}}))
        with self.assertRaises(OSError):
            self.tick(T + HOUR, log=Mock(side_effect=OSError))
        self.assertEqual(self.tick(T + HOUR), [WAITS.format("acme", "2.0.1")])
        self.assertEqual(update.background("acme"), 0)     # started just before it was spent
        self.assertFalse((self.root / "acme.calls").exists())
        self.write(spent="", until="")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(update.main([]), 0)
        self.assertEqual(((self.root / "acme.installed").read_text(), self.until.exists()),
                         ("2.0.1\n", False))

    def test_odd_state_files_read_as_none_and_are_never_written_through(self):
        (other := self.root / "unrelated").write_text("mine\n")
        for name, held, odd in ((n, h, o) for n in ("acme", "acme.beta") for h in (0, 1) for o in (
                "dir", "dirlink", "fifo", "soon", "nan", "inf", "1e400", "1e300", "symlink", "pipe",
                "link", "toolong")):
            with self.subTest(name=name, held=held, odd=odd), \
                    patch.object(config, "STATE", Path(tempfile.mkdtemp(dir=self.root))):
                path = (config.STATE / f"upgrade-{name}-spent-held" if held
                        else config.STATE / update.HARNESS_GATES / name / "spent_until")
                said, stale = [], path.with_suffix(".tmp")      # beside it, what `_put` writes
                path.parent.mkdir(parents=True, exist_ok=True)
                {"dir": lambda: (path.mkdir(), (path / other.name).write_text("mine\n")),
                 "dirlink": lambda: path.symlink_to(self.root), "fifo": lambda: os.mkfifo(path),
                 "toolong": lambda: path.symlink_to("x" * 300),     # it cannot even look there
                 "pipe": lambda: os.mkfifo(stale), "symlink": lambda: stale.symlink_to(other),
                 "link": lambda: os.link(other, stale)}.get(odd, lambda: path.write_text(odd))()
                self.assertEqual(update._spent_until(name), 0)
                for _ in range(2):
                    self.assertTrue(update._waits_for_spent(name, "1.0.0", "2.0.0", RESET,
                                                            said.append))
                self.assertEqual(said[0], WAITS.format(name, "2.0.0"))
                update._write_state(path, f"{RESET:.0f}")
                kept = odd in ("dir", "dirlink", "toolong")     # written around, never into or over
                self.assertEqual((update._read_regular(path), len(said)),
                                 (None if kept else f"{RESET:.0f}", 1 + (held and kept)))
                self.assertFalse(update._waits_for_spent(name, "1.0.0", "2.0.0", 0, print))
                self.assertFalse(held and path.is_symlink())    # its cleanup takes a link away
                self.assertEqual(other.read_text(), "mine\n")
                if odd == "dir":
                    self.assertEqual((path / other.name).read_text(), "mine\n")


if __name__ == "__main__":
    unittest.main()
