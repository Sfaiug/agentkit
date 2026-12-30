"""A seat that comes up while a menu is open gets its first look from that menu.

A menu reads again when a record changes, and that read used to look at no seat: a seat started
elsewhere was drawn with a word decided on what there was (`needs you`) that no look had written
to its record or told its bar, and opening it by its number kept the next look away for as long
as its owner stayed in it.  Offline: `Sandbox`'s temporary HOME, a fake listing and a fake
attach; no tmux server and no seat.
"""

import errno
import io
import itertools
import os
import sys
import threading
from contextlib import redirect_stdout
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, notify, orch, warm, watch

SEAT = "fix-api"


class MenuLooksAtASeatFoundOnNews(Sandbox):
    def test_a_seat_opened_as_soon_as_it_is_found_gets_its_word_while_its_owner_is_in_it(self):
        found, frames, holder, seen, listed = [], [], {}, [], threading.Event()
        watching, waking = menu.Live.watch, menu.Live._wake

        def start(live, last):
            holder["live"] = live
            watching(live, last)
            live.looker.join()
            holder["first"] = live.looker

        def wake(live):
            waking(live)
            if live.last[0]:
                listed.set()    # the read that lists the seat has landed and asked for its draw

        def moving(*_args, **_kw):
            live = holder["live"]
            if not frames:
                # a seat another terminal just started: its record is news to this menu, read by
                # its watcher, the one thread a drawn menu reads on (asked, not waited for), and
                # the wait ends on the draw that read asks for, not on the clock, which looks again
                config.save_session(self.cfg, SEAT, "astra", ["opus"],
                                    {"cwd": str(self.root), "created": 10000})
                found.append({"name": SEAT, "path": str(self.root), "created": 10000,
                              "attached": False, "exited": False, "legacy": False,
                              "resumable": False})
                live.ask()
                listed.wait(30)
                frames.append("the new seat is drawn")
                return None
            if len(frames) == 1:
                frames.append("its number is pressed")
                return "1"
            return ""

        attaching = orch.attach

        def attach(name, **kw):
            def ran(argv, **_options):
                if "attach-session" in argv:
                    # its owner is in the seat now, and the menu waits here until they leave
                    live = holder["live"]
                    seen.append(live.looker)
                    live.looker.join()
                    seen.append(watch.seat_read(name).get("word"))
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch.object(sys.stdin, "isatty", return_value=True), \
                    patch.object(sys.stdout, "isatty", return_value=True), \
                    patch.object(orch, "inside", return_value=False), \
                    patch.object(orch, "fix_term", return_value=None), \
                    patch.object(orch, "tmux_out", return_value=(0, "")), \
                    patch.object(orch.subprocess, "run", side_effect=ran):
                return attaching(name, **kw)

        with patch.object(orch, "listing", side_effect=lambda **_kw: list(found)), \
                patch.object(orch, "job_notices", return_value=[]), \
                patch.object(menu.Live, "watch", start), \
                patch.object(menu.Live, "_wake", wake), \
                patch.object(menu.Live, "probe", return_value=False), \
                patch.object(menu, "moving", side_effect=moving), \
                patch.object(menu, "wait_key"), patch.object(menu, "read"), \
                patch.object(menu, "update_first"), \
                patch.object(orch, "attach", side_effect=attach), \
                redirect_stdout(io.StringIO()):
            menu.loop(self.cfg)
        self.assertEqual(len(seen), 2, "the seat was never attached")
        looker, published = seen
        self.assertIsNot(looker, holder["first"], "the read that found the seat began no look")
        self.assertIn(published, ("working", "needs you", "done", "idle"))

    def seat(self, name, **facts):
        config.save_session(self.cfg, name, "astra", ["opus"],
                            {"cwd": str(self.root), "created": 10000})
        return {"name": name, "path": str(self.root), "repo": None, "created": 10000,
                "attached": False, "exited": False, "legacy": False, "resumable": False, **facts}

    def menu(self, found, **patches):
        """A menu over `found`, its reads and looks its own but for `patches` of `menu`."""
        live = menu.Live(self.cfg)
        self.addCleanup(live.close)
        live.last = [[], None]
        for patched in (patch.object(orch, "listing", side_effect=lambda **_kw: list(found)),
                        patch.object(orch, "tmux_out", return_value=(0, "")),
                        *(patch.object(menu, name, side_effect=fake)
                          for name, fake in patches.items())):
            patched.start()
            self.addCleanup(patched.stop)
        return live

    def test_a_pass_is_started_once_for_a_seat_and_again_only_after_it_went_and_came_back(self):
        """However many reads follow, and whatever its look recorded: a seat no look can
        record is not read and looked at again without end."""
        found, looked = [self.seat(SEAT)], []

        def groups(_cfg, seats, *_args, look=True, **_kw):
            if look:
                looked.append([seat["name"] for seat in seats])     # ... and records nothing
            return [], [], 0, {}

        live = self.menu(found, v5o_groups=groups)

        def read():
            live.read()
            live.looker.join()

        read()
        read()
        self.assertEqual(looked, [[SEAT]])
        found.append(self.seat("acme-docs"))
        read()
        read()
        self.assertEqual(looked, [[SEAT], [SEAT, "acme-docs"]])
        del found[0]                    # closed ...
        read()
        found.append(self.seat(SEAT))   # ... and one started under its name
        read()
        self.assertEqual(looked, [[SEAT], [SEAT, "acme-docs"], ["acme-docs", SEAT]])

    def test_a_closed_seat_found_on_news_keeps_the_number_it_is_listed_by(self):
        """The pass is over every seat, so each is looked at under its own number."""
        found = [self.seat("acme-docs", exited=True, resumable=True)]
        live = self.menu(found)
        live.read(look=True)
        live.looker.join()
        found.append(self.seat(SEAT, exited=True, resumable=True))
        live.read()
        live.looker.join()
        live.read()
        self.assertEqual(watch.seat_read(SEAT)["reason"], "session closed: press 2 to reopen")
        row = {row["name"]: row for row in live.last[1][1]}[SEAT]
        self.assertEqual(row["number"], "2")

    def test_a_seat_found_while_a_pass_is_going_is_looked_at_once_that_pass_is_over(self):
        """Even when the watcher reads on the pass's own ask before the pass's thread has ended:
        the pass is over before it asks, so that read is the one that starts the next."""
        found, looked = [{"name": "acme-docs"}], []
        started, release, second = (threading.Event() for _ in range(3))
        discovered, ended = threading.Event(), threading.Event()
        live = menu.Live(self.cfg)
        self.addCleanup(live.close)
        reading, asks = live.read, live.ask

        def groups(_cfg, seats, *_args, look=True, **_kw):
            if look:
                looked.append([seat["name"] for seat in seats])
                if SEAT in looked[-1]:
                    second.set()
                started.set()
                release.wait(30)
            return [], [], 0, {}

        def read(look=False, **_kw):
            reading(look)
            if threading.current_thread() is live.watcher:
                discovered.set()

        def ask(look=False):
            asks(look)
            if threading.current_thread() not in (threading.main_thread(), live.watcher):
                ended.wait(30)      # the pass's own ask: the watcher reads on it first

        with patch.object(orch, "listing", side_effect=lambda **_kw: list(found)), \
                patch.object(orch, "file_projectless"), \
                patch.object(menu, "v5o_groups", side_effect=groups), \
                patch.object(live, "recorded", return_value=[]), \
                patch.object(live, "read", side_effect=read), \
                patch.object(live, "ask", side_effect=ask):
            try:
                live.watch([[], None])
                self.assertTrue(started.wait(30))
                found.append({"name": SEAT})
                live.ask()
                self.assertTrue(discovered.wait(30))    # read while the first pass is going
                release.set()
                self.assertTrue(second.wait(30), f"{SEAT} was never looked at: {looked}")
                self.assertEqual(looked, [["acme-docs"], ["acme-docs", SEAT]])
            finally:
                release.set()
                ended.set()
                live.close()
                live.watcher.join(30)

    def said(self, name):
        row = watch.seat_read(name)
        return row.get("word"), row.get("reason")

    def next_look(self, live, previous):
        previous.join(30)
        self.assertIsNot(live.looker, previous)
        live.looker.join(30)

    def test_record_opens_after_the_pass(self):
        """A record-only seat already announced closed gets a focused look when it opens under
        the same name, without rechecking unrelated seats or starting passes on closing alone."""
        found = [self.seat(SEAT, restart="starts fresh", closed=None),
                 self.seat("acme-exited", exited=True), self.seat("acme-live")]
        looked, real_state = [], menu.seat_row_state

        def spy(cfg, session, look=True, **facts):
            if look:
                looked.append((session["name"], facts.get("number")))
            return real_state(cfg, session, look=look, **facts)

        live = self.menu(found, seat_row_state=spy)
        live.read(look=True)
        live.looker.join(30)
        self.assertEqual(watch.seat_read(SEAT)["word"], "idle")
        self.assertIn("press 1 to reopen", watch.seat_read(SEAT)["reason"])
        watch.seat_write("acme-exited", word="needs you", reason="untouched exited")
        looked.clear()

        found[0] = self.seat(SEAT)
        notify.record(SEAT, "needs", "Ship this fix?")
        first_looker = live.looker
        live.read()
        self.assertIsNot(live.looker, first_looker)
        live.looker.join(30)
        self.assertEqual((looked, self.said(SEAT), self.said("acme-exited")[1]),
                         ([(SEAT, 1)], ("needs you", "Ship this fix?"), "untouched exited"))

        # Next ordinary news read draws the published live state and starts no extra pass.
        looked.clear()
        second_looker = live.looker
        live.read()
        self.assertEqual((live.looker is second_looker, looked), (True, []))
        row = {r["name"]: r for r in live.last[1][1]}[SEAT]
        self.assertEqual((row["number"], row["word"], live.last[1][2]), ("1", "needs you", 1))

        # Repeated unchanged reads and closing alone start no pass; reopening that seat focuses it.
        live.read()
        found[2] = self.seat("acme-live", exited=True)
        live.read()
        self.assertEqual((live.looker is second_looker, looked), (True, []))
        found[2] = self.seat("acme-live")
        notify.record("acme-live", "needs", "Ready now?")
        live.read()
        self.assertIsNot(live.looker, second_looker)
        live.looker.join(30)
        self.assertEqual((looked, self.said("acme-live")),
                         ([("acme-live", 3)], ("needs you", "Ready now?")))

    def test_opening_during_pass_and_explicit_refresh_keep_one_pass_in_flight(self):
        """An opening learned during a pass still gets a focused look (even if the owner leaves
        for the seat immediately), and an explicit look arriving during a focused pass still runs
        after it, with at most one pass in flight."""
        found = [self.seat("acme-exited", exited=True),
                 self.seat(SEAT, restart="starts fresh", closed=None)]
        passes, active, peak, lock = [], 0, 0, threading.Lock()
        in_pass1, gate1, after_focus, gate2 = (threading.Event() for _ in range(4))
        hold = {"pass1": False, "focus": False}
        real_groups, real_state = menu.v5o_groups, menu.seat_row_state

        def spy_state(cfg, session, look=True, **facts):
            if look:
                passes[-1].append((session["name"], facts.get("number")))
                if hold["pass1"] and session["name"] == "acme-exited":
                    in_pass1.set()
                    gate1.wait(30)
            return real_state(cfg, session, look=look, **facts)

        def spy_groups(*args, look=True, **kw):
            nonlocal active, peak
            if not look:
                return real_groups(*args, look=False, **kw)
            with lock:
                active += 1
                peak = max(peak, active)
                passes.append([])
            try:
                result = real_groups(*args, look=True, **kw)
                if hold["focus"]:
                    after_focus.set()
                    gate2.wait(30)
                return result
            finally:
                with lock:
                    active -= 1

        self.addCleanup(gate1.set)
        self.addCleanup(gate2.set)
        live = self.menu(found, v5o_groups=spy_groups, seat_row_state=spy_state)
        live.read(look=True)
        live.looker.join(30)
        passes.clear()

        # Part 1: SEAT opens during an in-flight pass and the owner enters it immediately.
        hold["pass1"] = True
        live.read(look=True)
        self.assertTrue(in_pass1.wait(30))
        found[1] = self.seat(SEAT)
        notify.record(SEAT, "needs", "Open while busy?")
        for _ in range(2):
            live.read()                 # repeated news read during pass must not drop opening
        live.away()                     # owner enters seat before pass 1 finishes
        first, hold["pass1"] = live.looker, False
        gate1.set()
        self.next_look(live, first)
        self.assertEqual((passes[-1], self.said(SEAT)), ([(SEAT, 2)], ("needs you", "Open while busy?")))

        # Part 2: Explicit refresh lands while a focused opening pass is finishing after its look.
        live.watching.set()
        passes.clear()
        found[1] = self.seat(SEAT, resumable=True)
        live.read()                     # closing alone starts no pass
        self.assertEqual(passes, [])
        config.notify_path(SEAT).unlink(missing_ok=True)
        found[1], hold["focus"] = self.seat(SEAT), True
        live.read()
        self.assertTrue(after_focus.wait(30))
        notify.record(SEAT, "needs", "Asked after first live look?")
        live.read(look=True)            # explicit refresh during finishing focused pass
        focused, hold["focus"] = live.looker, False
        gate2.set()
        self.next_look(live, focused)
        self.assertEqual(passes, [[(SEAT, 2)], [("acme-exited", 1), (SEAT, 2)]])
        self.assertEqual((self.said(SEAT), peak), (("needs you", "Asked after first live look?"), 1))

    def test_full_pass_coalesces_refresh_and_focused_pass_isolates_errors(self):
        """An explicit look during an ordinary full pass stays coalesced; focused passes isolate
        per-seat errors; and an ordinary full pass that aborts on error leaves unvisited openings
        eligible for a focused pass without continuing the full pass past the failure."""
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen, real_state, fail_first = [], menu.seat_row_state, [False]

        def spy(cfg, session, look=True, **kw):
            if look:
                seen.append((session["name"], kw.get("number")))
                if session["name"] == "acme-slow":
                    started.set()
                    release.wait(30)
                if fail_first[0] and session["name"] == "acme-api":
                    if fail_first[0] == "hold":
                        release.wait(30)
                    raise OSError("locked")
            return real_state(cfg, session, look=look, **kw)

        # Ordinary full pass coalesces a concurrent explicit refresh and does not replay stale rows.
        found = [self.seat("acme-exited", exited=True), self.seat("acme-slow")]
        live = self.menu(found, seat_row_state=spy)
        live.read(look=True)
        first = live.looker
        self.assertTrue(started.wait(30))
        live.read(look=True)
        live.away()
        watch.seat_write("acme-exited", word="working", reason="")
        release.set()
        first.join(30)
        self.assertEqual((live.looker is first, seen, self.said("acme-exited")[0]),
                         (True, [("acme-exited", 1), ("acme-slow", 2)], "working"))

        # Two seats open together; an OSError on the first still lets the second publish.
        seen.clear()
        started.clear()
        release.clear()
        live.watching.set()
        found[:] = [self.seat(n, restart="starts fresh", closed=None)
                    for n in ("acme-api", "acme-docs")] + [self.seat("acme-slow")]
        live.read(look=True)
        first = live.looker
        self.assertTrue(started.wait(30))
        fail_first[0] = True
        found[:2] = [self.seat("acme-api"), self.seat("acme-docs")]
        notify.record("acme-docs", "needs", "Publish docs?")
        live.read()
        live.away()
        release.set()
        self.next_look(live, first)
        self.assertEqual((seen[-2:], self.said("acme-docs")),
                         ([("acme-api", 1), ("acme-docs", 2)], ("needs you", "Publish docs?")))

        # Full pass stops at failing seat, but still runs a focused pass for an unvisited opening.
        seen.clear()
        live.watching.set()
        live.read(look=True)
        live.looker.join(30)
        self.assertEqual(seen, [("acme-api", 1)])
        found[1] = self.seat("acme-docs", restart="starts fresh", closed=None)
        live.read()
        found[1] = self.seat("acme-docs")
        notify.record("acme-docs", "needs", "After aborted full pass?")
        seen.clear()
        release.clear()
        fail_first[0] = "hold"
        live.read(look=True)
        first = live.looker
        release.set()
        self.next_look(live, first)
        self.assertEqual((seen, self.said("acme-docs")),
                         ([("acme-api", 1), ("acme-docs", 2)],
                          ("needs you", "After aborted full pass?")))

    def test_warm_frame_opening_schedules_focused_look_before_owner_enters(self):
        """Warm frames accepted by `apply_hub` or `back` schedule a focused opening look even
        when `away()` suspends the local reader right away or another pass is still in flight."""
        real_state = menu.seat_row_state
        for source in ("apply_hub", "back"):
            with self.subTest(source=source), \
                    patch.object(menu.time, "monotonic", side_effect=itertools.count(100.0, 1.0)):
                config.notify_path(SEAT).unlink(missing_ok=True)
                seats = [self.seat(SEAT, restart="starts fresh", closed=None),
                         self.seat("acme-exited", exited=True)]
                looked = []
                hold, in_pass, release = [False], threading.Event(), threading.Event()
                self.addCleanup(release.set)

                def spy(cfg, session, look=True, **facts):
                    if look:
                        looked.append((session["name"], facts.get("number")))
                        if hold[0] and session["name"] == "acme-exited":
                            in_pass.set()
                            release.wait(30)
                    return real_state(cfg, session, look=look, **facts)

                live = self.menu(seats, seat_row_state=spy)
                live.read(look=True)
                live.looker.join(30)
                self.assertIn("reopen", self.said(SEAT)[1])
                watch.seat_write("acme-exited", word="needs you", reason="untouched exited")
                looked.clear()

                if source == "back":
                    live.away()
                seats[0] = self.seat(SEAT)
                notify.record(SEAT, "needs", "Ship it?")
                found, _, groups = menu.rows(self.cfg, kept={})
                with patch.object(warm, "latest_stamped",
                                  return_value=([found, groups], menu.time.monotonic())):
                    getattr(live, source)()
                self.assertEqual(live.last[0], seats)
                live.away()
                orch.seen_by_user(SEAT, live.last[0][0])
                live.looker.join(30)
                self.assertEqual((looked, self.said(SEAT), self.said("acme-exited")[1]),
                                 ([(SEAT, 1)], ("needs you", "Ship it?"), "untouched exited"))

                # Opening learned from a warm frame while a pass is in flight still runs after it.
                live.watching.set()
                seats[0] = self.seat(SEAT, restart="starts fresh", closed=None)
                config.notify_path(SEAT).unlink(missing_ok=True)
                hold[0] = True
                live.read(look=True)
                first = live.looker
                self.assertTrue(in_pass.wait(30))
                if source == "back":
                    live.away()
                seats[0] = self.seat(SEAT)
                notify.record(SEAT, "needs", "Open during pass?")
                found, _, groups = menu.rows(self.cfg, kept={})
                with patch.object(warm, "latest_stamped",
                                  return_value=([found, groups], menu.time.monotonic())):
                    getattr(live, source)()
                live.away()
                orch.seen_by_user(SEAT, live.last[0][0])
                hold[0] = False
                release.set()
                self.next_look(live, first)
                self.assertEqual(self.said(SEAT), ("needs you", "Open during pass?"))

    def test_stale_local_read_does_not_clobber_newer_warm_frame_opening(self):
        """A slower local `read()` begun before a newer warm frame must not overwrite `read_from`
        with its stale closed listing or drop the warm frame's queued opening look."""
        seats = [self.seat(SEAT, restart="starts fresh", closed=None), self.seat("acme-slow")]
        in_pass, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        hold, real_state, real_rows = [False], menu.seat_row_state, menu.rows

        def spy_state(cfg, session, look=True, **facts):
            if look and hold[0] and session["name"] == "acme-slow":
                in_pass.set()
                release.wait(30)
            return real_state(cfg, session, look=look, **facts)

        with patch.object(menu.time, "monotonic", side_effect=itertools.count(100.0, 1.0)):
            live = self.menu(seats, seat_row_state=spy_state)
            live.read(look=True)
            live.looker.join(30)
            hold[0] = True
            live.read(look=True)
            first = live.looker
            self.assertTrue(in_pass.wait(30))

            def racing_rows(cfg, kept=None):
                stale = real_rows(cfg, kept)
                seats[0] = self.seat(SEAT)
                notify.record(SEAT, "needs", "Fresh warm?")
                fresh_found, _, fresh_groups = real_rows(cfg, kept={})
                with patch.object(warm, "latest_stamped",
                                  return_value=([fresh_found, fresh_groups], menu.time.monotonic())):
                    self.assertTrue(live.apply_hub())
                return stale

            with patch.object(menu, "rows", side_effect=racing_rows):
                live.read()
            live.away()
            orch.seen_by_user(SEAT, live.last[0][0])
            hold[0] = False
            release.set()
            self.next_look(live, first)
            self.assertEqual(self.said(SEAT), ("needs you", "Fresh warm?"))

    def test_warm_frame_reloaded_config_closure_evidence_and_kept_records(self):
        """Reloaded-config local reads schedule looks for the listing they draw; stale local reads
        keep closure evidence across warm reopenings; and warm frames keep in-hand run records so
        queued openings never re-list `config.RUNS` after `away()`."""
        real_rows, real_groups, real_scandir = menu.rows, menu.v5o_groups, os.scandir

        # 1. Reloaded config displays a reopened seat after a warm closed frame: schedules look.
        with patch.object(menu.time, "monotonic", side_effect=itertools.count(100.0, 1.0)):
            seats = [self.seat(SEAT, restart="starts fresh", closed=None)]
            live = self.menu(seats)
            live.read(look=True)
            live.looker.join(30)
            live.cfg = dict(live.cfg)

            def reload_rows(cfg, kept=None):
                found, _, groups = real_rows(cfg, {})
                with patch.object(warm, "latest_stamped",
                                  return_value=([found, groups], menu.time.monotonic())):
                    self.assertTrue(live.apply_hub())
                seats[0] = self.seat(SEAT)
                notify.record(SEAT, "needs", "Ready on reload?")
                return real_rows(cfg, kept)

            with patch.object(menu, "rows", side_effect=reload_rows):
                live.read()
            self.assertEqual(live.last[0], seats)
            live.away()
            orch.seen_by_user(SEAT, live.last[0][0])
            live.looker.join(30)
            self.assertEqual(self.said(SEAT), ("needs you", "Ready on reload?"))

        # 2. Stale local read observing closure after warm reopening still triggers opening look.
        with patch.object(menu.time, "monotonic", side_effect=itertools.count(200.0, 1.0)):
            config.notify_path(SEAT).unlink(missing_ok=True)
            seats = [self.seat(SEAT)]
            live = self.menu(seats)
            live.read(look=True)
            live.looker.join(30)
            seats[0] = self.seat(SEAT, restart="starts fresh", closed=None)
            menu.seat_row_state(self.cfg, seats[0], number=1)
            self.assertIn("reopen", self.said(SEAT)[1])

            def closed_then_warm(cfg, kept=None):
                closed = real_rows(cfg, kept)
                seats[0] = self.seat(SEAT)
                notify.record(SEAT, "needs", "Reopened fast?")
                found, _, groups = real_rows(cfg, {})
                with patch.object(warm, "latest_stamped",
                                  return_value=([found, groups], menu.time.monotonic())):
                    self.assertTrue(live.apply_hub())
                return closed

            with patch.object(menu, "rows", side_effect=closed_then_warm):
                live.read()
            self.assertEqual(live.last[0], seats)
            live.away()
            orch.seen_by_user(SEAT, live.last[0][0])
            live.looker.join(30)
            self.assertEqual(self.said(SEAT), ("needs you", "Reopened fast?"))

        # 3. Warm frame keeps in-hand run records so queued opening never re-lists RUNS after away().
        with patch.object(menu.time, "monotonic", side_effect=itertools.count(300.0, 1.0)):
            config.notify_path(SEAT).unlink(missing_ok=True)
            gate, started = threading.Event(), threading.Event()
            self.addCleanup(gate.set)
            seats = [self.seat(SEAT, restart="starts fresh", closed=None)]

            def pause(*args, **kw):
                answer = real_groups(*args, **kw)
                if kw.get("look", True) and not started.is_set():
                    started.set()
                    gate.wait(30)
                return answer

            live = self.menu(seats, v5o_groups=pause)
            live.read(look=True)
            first = live.looker
            self.assertTrue(started.wait(30))
            seats[0] = self.seat(SEAT)
            notify.record(SEAT, "needs", "Ship without rescan?")
            live.read()
            found, _, groups = real_rows(self.cfg, {})
            with patch.object(warm, "latest_stamped",
                              return_value=([found, groups], menu.time.monotonic())):
                self.assertTrue(live.apply_hub())
            live.away()
            orch.seen_by_user(SEAT, live.last[0][0])

            def refuse_runs_scan(path):
                if str(path) == str(config.RUNS):
                    raise OSError(errno.EIO, "I/O error")
                return real_scandir(path)

            with patch.object(os, "scandir", side_effect=refuse_runs_scan):
                gate.set()
                self.next_look(live, first)
            self.assertEqual(self.said(SEAT), ("needs you", "Ship without rescan?"))


if __name__ == "__main__":
    unittest.main()
