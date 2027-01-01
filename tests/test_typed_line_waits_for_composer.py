"""a typed line waits out its composer, and proves it left.

Offline: `orch.tmux_out` is a fake recording an event log and serving a scripted pane,
and `watch.time.sleep` only records its pauses.  The composer patterns and screen rules
are the real adapters/<harness>.toml ones, read through `watch.screen`/`classify`, and
the held-text and dialog cases drive the real tests/fixtures/*-pane.txt captures.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import fcntl
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, notify, orch, watch

SENT = "API Error: 500\n\u276f"
UNSENT = "API Error: 500\n\u276f continue"
WORKING = "thinking\nesc to interrupt\nworking on it"
HARNESSES = ("claude", "codex", "muse")
STATUS = "\n  acme blue xhigh · /tmp/acme"
QUEUE = "\n  tab to queue message"
WARNING = "\n  ⚠ 1 warning · f2 to view"


def fixture(harness, kind):
    return (REPO / f"tests/fixtures/{harness}-{kind}-pane.txt").read_text()


def framed(text):
    edge = "─" * 60
    return f"{edge}\n› {text}\n{edge}"


def held(harness):
    """That harness's stall capture with `continue` sitting unsent in its composer."""
    pane = fixture(harness, "stall")
    if harness == "claude":
        return pane.replace("\u276f\u00a0", "\u276f continue")
    if harness == "muse":
        return pane.replace("\n\u27e9\n", "\n\u27e9 continue\n")
    # typed text takes the placeholder's place
    return pane.replace("\u203a Ask Codex to do anything\n", "\u203a continue\n")


