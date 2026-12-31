"""A seat that comes up while a menu is open gets its first look from that menu.

A menu reads again when a record changes, and that read used to look at no seat: a seat started
elsewhere was drawn with a word decided on what there was (`needs you`) that no look had written
to its record or told its bar, and opening it by its number kept the next look away for as long
as its owner stayed in it.  Offline: `Sandbox`'s temporary HOME, a fake listing and a fake
attach; no tmux server and no seat.
"""

import io
import sys
import threading
from contextlib import contextmanager, redirect_stdout
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, look, menu, notify, orch, record, warm, watch

SEAT = "fix-api"


class MenuLooksAtASeatFoundOnNews(Sandbox):
    def test_a_seat_opened_as_soon_as_it_is_found_gets_its_word_while_its_owner_is_in_it(self):
        found, frames, holder, seen, listed = [], [], {}, [], threading.Event()
        watching, waking = menu.Live.watch, menu.Live._wake

        def start(live, last, **_kw):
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

        def attached(name):
            live = holder["live"]
            seen.append(live.looker)
            live.looker.join()
            seen.append(watch.seat_read(name).get("word"))

        with patch.object(menu.Live, "_wake", wake):
            self.open_in_menu(found, start, moving, attached)
        self.assertEqual(len(seen), 2, "the seat was never attached")
        looker, published = seen
        self.assertIsNot(looker, holder["first"], "the read that found the seat began no look")
        self.assertIn(published, ("working", "needs you", "done", "idle"))

    def open_in_menu(self, found, start, moving, attached):
        attaching = orch.attach

        def attach(name, **kw):
            def ran(argv, **_options):
                if "attach-session" in argv:
                    attached(name)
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
                patch.object(menu.Live, "probe", return_value=False), \
                patch.object(menu, "moving", side_effect=moving), \
                patch.object(menu, "wait_key"), patch.object(menu, "read"), \
                patch.object(menu, "update_first"), \
                patch.object(orch, "attach", side_effect=attach), \
                redirect_stdout(io.StringIO()):
            menu.loop(self.cfg)

    def test_first_warm_frame_opened_before_the_watcher_reads(self):
        watching, state = menu.Live.watch, menu.seat_row_state

        def start(live, last, **_kw):
            live.watcher = object()     # no poll until the owner is back
            watching(live, last)
            self.assertIsNone(live.looker)
            self.assertIs(last[0], found)

        def spy(cfg, session, look=True, **facts):
            if look:
                looks.append((session["name"], facts.get("number"), threading.current_thread()))
                started.set()
                if not entered.wait(30):
                    return
            return state(cfg, session, look=look, **facts)

        def attached(name):
            entered.set()
            self.assertTrue(started.wait(30), "the seat never got its first look")
            for _, _, thread in looks:
                thread.join(30)
            self.assertEqual(self.said(name), ("needs you", question))
            self.assertIn((f"={name}:", "set-titles-string", f"{name} · needs you"), options)

        def tell(only=None, own=(), **_kw):
            options.extend(own)

        for source, number in (("handed", 1), ("latest", 2)):
            with self.subTest(source=source), patch.object(orch, "tmux_out", return_value=(0, "")):
                config.notify_path(SEAT).unlink(missing_ok=True)
                state(self.cfg, self.seat(SEAT, resumable=True), number=number)
                self.assertEqual(self.said(SEAT), ("idle", f"session closed: press {number} to reopen"))
                found = [self.seat("acme-docs")]
                found.insert(number - 1, self.seat(SEAT))
                question = f"Ship version {number}?"
                notify.record(SEAT, "needs", question)
                with patch.object(orch, "listing", return_value=found):
                    _, _, groups = menu.rows(self.cfg)
                frame = [found, groups]
                entered, started = threading.Event(), threading.Event()
                looks, options = [], []
                with patch.object(warm, "handed", return_value=frame if source == "handed" else None), \
                        patch.object(warm, "latest", return_value=frame if source == "latest" else None), \
                        patch.object(warm, "subscribe", return_value=None), patch.object(warm, "start"), \
                        patch.object(warm, "latest_stamped", return_value=None), \
                        patch.object(menu, "seat_row_state", spy), \
                        patch.object(watch.statusbar, "_tell", tell):
                    self.open_in_menu(found, start, [str(number), ""], attached)
                self.assertEqual([(name, n) for name, n, _ in looks], [(SEAT, number)])

    def test_entering_during_the_first_read_cancels_the_read_and_looks_only_once(self):
        seat = self.seat(SEAT)
        live = self.menu([seat])
        live.last = [[seat], None]

        def reading(*_args):
            live.away()
            live.entered(seat)
            return [], [], None

        with patch.object(live, "decide") as decide, patch.object(warm, "latest_stamped", return_value=None):
            with patch.object(menu, "rows", reading):
                live.read(look=True)
            self.assertEqual(live.last[0], [seat])
            self.assertIsNone(live.read_from)
            decide.assert_called_once_with(SEAT, entering=True)
            live.back()
            live.away()
            live.entered(seat)     # back into the same seat before the watcher got a turn
            live.back()
            live.read(look=True)
            live.looker.join(30)
            live.away()
            live.entered(seat)     # the first pass already looked
            decide.assert_called_once_with(SEAT, entering=True)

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

        def exact(name):
            return next((seat for seat in found if seat["name"] == name
                         and (seat.get("exited") or not any(seat.get(k) for k in orch.CLOSED))), None)

        for patched in (patch.object(orch, "listing", side_effect=lambda **_kw: list(found)),
                        patch.object(orch, "own_seat", side_effect=exact),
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

    def take_frame(self, live, seats, source="apply_hub"):
        if source == "back":
            live.away()
        frame = [list(seats), ([], [], 0, {})]
        with patch.object(warm, "latest_stamped", return_value=(frame, menu.time.monotonic())):
            getattr(live, source)()
        self.assertIs(live.last[0], frame[0])

    def enter(self, live):
        live.away()
        orch.seen_by_user(SEAT, next(seat for seat in live.last[0] if seat["name"] == SEAT))

    def frame_during_read(self, live, seats, look=False):
        rows = menu.rows

        def racing_rows(cfg, kept=None):
            current = rows(cfg, kept)
            self.take_frame(live, seats)
            return current

        with patch.object(menu, "rows", racing_rows):
            live.read(look=look)

    @contextmanager
    def finishing_pass(self, live):
        """Hold the old pass after its last seat until the owner has entered the new one."""
        started, release = threading.Event(), threading.Event()
        groups = menu.v5o_groups

        def pause(*args, **kw):
            result = groups(*args, **kw)
            if kw.get("look", True):
                started.set()
                release.wait(30)
            return result

        try:
            with patch.object(menu, "v5o_groups", pause):
                live.read(look=True)
                first = live.looker
                self.assertTrue(started.wait(30))
            yield
        finally:
            release.set()
        self.next_look(live, first)

    def save_run(self, **changes):
        directory = config.RUNS / "acme"
        directory.mkdir(exist_ok=True)
        state = dict(run_id=directory.name, title="Fix the API", launched_session=SEAT,
                     state="running", started_at=9900, **record.process_owner())
        record.save_state(directory, {**state, **changes})

    def test_an_exited_pane_announces_work_before_an_older_pass_finishes(self):
        found = [self.seat(SEAT, exited=True, restart="starts fresh")]
        live = self.menu(found)
        waiting, release = threading.Event(), threading.Event()
        announcing = watch.announcing

        def delayed(name):
            if threading.current_thread() is live.looker:
                look.keep("watch state", {"gh_out": {"at": 9900}})
                waiting.set()
                release.wait(30)
            return announcing(name)

        with patch.object(watch, "announcing", delayed), \
                patch.object(watch.statusbar, "redress", wraps=watch.statusbar.redress) as bar:
            live.read(look=True)
            try:
                self.assertTrue(waiting.wait(30))
                found[0] = self.seat(SEAT)
                self.save_run()
                menu.seat_row_state(self.cfg, found[0])
                working = ("working", "1 running · Fix the API")
                self.assertEqual(self.said(SEAT), working)
            finally:
                release.set()
                live.looker.join(30)
        self.assertFalse(live.looker.is_alive())
        self.assertEqual(self.said(SEAT), working)
        self.assertEqual(bar.call_count, 2)
        self.assertFalse(bar.call_args.args[0]["exited"])

    def test_an_uncertain_pane_keeps_its_question_and_an_owner_stop_drops_old_work(self):
        old = self.seat(SEAT, exited=True)
        self.menu([])
        question = "session closed: try again?"
        notify.record(SEAT, "needs", question)
        menu.seat_row_state(self.cfg, self.seat(SEAT))
        with patch.object(watch.statusbar, "redress") as bar:
            menu.v5o_groups(self.cfg, [old], [], looked={})
            bar.assert_not_called()
        self.assertEqual(self.said(SEAT), ("needs you", question))

        self.save_run()
        stale = menu.run_records()
        self.save_run(state="pass", merged=True, finished_at=9990)
        orch.mark_owner_closed(SEAT)
        with patch.object(orch, "own_seat", side_effect=AssertionError("owner stop probed")):
            menu.v5o_groups(self.cfg, [old], stale, looked={})
        self.assertEqual(self.said(SEAT)[0], "idle")
        self.assertIn(watch.OWNER_CLOSED_REASON, self.said(SEAT)[1])

    def test_warm_subscription_leaves_the_first_pass_to_the_watcher(self):
        seats = [self.seat(SEAT)]
        self.save_run(state="pass", merged=True, finished_at=200, started_at=100)
        frame = [seats, ([], [], 0, {})]
        live = self.menu(seats)
        live.watcher = object()  # run its first poll ourselves
        with patch.object(warm, "handed", return_value=None), \
                patch.object(warm, "latest", return_value=frame), \
                patch.object(live.hub, "connect", return_value=True), \
                patch.object(record, "runs_now", wraps=record.runs_now) as history:
            live.watch(live.last)
            with patch.object(warm, "latest_stamped", return_value=(frame, live.fresh_at - 1)):
                live.connect_hub()
            self.assertIsNone(live.looker)
            live.poll()
            live.looker.join(30)
            self.assertEqual(self.said(SEAT), ("idle", ""))
            history.assert_not_called()

    def test_local_refresh_supplies_current_runs_and_stamps_to_a_matching_warm_frame(self):
        seats = [self.seat(SEAT), self.seat("acme-gone", resumable=True)]
        live = self.menu(seats)
        live.read()
        live.looker.join(30)
        self.save_run()
        menu.seat_row_state(self.cfg, seats[0])
        working = ("working", "1 running · Fix the API")
        self.assertEqual(self.said(SEAT), working)
        watch.seat_write("acme-gone", word="needs you", reason="stale gone row")
        with patch.object(record, "runs_now", wraps=record.runs_now) as history:
            self.frame_during_read(live, seats, look=True)
            live.looker.join(30)
            history.assert_not_called()
        self.assertEqual(self.said(SEAT), working)
        self.assertEqual(self.said("acme-gone"), ("idle", "session closed: press 2 to reopen"))

    def test_warm_opening_keeps_the_current_run(self):
        seats = []
        live = self.menu(seats)
        ended = dict(state="pass", merged=True, finished_at=9990)
        for source in ("apply_hub", "back"):
            for changes, expected in (({}, ("working", "1 running · Fix the API")),
                                      (ended, ("idle", ""))):
                with self.subTest(source=source, expected=expected):
                    seats[:] = [self.seat(SEAT, restart="starts fresh", closed=None)]
                    live.watching.set()
                    live.read()
                    live.looker.join(30)
                    seats[0] = self.seat(SEAT)
                    self.save_run(**changes)
                    menu.seat_row_state(self.cfg, seats[0])  # another reader already announced it
                    self.assertEqual(self.said(SEAT), expected)
                    previous = live.looker
                    self.take_frame(live, seats, source)
                    self.enter(live)
                    self.next_look(live, previous)
                    self.assertEqual(self.said(SEAT), expected)

    def test_warm_frame_opening_schedules_focused_look_before_owner_enters(self):
        looked, real_state = [], menu.seat_row_state

        def spy(cfg, session, look=True, **facts):
            if look:
                looked.append((session["name"], facts.get("number")))
            return real_state(cfg, session, look=look, **facts)

        seats = [self.seat(SEAT, restart="starts fresh", closed=None),
                 self.seat("acme-exited", exited=True)]
        live = self.menu(seats, seat_row_state=spy)
        for source in ("apply_hub", "back"):
            with self.subTest(source=source):
                live.watching.set()
                live.read(look=True)
                live.looker.join(30)
                self.assertIn("reopen", self.said(SEAT)[1])
                watch.seat_write("acme-exited", word="needs you", reason="untouched exited")
                looked.clear()
                seats[0] = self.seat(SEAT)
                config._write_json(config.hook_facts_path(SEAT),
                                   dict(event="UserPromptSubmit", session=SEAT, at=9990))
                notify.record(SEAT, "needs", "Ship it?")
                with patch.object(watch.statusbar, "_write") as bar:
                    self.take_frame(live, reversed(seats), source)
                    self.enter(live)
                    live.looker.join(30)
                self.assertEqual(bar.call_args.args[:2], (SEAT, "needs you"))
                self.assertEqual(bar.call_args.kwargs["reason"], "Ship it?")
                self.assertEqual((looked, self.said(SEAT), self.said("acme-exited")[1]),
                                 ([(SEAT, 2)], ("needs you", "Ship it?"), "untouched exited"))

                live.watching.set()
                seats[0] = self.seat(SEAT, restart="starts fresh", closed=None)
                config.notify_path(SEAT).unlink()
                with self.finishing_pass(live):
                    looked.clear()
                    seats[0] = self.seat(SEAT)
                    notify.record(SEAT, "needs", "Open during pass?")
                    self.take_frame(live, seats, source)
                    self.enter(live)
                    self.assertEqual(looked, [])
                self.assertEqual((looked, self.said(SEAT)),
                                 ([(SEAT, 1)], ("needs you", "Open during pass?")))
                seats[0] = self.seat(SEAT, restart="starts fresh", closed=None)
                config.notify_path(SEAT).unlink()

    def test_stale_local_read_does_not_clobber_newer_warm_frame_opening(self):
        seats = [self.seat(SEAT, restart="starts fresh", closed=None)]
        live = self.menu(seats)
        rows = menu.rows

        def racing_rows(cfg, kept=None):
            stale = rows(cfg, kept)
            seats[0] = self.seat(SEAT)
            notify.record(SEAT, "needs", "Fresh warm?")
            self.take_frame(live, seats)
            return stale

        with self.finishing_pass(live):
            with patch.object(menu, "rows", racing_rows):
                live.read()
            self.enter(live)
        self.assertEqual(self.said(SEAT), ("needs you", "Fresh warm?"))

    def test_local_read_on_reloaded_config_draws_and_looks_over_a_warm_closure(self):
        seats = [self.seat(SEAT, restart="starts fresh", closed=None)]
        live = self.menu(seats)
        live.read()
        live.looker.join(30)
        live.cfg = dict(live.cfg)
        rows = menu.rows

        def reload_rows(cfg, kept=None):
            self.take_frame(live, seats)
            seats[0] = self.seat(SEAT)
            notify.record(SEAT, "needs", "Ready on reload?")
            return rows(cfg, kept)

        with patch.object(menu, "rows", reload_rows):
            live.read()
        self.assertEqual(live.last[0], seats)
        self.enter(live)
        live.looker.join(30)
        self.assertEqual(self.said(SEAT), ("needs you", "Ready on reload?"))

    def test_late_known_closure_does_not_repeat_the_opening(self):
        seats = []
        live = self.menu(seats)
        rows, state = menu.rows, menu.seat_row_state

        def spy(cfg, session, look=True, **facts):
            result = state(cfg, session, look=look, **facts)
            if look:
                looked.append(session["name"])
                if not finished:
                    started.set()
                    release.wait(30)
            return result

        def closed_then_warm(cfg, kept=None):
            closed = rows(cfg, kept)
            seats[0] = self.seat(SEAT)
            notify.record(SEAT, "needs", question)
            self.take_frame(live, seats)
            if finished:
                live.looker.join(30)
                self.assertFalse(live.looker.is_alive())
            else:
                self.assertTrue(started.wait(30))
            return closed

        for finished in (False, True):
            with self.subTest(finished=finished):
                seats[:] = [self.seat(SEAT, exited=True, resumable=True), self.seat("acme-docs")]
                live.watching.set()
                live.read(look=True)
                live.looker.join(30)
                self.assertIn("reopen", self.said(SEAT)[1])
                question = "Ship it?" if finished else "Ready?"
                looked, started, release = [], threading.Event(), threading.Event()
                with patch.object(menu, "rows", closed_then_warm), \
                        patch.object(menu, "seat_row_state", spy), \
                        patch.object(record, "runs_now", wraps=record.runs_now) as history:
                    try:
                        live.read()
                        self.enter(live)
                    finally:
                        release.set()
                    opening = live.looker
                    opening.join(30)
                    if live.looker is not opening:    # a duplicate queued behind the first
                        live.looker.join(30)
                self.assertEqual(self.said(SEAT), ("needs you", question))
                self.assertEqual((looked, history.call_count), ([SEAT], 1))

    def test_only_the_slow_local_read_saw_the_closure_between_identical_live_listings(self):
        seats = [self.seat(SEAT)]
        live = self.menu(seats)
        live.read()
        live.looker.join(30)
        seats[0] = self.seat(SEAT, restart="starts fresh", closed=None)
        menu.seat_row_state(self.cfg, seats[0], number=1)
        self.assertIn("reopen", self.said(SEAT)[1])
        rows = menu.rows

        def closed_then_warm(cfg, kept=None):
            closed = rows(cfg, kept)
            seats[0] = self.seat(SEAT)
            self.save_run()
            self.take_frame(live, seats)
            return closed

        with patch.object(menu, "rows", closed_then_warm):
            live.read()
        self.assertEqual(live.last[0], seats)
        self.enter(live)
        live.looker.join(30)
        self.assertEqual(self.said(SEAT), ("working", "1 running · Fix the API"))

    def test_matching_warm_frame_keeps_a_queued_local_openings_records(self):
        seats = [self.seat(SEAT, restart="starts fresh", closed=None), self.seat("acme-docs")]
        live = self.menu(seats)
        with patch.object(record, "runs_now", side_effect=OSError("cannot list runs")) as scan:
            with self.finishing_pass(live):
                seats[0] = self.seat(SEAT)
                self.save_run()
                live.read()
                self.take_frame(live, seats)
                # Only a slower local read saw another seat attached in between.
                matching = list(seats)
                seats[1] = dict(seats[1], attached=True)
                self.frame_during_read(live, matching)
                self.enter(live)
            scan.assert_not_called()
        self.assertEqual(self.said(SEAT), ("working", "1 running · Fix the API"))


if __name__ == "__main__":
    unittest.main()
