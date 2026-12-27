"""The prompt's Mac wait is shared by every pasted word, under an injected clock."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, macbridge


class PastedMacPaths(unittest.TestCase):
    def test_all_paths_share_ten_seconds_even_when_the_mac_never_answers(self):
        now, waits = 100, []

        def unanswered(path, timeout):
            nonlocal now
            waits.append((path, timeout))
            now += timeout
            raise config.Error("no answer from the Mac bridge")

        with patch.object(macbridge, "time", SimpleNamespace(monotonic=lambda: now)), \
                patch.object(macbridge, "fetch_one", side_effect=unanswered):
            news = macbridge.pasted_context("Read /Users/acme/a.pdf and /Users/acme/b.pdf")
        self.assertEqual(waits, [("/Users/acme/a.pdf", 10), ("/Users/acme/b.pdf", 0)])
        self.assertIn("ak fetch /Users/acme/a.pdf", news)
        self.assertIn("ak fetch /Users/acme/b.pdf", news)

    def test_a_word_is_fetched_once_without_reading_another_path_inside_it(self):
        path = "/Users/acme/copy/Users/acme/report.pdf"
        with patch.object(macbridge, "fetch_one", return_value="/tmp/report.pdf") as fetch:
            news = macbridge.pasted_context(f"Read {path} and {path}")
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0], path)
        self.assertEqual(news, f"{path} is at /tmp/report.pdf")

    def test_a_failed_file_does_not_hide_another_file(self):
        with patch.object(macbridge, "fetch_one", side_effect=[
                config.Error("permission denied"), "/tmp/report.pdf"]):
            news = macbridge.pasted_context("Read /Users/acme/a.pdf and /Users/acme/b.pdf")
        self.assertIn("permission denied", news)
        self.assertIn("ak fetch /Users/acme/a.pdf", news)
        self.assertIn("/Users/acme/b.pdf is at /tmp/report.pdf", news)

    def test_retry_commands_preserve_the_original_shell_word(self):
        paths = [r"/Users/acme/literal\ space.pdf", r"/Users/acme/literal\(one).pdf",
                 r"/Users/acme/literal\\.pdf", "/Users/acme/owner's report.pdf",
                 "/Users/acme/trailing space.pdf "]
        for path in paths:
            with self.subTest(path=path):
                with patch.object(macbridge, "fetch_one", side_effect=config.Error("offline")):
                    news = macbridge.pasted_context("Read " + shlex.quote(path))
                command = news.split("try ", 1)[1].removesuffix(" later.")
                argv = shlex.split(command)
                self.assertEqual(argv[:2], ["ak", "fetch"])
                with patch.object(macbridge, "fetch_one", return_value="/tmp/report.pdf") as fetch, \
                        redirect_stdout(io.StringIO()):
                    self.assertEqual(macbridge.fetch_main(argv[2:]), 0)
                self.assertEqual(fetch.call_args.args[0], path)

    def test_a_later_reader_is_told_of_the_copy_fetched_last(self):
        path, copies = "/Users/acme/plan.pdf", []
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(macbridge, "home", return_value=Path(folder)):
            for fetched in (300, 100, 200):     # of the same path, whatever its random part sorts as
                with macbridge.ask(macbridge.directories(), path, 0) as answer:
                    answer.dest.write_text(str(fetched))
                    answer.delivered = True
                os.utime(answer.dest, (fetched, fetched))
                copies.append(answer.dest)
            with macbridge.ask(macbridge.directories(), "/Users/acme/other.pdf", 0) as answer:
                answer.dest.touch()
                answer.delivered = True
            self.assertEqual(macbridge.copies(f"Read {path} and {path}"), [f"{path} is at {copies[0]}"])
            self.assertEqual(macbridge.copies(f"Read {folder} and /etc/hosts"), [])
            self.assertEqual(macbridge.copies(f"{path}'s title\nand it's wrong"), [])
            doubled = "/Users/acme//plan.pdf"
            self.assertEqual(macbridge.copies(doubled), [f"{doubled} is at {copies[0]}"])
            inbox = copies[0].parent
            before = inbox / f"{macbridge.mark(doubled)}00000000.pdf"     # named by the path as spelled
            before.touch()
            self.assertEqual(macbridge.copies(doubled), [f"{doubled} is at {before}"])
            inbox.chmod(0)
            try:
                self.assertEqual(macbridge.copies(path), [f"{path} is on the Mac: ak fetch {path}"])
            finally:
                inbox.chmod(0o700)

    def test_a_late_word_that_the_mac_has_no_such_file_is_no_copy(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(macbridge, "home", return_value=Path(folder)):
            inbox = macbridge.directories() / "inbox"
            for path in ("/Users/acme/project", "/Users/acme/notes.missing"):
                with self.subTest(path=path):
                    late = inbox / f"{macbridge.mark(path)}89abcdef.missing"
                    late.touch()
                    self.assertEqual(macbridge.copies(path),
                                     [f"{path} is on the Mac: ak fetch {path}"])
            late.write_text("kept")     # a file of that very name
            self.assertEqual(macbridge.copies(path), [f"{path} is at {late}"])

    def test_a_path_is_read_wherever_its_owner_dropped_it(self):
        plan, shot = "/Users/acme/plan.pdf", "/var/folders/ab/T/shot.png"
        for before in ("", "- ", "-", "this:", "it is gone.", "like this...", "(as here).", "file://",
                       "@", "(", "--file="):
            for path in (plan, shot):
                with self.subTest(before=before, path=path):
                    self.assertEqual(macbridge.pasted(f"{before}{path} please"), [path])
        for before in ("still to be revised", "/private"):
            with self.subTest(before=before):
                self.assertEqual(macbridge.pasted(f"{before}{shot} please"), [shot])

    def test_a_users_folder_of_another_path_or_url_is_no_mac_path(self):
        for before in ("src", "https://acme.com", "http://localhost:3000", ".", "..", "src/..", "~",
                       "**", "${ROOT}"):
            with self.subTest(before=before):
                self.assertEqual(macbridge.pasted(f"{before}/Users/a.tsx"), [])
                self.assertEqual(macbridge.pasted(f"Fix '{before}/Users/a.tsx'"), [])


if __name__ == "__main__":
    unittest.main()