class V5p(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-v5p-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root),
            "AGENTKIT_TMUX_SOCKET": "agentkit-test", "AK_RUN_ROLE": "orchestrator",
            "AGENTKIT_DISCORD_WEBHOOK": "", "AGENTKIT_DISCORD_USER_ID": "",
        }))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.events = []
        self.stack.enter_context(
            patch.object(watch.time, "sleep", lambda s: self.events.append(("sleep", s))))
        self.panes = []
        self.session = {"name": "seat"}
        self.logs = []

    def fake_tmux(self, panes, typed=None):
        """The scripted panes, with `typed` -- the line in SENT's composer if not given -- drawn
        as soon as a line is typed."""
        self.panes = list(panes)

        def out(*args, socket=None, client=False, **_kw):
            if args[0] == "send-keys":
                self.events.append(("send", args))
                if "-l" in args:
                    self.panes.insert(0, typed or f"{SENT} {args[-1]}")
                return 0, ""
            if args[0] == "capture-pane":
                self.events.append(("capture",))
                return 0, self.panes.pop(0) if len(self.panes) > 1 else self.panes[0]
            return 0, ""

        return patch.object(orch, "tmux_out", side_effect=out)

    def sends(self, *want):
        return [e[1] for e in self.events
                if e[0] == "send" and all(w in e[1] for w in want)]

    def test_v5p_sequence_is_text_gap_then_enter(self):
        with self.fake_tmux([SENT, SENT]):
            self.assertTrue(watch.type_checked(self.session, "continue", self.logs.append,
                                              "claude"))
        text_at = next(i for i, e in enumerate(self.events)
                       if e[0] == "send" and "-l" in e[1])
        gap_at = next(i for i, e in enumerate(self.events) if e[0] == "sleep")
        enter_at = next(i for i, e in enumerate(self.events)
                        if e[0] == "send" and e[1][-1] == "Enter")
        self.assertLess(text_at, gap_at, self.events)
        self.assertLess(gap_at, enter_at, self.events)
        self.assertGreaterEqual(self.events[gap_at][1], watch.KEY_GAP)

    def test_v5p_composer_emptied_on_first_enter_returns_true_without_second_enter(self):
        with self.fake_tmux([SENT] * 11):
            self.assertTrue(watch.type_checked(self.session, "continue", self.logs.append,
                                              "claude"))
        self.assertEqual(len(self.sends("-l")), 1)
        self.assertEqual(len(self.sends("Enter")), 1)

    def configure_seat(self):
        config.ensure_dirs()
        config.save_session(config.load(), "seat", "astra", ["astra"], {"cwd": str(self.root)})

    def test_a_late_wrapped_prefix_can_already_be_the_ending(self):
        self.configure_seat()
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Check the build. Check the build."
        empty, part = framed(""), framed("Check")
        repeated = framed("Check the\n  build.") + STATUS + QUEUE
        full = framed("Check the\n  build. Check the\n  build.") + STATUS + WARNING
        # Two captures at each key on a configured seat. After Enter the line
        # stays for one poll before the composer clears.
        panes = [empty, empty] + [part] * (polls - 1) + [part, repeated, full, full, full, empty]
        entered = []
        with self.fake_tmux(panes, typed=part):
            self.assertTrue(watch.type_checked(self.session, line, self.logs.append, "codex",
                                              entered=entered.append))
        self.assertEqual(entered, [[line]])
        self.assertEqual([args[-1] for args in self.sends()], [line, "Enter"])
        self.assertEqual([event[0] for event in self.events if event[0] != "capture"],
                         ["send"] + ["sleep"] * (polls + 3) + ["send", "sleep"])

    def test_a_tall_draft_can_change_footers_through_enter(self):
        self.configure_seat()
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        rows = [f"Review build {n}." for n in range(8)]
        line = " ".join(rows)
        empty, part = framed(""), framed(rows[0]) + STATUS + QUEUE
        full = framed("\n  ".join(rows)) + STATUS
        for first, last in ((QUEUE, WARNING), (WARNING, WARNING), ("", "")):
            with self.subTest(first=first, last=last):
                self.events.clear()
                panes = [empty, empty] + [part] * (polls - 1) + [full + first, full + last, empty]
                with self.fake_tmux(panes, typed=part):
                    self.assertTrue(watch.type_checked(self.session, line, self.logs.append, "codex"))
                self.assertEqual([args[-1] for args in self.sends()], [line, "Enter"])

    def test_a_wrap_at_a_key_hint_still_holds_the_line_after_enter(self):
        self.configure_seat()
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        empty, part = framed(""), framed("Explain")
        for tail in (QUEUE, STATUS, WARNING, "\n  ---", "\n  › Ask Codex to do anything"):
            with self.subTest(tail=tail):
                self.events.clear()
                line = "Explain this text " + tail.strip()
                full = framed("Explain this text" + tail) + STATUS
                panes = [empty, empty] + [part] * (polls - 1) + [full]
                with self.fake_tmux(panes, typed=part):
                    self.assertFalse(watch.type_checked(self.session, line, self.logs.append, "codex"))
                self.assertEqual([args[-1] for args in self.sends()], [line, "Enter", "Enter"])

    def test_queue_hint_can_stay_from_the_last_poll_through_enter(self):
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Review the build."
        empty = framed("")
        part = framed("Review") + STATUS + QUEUE
        full = framed(line) + STATUS + QUEUE
        with self.fake_tmux([empty] + [part] * (polls - 1) + [full, empty], typed=part):
            self.assertTrue(watch.type_checked(self.session, line, self.logs.append, "codex"))
        self.assertEqual([args[-1] for args in self.sends()], [line, "Enter"])

    def unnamed_hints(self):
        os.environ[config.ADAPTER_DIR_ENV] = str(self.root)
        (self.root / "codex.toml").write_text("""[screen]
composer = 'acme .+|tab to queue message'
[[rule]]
id = "prompt.draft"
state = "draft"
at_composer = true
""")

    def test_an_unknown_footer_after_enter_neither_clears_the_line_nor_allows_a_retry(self):
        self.unnamed_hints()
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Explain " + QUEUE.strip()
        empty, part, full = map(framed, ("", "Exp", "Explain" + QUEUE))
        for bottom in (STATUS, STATUS + QUEUE, STATUS + WARNING, WARNING):
            with self.subTest(bottom=bottom):
                self.events.clear()
                panes = [empty] + [part] * (polls - 1) + [full, full + bottom]
                with self.fake_tmux(panes, typed=part):
                    self.assertFalse(watch.type_checked(self.session, line, self.logs.append, "codex"))
                self.assertEqual([args[-1] for args in self.sends()], [line, "Enter"])

    def test_a_manifest_without_named_hints_or_footer_recognizes_only_the_bare_frame(self):
        self.unnamed_hints()
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Review the build."
        empty, part, full = map(framed, ("", "Review", line))
        for bottom in (STATUS, STATUS + QUEUE, ""):
            with self.subTest(bottom=bottom):
                panes = [empty] + [part] * (polls - 1) + [part + bottom, full, empty]
                with self.fake_tmux(panes, typed=part):
                    self.assertEqual(watch.type_checked(self.session, line, self.logs.append, "codex"),
                                     not bottom)
                self.assertEqual(self.panes, [full, empty] if bottom else [empty])
        self.assertEqual(len(self.sends("Enter")), 1)

    def test_a_late_draft_lost_even_on_the_side_chat_check_gets_no_enter(self):
        self.configure_seat()
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Review the build."
        empty, part, full = map(framed, ("", "Review", line))
        tabs = fixture("codex", "covered").splitlines()[0]
        joined = [framed(f"{line}\n  {row}\n  Owner notes") for row in (
            QUEUE.strip(), "⏎ send", STATUS.strip(), "› Ask Codex to do anything")]
        stray = [full + STATUS + QUEUE + extra for extra in (" draft", "\n  other", "\n$ ")]
        for bad in ("", framed("Rev"), framed(line + " owner"), fixture("codex", "dialog"),
                    fixture("codex", "model-picker"), tabs + "\n" + full, full + "\n$ ",
                    "Working (esc to interrupt)\n" + full + "\n$ ", full.split("\n", 1)[1],
                    full.rsplit("\n", 1)[0], framed("[Pasted Content 1190 chars]"), *joined,
                    framed(line + STATUS + QUEUE), full + QUEUE, *stray):
            for before in ([], [full]):
                with self.subTest(bad=bad, before=before):
                    self.events.clear()
                    panes = [empty, empty] + [part] * (polls - 1) + before + [bad, full, full, empty]
                    with self.fake_tmux(panes, typed=part):
                        self.assertFalse(watch.type_checked(self.session, line, self.logs.append, "codex"))
                    self.assertEqual([args[-1] for args in self.sends()], [line])
                    self.assertEqual(self.panes, [full, full, empty])

    def test_only_a_fresh_framed_prefix_on_the_last_poll_gets_one_more_wait(self):
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Review the build."
        empty, part, full = map(framed, ("", "Review", line))
        for last in ("", empty, part + "\n$ ", "› Review\n  acme low · project",
                     framed("Other"), framed("Review\n  ⏎ send\n  owner"), part):
            with self.subTest(last=last):
                tail = [part] * polls if last == part else []
                panes = [empty] + [part] * (polls - 2) + [last] + tail + [full, empty]
                with self.fake_tmux(panes, typed=part):
                    self.assertFalse(watch.type_checked(self.session, line, self.logs.append, "codex"))
                self.assertEqual(self.panes, [full, empty])
        self.assertEqual(self.sends("Enter"), [])

    def test_an_undrawn_line_still_unread_gets_one_more_wait_for_the_whole_of_it_alone(self):
        self.configure_seat()
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Check the build. Check the build."
        empty = framed("Ask Codex to do anything") + "\n  ? for shortcuts"
        full, part = framed(line), framed("Check the")
        covered = fixture("codex", "covered")
        tabs = covered.splitlines()[0]
        wait = [empty] * (polls - 1)
        taken = [full, full, full, empty]
        read = [False] * 2
        for name, polled, late, unread, sent in (
                ("whole at once", wait, taken, [True, *read], True),
                ("whole on the last poll", wait, wait + taken, [True, *read], True),
                ("grown", wait, [empty, part, *taken], [True, *read], True),
                ("never drawn", wait, [empty] * polls + taken, [True], False),
                ("keys all read", wait, taken, [False], False),
                ("keys unread beside it", wait, taken, [True, True], False),
                ("keys unread at Enter", wait, taken, [True, False, True], False),
                ("changed at Enter", wait, [full, framed(line + " owner")], [True, False], False),
                ("gone at Enter", wait, [full, empty], [True, False], False),
                ("lost after a prefix", wait, [part, empty, *taken], [True], False),
                ("an ending", wait, [framed("the build."), *taken], [True], False),
                ("cropped", wait, [full.split("\n", 1)[1], *taken], [True], False),
                ("joined", wait, [framed(line + " owner"), *taken], [True], False),
                ("a dialog", wait, [fixture("codex", "dialog"), *taken], [True], False),
                ("a side chat", wait, [covered, *taken], [True], False),
                ("an empty side chat", wait, [tabs + "\n" + empty, *taken], [True], False),
                ("no capture", wait, ["", *taken], [True], False),
                ("a poll unknown", ["", *wait[1:]], taken, [], False),
                ("a poll in a side chat", [tabs + "\n" + empty, *wait[1:]], taken, [], False),
                ("a poll with other text", [framed("owner"), *wait[1:]], taken, [], False)):
            with self.subTest(name):
                self.events.clear()
                entered = []
                with (self.fake_tmux([empty, empty, *polled, *late], typed=empty),
                      patch.object(watch, "pane_unread", side_effect=[False, *unread]) as asked):
                    self.assertEqual(watch.type_checked(
                        self.session, line, self.logs.append, "codex", entered=entered.append), sent)
                self.assertEqual([args[-1] for args in self.sends()], [line] + ["Enter"] * sent)
                self.assertEqual(entered, [[line]] * sent)
                self.assertEqual(asked.call_count, 1 + len(unread))

    def test_no_extra_poll_on_a_pending_line_or_another_harness(self):
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Review the build."
        part, full = framed("Review"), framed(line)
        with self.fake_tmux([part] * polls + [full, framed("")]):
            self.assertFalse(watch.type_checked(self.session, line, self.logs.append, "codex",
                                               pending=True))
        self.assertEqual(self.panes, [full, framed("")])
        self.assertEqual(self.sends(), [])
        clipped = watch.strip_sgr(fixture("muse", "question-asked")).splitlines()[-8:]
        for harness, pane, text, prefix in (
                ("claude", framed("Review").replace("›", "❯"), line, "Review"),
                ("grokbuild", fixture("grokbuild", "slash"), "/model acme", "/model"),
                ("muse", "\n".join(clipped).replace("❯ ", "❯ Review"), line, "Review")):
            with self.subTest(harness=harness):
                empty, full = pane.replace(prefix, ""), pane.replace(prefix, text)
                self.assertEqual(watch.composer_draft(harness, pane), prefix)
                with self.fake_tmux([empty] + [pane] * (polls - 1) + [full, empty], typed=pane):
                    self.assertFalse(watch.type_checked(self.session, text, self.logs.append, harness))
                self.assertEqual(self.panes, [full, empty])
        self.assertEqual(self.sends("Enter"), [])

    def test_unread_input_after_enter_gets_only_the_second_confirmation_wait(self):
        self.configure_seat()
        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        line = "Review the build."
        empty, full = framed(""), framed(line)
        for unread, held, sent in ((True, polls - 1, True), (True, polls, False),
                                   (False, polls - 1, True)):
            with self.subTest(unread=unread, held=held):
                self.events.clear()
                self.logs.clear()
                entered = []
                # The configured seat takes a second look at the draft before Enter.
                panes = [empty, empty, full] + [full] * (polls + held) + [empty]
                with (self.fake_tmux(panes, typed=full),
                      patch.object(watch, "pane_unread", side_effect=[False, unread])):
                    self.assertEqual(watch.type_checked(
                        self.session, line, self.logs.append, "codex", entered=entered.append), sent)
                count = 1 if unread else 2
                self.assertEqual([args[-1] for args in self.sends()], [line] + ["Enter"] * count)
                self.assertEqual(entered, [[line]] * count)
                warned = [log for log in self.logs if "unsent in its composer" in log]
                self.assertEqual(len(warned), 0 if sent else 1)

    def test_v5p_holding_composer_gets_one_more_enter_then_true(self):
        panes = [SENT] + [UNSENT] * (int(watch.SENT_WAIT / watch.SENT_POLL) + 1) + [SENT]
        with self.fake_tmux(panes):
            self.assertTrue(watch.type_checked(self.session, "continue", self.logs.append,
                                              "claude"))
        self.assertEqual(len(self.sends("-l")), 1)
        self.assertEqual(len(self.sends("Enter")), 2)

    def test_v5p_still_held_after_second_warns_and_returns_false(self):
        text = "continue " + "x" * 71
        stuck = f"API Error: 500\n\u276f {text}"
        with self.fake_tmux([SENT] + [stuck] * 30):
            self.assertFalse(watch.type_checked(self.session, text, self.logs.append,
                                               "claude"))
        self.assertEqual(len(self.sends("-l")), 1)
        self.assertEqual(len(self.sends("Enter")), 2)
        warned = [line for line in self.logs if "unsent in its composer" in line]
        self.assertEqual(len(warned), 1)
        self.assertIn("seat", warned[0])
        self.assertIn(text[:60], warned[0])

    def test_v5p_the_unsent_warning_is_one_line_of_the_log(self):
        held = f"{SENT} continue next"
        with self.fake_tmux([SENT] + [held] * 30, held):
            self.assertFalse(watch.type_checked(self.session, "continue next",
                                               self.logs.append, "claude"))
        self.assertEqual(len(self.sends("Enter")), 2)
        warned = [line for line in self.logs if "unsent in its composer" in line]
        self.assertEqual(len(warned), 1, self.logs)
        self.assertEqual(warned[0].splitlines(), [warned[0]])

    def test_v5p_a_composer_not_read_as_the_line_gets_no_enter_and_a_log_line(self):
        other = f"{SENT} continue and what the owner typed"
        with self.fake_tmux([SENT] + [other] * 30, other):
            self.assertFalse(watch.type_checked(self.session, "continue", self.logs.append,
                                               "claude"))
        self.assertEqual(self.sends("Enter"), [])
        said = [line for line in self.logs if "no Enter" in line]
        self.assertEqual(len(said), 1, self.logs)
        self.assertIn("seat", said[0])
        self.assertIn("continue", said[0])

    def test_v5p_inbox_and_type_into_share_helper(self):
        seen = []
        with patch.object(watch, "type_checked",
                          side_effect=lambda *a, **k: seen.append((a, k)) or True), \
                patch.object(watch, "seat_model", return_value=("claude", "test")), \
                patch.object(orch, "ensure", return_value=False), \
                patch.object(orch, "find", return_value={"name": "inbox"}), \
                patch.object(notify, "shaped", return_value=0):
            watch.ask_inbox({}, "Merge? yes/no", "https://example.test/pr/7",
                            "abc123def456", self.logs.append)
            self.assertTrue(watch.type_into({"name": "seat"}, "continue", self.logs.append))
        self.assertEqual([a[0]["name"] for a, _ in seen], ["inbox", "seat"])

    def test_v5p_working_counts_as_sent_without_composer(self):
        with self.fake_tmux([SENT] + [WORKING] * 10):
            self.assertTrue(watch.type_checked(self.session, "continue", self.logs.append,
                                              "claude"))
        self.assertEqual(len(self.sends("Enter")), 1)

    def test_v5p_seat_showing_no_composer_gets_no_keys(self):
        # the shell its harness left behind: a line typed there would run as a command
        with self.fake_tmux(["just a shell\n$ "] * 3):
            self.assertIsNone(watch.type_checked(self.session, "continue", self.logs.append,
                                                 "claude"))
        self.assertEqual(self.sends(), [])

    def test_v5p_lock_covers_text_gap_and_enters_not_confirmation_waits(self):
        class Rec:
            def __enter__(inner):
                self.events.append(("guard", "enter"))
                return "seat"

            def __exit__(inner, *args):
                self.events.append(("guard", "exit"))
                return False

        polls = int(watch.SENT_WAIT / watch.SENT_POLL)
        panes = [SENT] + [UNSENT] * (polls + 2) + [SENT]
        with self.fake_tmux(panes):
            self.assertTrue(watch.type_checked(self.session, "continue", self.logs.append,
                                              "claude", guard=lambda: Rec()))
        depth, spans = 0, []
        for event in self.events:
            if event == ("guard", "enter"):
                depth += 1
            elif event == ("guard", "exit"):
                depth -= 1
            elif event[0] == "sleep":
                spans.append((event[1], depth))
            elif event[0] == "send":
                self.assertEqual(depth, 1, event)
        self.assertEqual(spans, [(watch.KEY_GAP, 1)] + [(watch.SENT_POLL, 0)] * (polls + 1))
        self.assertEqual(len(self.sends("Enter")), 2)

    def test_v5p_second_sender_waits_for_first_enter(self):
        waits = threading.Event()       # the second sender has found the lock held
        senders, composer = [], []

        def out(*args, **_kw):
            """One composer both senders read: keys change it, reads never do."""
            if args[0] == "send-keys":
                self.events.append(("send", args))
                composer[:] = [args[-1]] if "-l" in args else []
            if args[0] != "capture-pane":
                return 0, ""
            return 0, " ".join([SENT, *composer])

        def second():
            with config.notify_path("seat").with_suffix(".lock").open("a") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    locked = True
                else:
                    locked = False
                    fcntl.flock(handle, fcntl.LOCK_UN)
            waits.set()
            sent = watch.type_checked(self.session, "/rename quay", self.logs.append,
                                      "claude", guard=lambda: notify.session_lock("seat"))
            return locked, sent

        def veto(_name):
            # under the first sender's lock, before its text: the second waits on that lock
            senders.append(pool.submit(second))
            self.assertTrue(waits.wait(5), "second sender never tried the lock")
            return False

        with ThreadPoolExecutor(max_workers=1) as pool, \
                patch.object(orch, "tmux_out", side_effect=out):
            self.assertTrue(watch.type_checked(self.session, "continue", self.logs.append,
                                              "claude", guard=lambda: notify.session_lock("seat"),
                                              veto=veto))
            self.assertEqual(senders[0].result(timeout=5), (True, True))
        self.assertEqual([args[-1] for args in self.sends()],
                         ["continue", "Enter", "/rename quay", "Enter"])

    def test_v5p_veto_after_typing_does_not_strand_the_line(self):
        vetoes = []

        def veto(name):
            vetoes.append(name)
            return bool(self.sends("-l"))

        with self.fake_tmux([SENT]):
            self.assertTrue(watch.type_checked(self.session, "continue", self.logs.append,
                                              "claude", guard=lambda: notify.session_lock("seat"),
                                              veto=veto))
        self.assertEqual(vetoes, ["seat"])
        self.assertEqual([args[-1] for args in self.sends()], ["continue", "Enter"])

    def test_v5p_real_stall_fixture_with_held_text_retries_then_warns(self):
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                del self.events[:], self.logs[:]
                stall, held_pane = fixture(harness, "stall"), held(harness)
                self.assertNotEqual(held_pane, stall)
                self.assertTrue(watch._holds_text(held_pane, "continue"))
                self.assertFalse(watch._holds_text(stall, "continue"))
                with self.fake_tmux([stall] + [held_pane] * 25, held_pane):
                    self.assertFalse(watch.type_checked({"name": "seat"}, "continue",
                                                        self.logs.append, harness))
                self.assertEqual(len(self.sends("-l")), 1)
                self.assertEqual(len(self.sends("Enter")), 2)
                self.assertTrue(any("unsent in its composer" in line for line in self.logs))

    def test_v5p_dialog_after_landing_gets_no_second_enter(self):
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                del self.events[:], self.logs[:]
                with self.fake_tmux([fixture(harness, "stall")] +
                                     [fixture(harness, "dialog")] * 11, held(harness)):
                    self.assertTrue(watch.type_checked({"name": "seat"}, "continue",
                                                       self.logs.append, harness))
                self.assertEqual(len(self.sends("-l")), 1)
                self.assertEqual(len(self.sends("Enter")), 1)
                self.assertFalse(any("unsent in its composer" in line for line in self.logs))

    def test_v5p_gaps_match_the_compaction_pause_and_wait(self):
        self.assertEqual(watch.KEY_GAP, 0.5)
        self.assertEqual(watch.SENT_WAIT, 5.0)
        self.assertEqual(watch.SENT_POLL, 0.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
