"""A damaged earlier result or a full log cannot strand a failed retry (offline)."""

import codecs, errno, io, locale, os, subprocess, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.relaunch import relaunched
from test_capacity_resume_owner import GOOD_ROUND, CapacityResumeOwner
from agentkit import config, gitcall, handback, host, orch, record

NOT_LIVE = "# NOT LIVE (1 of 1) - Fix acme\nWhy: checks failed\nNext: fix them"   # ASCII: each row says what else the file holds
FULL = OSError(errno.ENOSPC, "No space left on device")
logged = lambda text, own=locale.getpreferredencoding(False): text.encode(own, "backslashreplace").decode(own)   # as log.txt, in the locale's encoding, holds it
ascii_out = lambda: patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO(), "ascii"))   # a C locale's terminal
# a disk with no room for a second copy of result.md
unwritable = lambda real=orch.replace_file: patch.object(orch, "replace_file", side_effect=lambda p, d: (_ for _ in ()).throw(FULL) if Path(p).name == "result.md" else real(p, d))


class CapacityErrorResult(CapacityResumeOwner):
    def retry_fails(self, name, saved, *, full_log=False, patches=(), **extra):
        """A queued retry of a run whose task and worktree are gone, `saved` its earlier result.md, its
        cleanup injected: the original error survives, the slot is released and cleanup runs once.
        Returns the run and the reason it was given."""
        unit = f"agentkit-run-{name}.scope"
        target = self.receipt(name, **{"write_task": False, "worktree": str(config.WORK / "gone"), "round_summaries": [GOOD_ROUND],
                                       "merged": True, "followups": ["Check the \ud83d export"], **extra})   # a lone surrogate JSON can hold
        (target / "result.md").write_bytes(saved)
        full_log and ((target / "log.txt").unlink(), (target / "log.txt").mkdir())
        self._invoke([name], target, config.Error, "worktree .* is gone", [patch.object(host, "process_cgroup", return_value=f"/agentkit.slice/{unit}"), *patches])
        after = record.read_state(target)
        self.assertEqual((after["state"], after["slot_waiting"], [(s["run_id"], s.get("scope")) for s in self.stops]), ("error", False, [(name, unit)]))
        return target, after["error"]

    def test_a_torn_or_older_result_keeps_its_opening_notices_and_decisions(self):
        for n, (encoding, line, kept) in enumerate((
                ("ISO-8859-1", "\u0394 kept.\r\n\r\nKept \u2014".encode()[:-1], "\u0394 kept.\n\nKept "), ("ISO-8859-1", b"Caf\xe9", "Caf\u00e9"),
                ("ANSI_X3.4-1968", b"Bad \xff then cut \xe2\x80", "Bad \ufffd then cut "),
                ("ISO-8859-1", "Budget \u00a35\r\nCaf\u00e9".encode("latin-1"), "Budget \u00a35\nCaf\u00e9"), ("GB18030", "\u5216\u5217".encode("gb18030")[:-1], "\u5216"),
                # after ASCII, the locale reads a cut only as exactly one whole character of its own
                ("GB18030", "Cut \u5216".encode("gb18030"), "Cut \u5216"), ("ISO-8859-1", "Dash \u2014".encode()[:-1], "Dash "),
                ("ISO-8859-1", "Emoji \U0001f600".encode()[:-1], "Emoji "))):
            with self.subTest(encoding=encoding, kept=kept), patch.object(locale, "getencoding", return_value=encoding):
                saved = f"{NOT_LIVE}\r\n\r\nVERDICT: FAIL\r\n\r\n## Seat notice\r\n\r\nEarlier.\r\n\r\n".encode() + line
                target, reason = self.retry_fails(f"torn-{n}", saved)
                for _ in range(2):
                    handback.save_result(target, notices=(kept, "Later \u2014 again"))
                    with unwritable():   # a decision is appended, needing no room for a second copy
                        handback.record_decision(target, record.read_state(target), "Maintainer approved caf\u00e9 \ud83d")
                text = (target / "result.md").read_bytes().decode()
                self.assertEqual((text.startswith(NOT_LIVE + "\n\nVERDICT: none\n"), f"\n{reason}\n\nrelaunch: " in text, relaunched(text), "\r" in text,
                                  text.partition("\n## Seat notice\n\n")[2]), (True, True, bytes(target / "task.md"), False,
                                  f"Earlier.\n\n{kept}\n## Seat notice\n\nLater \u2014 again\n\n## The maintainer decided\n\nMaintainer approved caf\u00e9 ?\n"), text)
                (target / "result.md").write_bytes(saved)   # damaged again: a decision publishes it whole, in UTF-8
                handback.record_decision(target, record.read_state(target), "Maintainer closed it")
                self.assertTrue((target / "result.md").read_bytes().decode().endswith(f"{kept}\n## The maintainer decided\n\nMaintainer closed it\n"))

    def test_an_opening_torn_before_its_blank_line_keeps_the_notice_after_it(self):
        for gap, opening in (("", "# NOT LIVE (2 of 2) - Fix acme"), ("\n", NOT_LIVE)):   # torn, then whole with its blank line
            with self.subTest(gap=gap):
                saved = f"{NOT_LIVE}{gap}\n## Seat notice\n\nEarlier.\n".replace("\n", "\r\n")
                target, _ = self.retry_fails(f"opening-{len(gap)}", saved.encode())
                head, _, kept = (target / "result.md").read_bytes().decode().partition("\n## Seat notice\n\n")
                self.assertEqual((head.startswith(NOT_LIVE + "\n\nVERDICT: none\n"), kept), (True, "Earlier.\n"), head)
                (target / "result.md").write_bytes(saved.encode())
                handback.save_result(target, notices=("Earlier.", "Later."), opening=opening)
                # a new opening rewrites the file whole; the same one leaves it, CRLF and all, and appends
                before = saved if opening == NOT_LIVE else f"{opening}\n\n\n## Seat notice\n\nEarlier.\n"
                self.assertEqual((target / "result.md").read_bytes().decode(), before + "\n## Seat notice\n\nLater.\n")

    def test_an_unwritable_result_or_log_still_ends_the_retry_once(self):
        full_out = patch.object(sys, "stdout", type("Full", (io.StringIO,), {"write": lambda *_: (_ for _ in ()).throw(FULL)})())
        closed_out = patch.object(sys, "stdout", io.StringIO())
        closed_out.new.close()
        prior = f"{NOT_LIVE}\n\n## Seat notice\n\nEarlier.\n".replace("\n", "\r\n").encode()
        for case, patches, written, full_log, gone in (
                ("ordinary", [], True, False, "gone"), ("unwritable", [unwritable()], False, False, "gone"),
                ("full-terminal", [unwritable(), full_out], False, False, "gone"), ("closed-terminal", [unwritable(), closed_out], False, False, "gone"),
                ("c-locale", [ascii_out()], True, False, "gone \u2014 acme"), ("full-log", [], True, True, "gone"),
                ("nothing-writable", [unwritable(), full_out], False, True, "gone")):
            with self.subTest(case=case):
                target, reason = self.retry_fails(f"end-{case}", prior, full_log=full_log, patches=patches, worktree=str(config.WORK / gone))
                with unwritable():      # a notice is appended to a UTF-8 report, CRLF or not, needing no room for a second copy
                    handback.save_result(target, notices=("Later.",))
                text = (target / "result.md").read_bytes().decode().replace("\r\n", "\n")
                log = "" if full_log else (target / "log.txt").read_bytes().decode()
                self.assertEqual((text.startswith(NOT_LIVE), text.endswith("\n## Seat notice\n\nEarlier.\n\n## Seat notice\n\nLater.\n"), f"\n{reason}\n" in text,
                                  logged(f"ERROR {reason}") in log), (True, True, written, not full_log), (text, log))

    def test_a_full_report_logs_a_stop_a_c_locale_cannot_print(self):
        stopped = gitcall.Stopped("diff stopped in Caf\u00e9 checkout")
        target, reason = self.retry_fails("full-report", b"", write_task=True, scratch=False, repo=str(config.WORK), branch="ak/acme", base="main",
                                          base_sha="0" * 40, patches=[ascii_out(), patch.object(gitcall, "git", side_effect=stopped)])
        text, log = (target / "result.md").read_bytes().decode(), (target / "log.txt").read_bytes().decode()
        self.assertEqual((f"(cannot read the diff: {stopped})" in text, f"\n{reason}\n" in text, logged(f"ERROR {stopped}") in log), (True, True, True), (text, log))

    def test_a_c_locale_ends_each_retry_the_same(self):
        """Every case here again where open() and the terminal are ASCII: a C locale, Python's UTF-8 mode off."""
        if codecs.lookup(locale.getpreferredencoding(False)).name != "ascii":
            proc = subprocess.run([sys.executable, __file__], capture_output=True, env={**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"})
            self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the owner's run from their own file."""
    return unittest.TestSuite(CapacityErrorResult(n) for n in loader.getTestCaseNames(CapacityErrorResult) if n in vars(CapacityErrorResult))


if __name__ == "__main__":
    unittest.main(verbosity=2)
