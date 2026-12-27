"""The tick starts a check only when the logins it lends will outlast it.

Offline, on the tick's own clock: `acme` is a fake adapter whose `auth` and `lend` use files under
a temporary HOME, git answers from a table, and nothing is really started.
"""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, lend, orch, update

T = 1_000_000.0     # the first tick's clock
TICK = 180
HOUR = update.ASK_EVERY
TIP, HEAD, OLD = "a" * 40, "b" * 40, "c" * 40
MANIFEST = """[worker]
logins = ["~/.acme/login"]
[update]
version = ["acme", "--version"]
upgrade = ["acme", "upgrade"]
latest = ["acme-latest"]
"""
# ends: when the login lapses, none where it lends none; renewed: what `auth seat` makes it.  A
# subscription's own are named for its account
ADAPTER = """#!/bin/sh
root={root} own=${{AGENTKIT_ACCOUNT:+-$AGENTKIT_ACCOUNT}}
case "$1" in
  auth) echo "$*$own" >>"$root/auths"
        [ "$2" != seat ] || [ ! -e "$root/renewed$own" ] || mv "$root/renewed$own" "$root/ends$own"
        echo fine ;;
  lend) echo "$2" >>"$root/homes"
        [ ! -e "$root/lend-fails" ] || exit 3
        [ -e "$root/ends$own" ] || exit 1
        mkdir -p "$2/.acme" && echo copy >"$2/.acme/login" && cat "$root/ends$own" ;;
esac
"""
FILES = {"adapters/acme.toml": MANIFEST, "adapters/acme.sh": ADAPTER,
         "agentkit/tests/live.sh": "exit 0\n", "bin/acme": "#!/bin/sh\necho 1.0.0\n",
         "bin/acme-latest": '#!/bin/sh\necho asked >>"{root}/asks"\necho 2.0.0\n'}
CHECKING = f"checking agentkit at {TIP[:12]} with tests/live.sh"
UPGRADING = "acme 1.0.0 is behind 2.0.0: upgrading it in the background"


def waits(what, ends):
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(ends))
    return f"{what} waits: acme's login lapses at {when}, before it could end"


class WaitsForLastingLogins(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-lasting-logins-")
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name, text in FILES.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text.format(root=root))
            (root / name).chmod(0o755)
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(root), "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
            config.ADAPTER_DIR_ENV: str(root / "adapters")}))
        stack.enter_context(patch.object(config, "HOME", root / ".agentkit"))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, config.HOME / name.lower()))
        config.ensure_dirs()
        # the ask before each test's first found 2.0.0, so that first tick's ask is the second
        (config.STATE / "harness-latest.json").write_text('{"acme": {"found": "2.0.0"}}')
        stack.enter_context(patch.object(config, "REPO", root / "agentkit"))
        self.cfg = {"models": {"acme-model": {"harness": "acme", "provider": "acme"}},
                    "providers": {"acme": {}}}
        for module, name, value in ((update, "agentkit_dir", root / "agentkit"),
                                    (config, "load", self.cfg),
                                    (update, "left_as_is", ""), (update, "_alive", False)):
            stack.enter_context(patch.object(module, name, return_value=value))
        # TIP is installed and on origin's main, past HEAD, origin's `live`, which holds OLD alone
        stack.enter_context(patch.object(update, "_git", side_effect=lambda *args, **_kw: (
            (int(OLD not in args and args[-1] not in (args[-2], "origin/main")), "")
            if args[0] == "merge-base" else (0, TIP if args[-1] == "HEAD" else HEAD))))
        stack.enter_context(patch.object(update.gitcall, "no_auto_gc"))
        self.now = T
        stack.enter_context(patch.object(update, "time", Mock(wraps=time, time=lambda: self.now)))
        self.checks = stack.enter_context(patch.object(orch, "start_in_slice"))
        self.upgrades = stack.enter_context(patch.object(update, "start"))

    def write(self, **files):
        for name, text in files.items():
            (self.root / name).write_text(f"{text}\n")

    def read(self, name):
        path = self.root / name
        return path.read_text().splitlines() if path.exists() else []

    def live_tick(self, now, pushes=True):
        said, self.now = [], now
        update.live_tick(said.append, now, fetched=True, pushes=pushes)
        return said

    def upgrade_tick(self, now):
        said, self.now = [], now
        update.keep_current(said.append, now=now)
        return said

    def check(self, commit, began, ended, code):
        """A check of tests/live.sh, ended as its runner leaves one."""
        check = config.STATE / update.LIVE / f"{commit}-{int(began)}"
        check.mkdir(parents=True)
        (check / "exit").write_text(f"{code}\n")
        os.utime(check / "exit", (ended, ended))
        return check

    def test_a_live_check_waits_while_a_lent_login_lapses_within_its_margin(self):
        update._note_pass("live", T - 110, T - 10)          # so its margin is 200
        self.write(ends=int(T + 199))
        self.assertEqual(self.live_tick(T), [waits("tests/live.sh", T + 199)])
        self.assertEqual(self.live_tick(T + TICK), [])      # said once
        self.checks.assert_not_called()
        self.assertEqual(self.read("auths"), ["auth seat"] * 2)
        self.write(ends=int(T + 2 * TICK + 200))            # lapses no sooner than the margin
        self.assertEqual(self.live_tick(T + 2 * TICK), [CHECKING])
        self.assertEqual(self.checks.call_args.args[0][5], TIP)
        self.assertEqual(Path(self.read("homes")[0]).parents[1], config.TMP)    # lent aside
        self.assertEqual(list(config.TMP.glob("lend-*")), [])                   # and gone again

    def test_the_margin_counts_from_when_asking_ends(self):
        update._note_pass("live", T - 110, T - 10)          # 200, and 400 for the fresh check
        update._note_pass("fresh", T - 210, T - 10)
        self.write(ends=int(T + 601))
        # the tick's clock, a minute on once the release's lookup, or `auth seat` and lending, end
        slow = lambda ask: lambda *args: setattr(self, "now", self.now + 60) or ask(*args)
        with patch.object(update, "latest", slow(update.latest)):
            self.assertEqual(self.upgrade_tick(T), [waits("acme's upgrade", T + 601)])
        with patch.object(lend, "first_lapse", slow(lend.first_lapse)):
            self.assertEqual(self.live_tick(T + 400), [waits("tests/live.sh", T + 601)])
        self.assertEqual(self.live_tick(T + 400), [CHECKING])

    def test_the_logins_are_asked_after_whatever_else_can_wait(self):
        update._note_pass("live", T - 110, T - 10)          # 200, and 400 for the fresh check
        update._note_pass("fresh", T - 210, T - 10)
        minute = lambda *_: setattr(self, "now", self.now + 60)
        self.write(ends=int(T + 201))
        with patch.object(update.gitcall, "no_auto_gc", minute):    # another's git lock
            self.assertEqual(self.live_tick(T), [waits("tests/live.sh", T + 201)])
        self.write(ends=int(T + 601))
        update._write_state(update._spent_path("acme"), str(int(T - 1)))
        with patch.object(update, "_probe_spent", minute):          # and a turn, which passed
            self.assertEqual(self.upgrade_tick(T), [waits("acme's upgrade", T + 601)])
        self.checks.assert_not_called()
        self.upgrades.assert_not_called()

    def test_a_login_auth_seat_renews_is_lent_fresh(self):
        self.write(ends=int(T + 60), renewed=int(T + 8 * 3600))
        self.assertEqual(self.live_tick(T), [CHECKING])

    def test_a_subscription_lent_by_name_holds_both_and_is_renewed_as_the_usual_login_is(self):
        self.cfg["providers"]["acme"]["accounts"] = ["second", "third"]     # the usual lends none
        self.write(**{"ends-second": int(T + 60), "ends-third": int(T + 30)})
        self.assertEqual(self.live_tick(T), [waits("tests/live.sh", T + 60)])
        self.assertEqual(self.upgrade_tick(T), [waits("acme's upgrade", T + 60)])
        self.checks.assert_not_called()
        self.upgrades.assert_not_called()
        self.write(**{"renewed-second": int(T + 8 * 3600)})
        self.assertEqual(self.live_tick(T + TICK), [CHECKING])
        self.assertEqual(self.read("auths"), ["auth seat", "auth seat-second"] * 3)   # none unlent

    def test_a_pass_that_took_no_time_still_asks_for_the_logins(self):
        update._note_pass("live", T - 10, T - 10)
        self.write(ends=int(T + 60))
        self.assertEqual(self.live_tick(T), [CHECKING])
        self.assertEqual(self.read("auths"), ["auth seat"])

    def test_only_a_check_without_model_calls_asks_for_no_login_and_ends_a_hold(self):
        self.write(ends=int(T + 60))
        self.assertEqual(self.live_tick(T), [waits("tests/live.sh", T + 60)])
        asked = self.read("auths"), self.read("homes")
        self.assertEqual(self.live_tick(T, pushes=False), [CHECKING.replace(TIP[:12], HEAD[:12])])
        self.assertEqual(self.checks.call_args.args[2]["AK_LIVE_NO_MODEL_CALLS"], "1")
        self.assertEqual((self.read("auths"), self.read("homes")), asked)
        self.assertFalse((config.STATE / "live-check-held").exists())
        done = config.STATE / update.LIVE / f"{HEAD}-{int(T)}" / "exit"
        done.write_text("0\n")
        os.utime(done, (T + 30, T + 30))
        self.write(ends=int(T + 8 * 3600))
        with patch.dict(os.environ, AK_LIVE_NO_MODEL_CALLS="1",     # the caller's own, not a check's
                        AGENTKIT_SMOKE_OFFLINE="1"):
            self.assertEqual(self.live_tick(T + TICK), [CHECKING])
        self.assertEqual(self.checks.call_args.args[2]["AK_LIVE_NO_MODEL_CALLS"], "")
        self.assertEqual(self.checks.call_args.args[2]["AGENTKIT_SMOKE_OFFLINE"], "")
        self.assertEqual(update.margin("live"), update.LIVE_CAP)    # not from the short one's pass

    def test_a_harness_upgrade_waits_against_the_live_margin_plus_the_fresh_one(self):
        update._note_pass("live", T - 110, T - 10)
        update._note_pass("fresh", T - 210, T - 10)         # 200 + 400
        self.write(ends=int(T + 599))                       # past the live margin alone
        self.assertEqual(self.upgrade_tick(T), [waits("acme's upgrade", T + 599)])
        self.assertEqual(self.upgrade_tick(T + HOUR), [])   # asked, held again, said once
        self.upgrades.assert_not_called()
        self.write(ends=int(T + 2 * HOUR + 600))            # lasts no sooner than both margins
        self.assertEqual(self.upgrade_tick(T + 2 * HOUR), [UPGRADING])
        self.upgrades.assert_called_once_with("acme")
        self.assertEqual(self.read("asks"), ["asked"] * 3)
        self.assertEqual(self.upgrade_tick(T + 2 * HOUR + TICK), [])

    def test_a_release_a_login_held_is_started_by_the_next_hourly_ask_that_finds_it(self):
        # as today's homes keep it, in `waits` too, which nothing reads
        (config.STATE / "harness-latest.json").write_text(
            json.dumps({"acme": {"asked": T - TICK, "found": "2.0.0", "waits": "2.0.0"}}))
        self.write(ends=int(T + 86400))
        self.assertEqual(self.upgrade_tick(T), [])                  # its hour is not up
        self.assertEqual(self.read("asks"), [])
        self.assertEqual(self.upgrade_tick(T - TICK + HOUR), [UPGRADING])
        self.upgrades.assert_called_once_with("acme")
        self.assertEqual(self.read("asks"), ["asked"])

    def test_a_release_a_login_held_before_found_was_recorded_is_asked_as_any_other(self):
        # today's homes may hold it in `waits` alone, which nothing reads: the next ask's record
        # drops it, from an entry not asked too
        record = config.STATE / "harness-latest.json"
        record.write_text(json.dumps({"acme": {"asked": T - TICK, "waits": "2.0.0"},
                                      "beta": {"asked": T, "found": "1.1.0", "waits": "1.1.0"}}))
        self.write(ends=int(T + 86400))
        self.assertEqual(self.upgrade_tick(T), [])                  # its hour is not up
        self.assertEqual(self.read("asks"), [])
        self.assertEqual(self.upgrade_tick(T - TICK + HOUR), [])    # the first ask to find it
        self.assertEqual(json.loads(record.read_text()),
                         {"acme": {"asked": T - TICK + HOUR, "found": "2.0.0"},
                          "beta": {"asked": T, "found": "1.1.0"}})
        self.assertEqual(self.upgrade_tick(T - TICK + 2 * HOUR), [UPGRADING])
        self.upgrades.assert_called_once_with("acme")
        self.assertEqual(self.read("asks"), ["asked"] * 2)

    def test_the_margin_follows_the_last_pass_doubled_and_capped(self):
        self.assertEqual((update.margin("live"), update.margin("fresh")),
                         (update.LIVE_CAP, update.E2E_CAP))
        update._note_pass("live", T, T + 210)
        update._note_pass("fresh", T, T + update.E2E_CAP - 1)
        self.assertEqual((update.margin("live"), update.margin("fresh")), (420, update.E2E_CAP))
        update._note_pass("live", T + 300, T + 400)
        self.assertEqual(update.margin("live"), 200)
        update._note_pass("live", T, T + 50)                # ended before the one on record
        self.assertEqual(update.margin("live"), 200)

    def test_the_tick_keeps_a_passing_live_check_and_no_other_even_one_it_prunes(self):
        self.check(OLD, T, T + 100, 0)
        self.check(TIP, T + 200, T + 500, 1)
        self.live_tick(T + 600)
        self.assertEqual(update.margin("live"), 200)
        self.assertEqual([commit for _, commit, _ in update.live_checks()], [TIP])

    def test_the_tick_keeps_a_pass_it_finds_failing_only_what_head_fails(self):
        update._note_pass("live", T - 110, T - 10)
        for commit, began, ended in ((TIP, T, T + 300), (HEAD, T + 400, T + 500)):
            (self.check(commit, began, ended, 1) / "failed").write_text("3 acme\n")
        with patch.object(update, "live_hand_back"):    # its standing faults, told no seat here
            self.live_tick(T + 600)
        self.assertEqual(update.margin("live"), 600)

    def test_an_older_pass_never_replaces_one_kept_meanwhile(self):
        looked, kept, put = threading.Event(), threading.Event(), update._put

        def stalls(path, text):     # the tick, between its look at the record and its write
            if threading.current_thread() is tick:
                looked.set()
                kept.wait(10)
            put(path, text)

        tick = threading.Thread(target=update._note_pass, args=("live", T, T + 100))
        gate = threading.Thread(target=update._note_pass, args=("live", T, T + 300))
        with patch.object(update, "_put", stalls):
            tick.start()
            looked.wait(10)
            gate.start()
            gate.join(1)        # done at once where nothing makes it wait for the tick
            kept.set()
            tick.join(10)
            gate.join(10)
        self.assertEqual(update.margin("live"), 600)

    def test_a_gate_keeps_its_own_pass_and_no_skip_or_failure(self):
        takes = lambda result: lambda *_a, **_kw: setattr(self, "now", self.now + 100) or result
        with tempfile.NamedTemporaryFile(mode="w", dir=self.root) as log:
            for key, ran, took in (("live", False, None), ("live", True, 100),
                                   ("fresh", (False, "failed"), None),
                                   ("fresh", (False, "skipped: no room"), None),
                                   ("fresh", (True, "passed"), 100)):
                with patch.object(update, "step", takes(ran)), \
                        patch.object(update, "fresh_gate", takes(ran)):
                    update.run_gate(key, log)
                self.assertEqual(update._last_pass(key)[1], took)

    def test_a_lend_that_fails_holds_nothing_back(self):
        self.write(ends=int(T + 60), **{"lend-fails": ""})
        self.assertEqual(self.live_tick(T), [CHECKING])
        self.assertEqual(self.upgrade_tick(T), [UPGRADING])

    def test_a_harness_lent_none_holds_nothing_back(self):
        self.assertEqual(self.live_tick(T), [CHECKING])
        self.assertEqual(self.upgrade_tick(T), [UPGRADING])

    def test_a_gates_own_lending_renews_nothing(self):
        self.write(ends=int(T + 60), renewed=int(T + 8 * 3600))
        with tempfile.TemporaryDirectory(dir=self.root) as home:
            self.assertEqual(lend.into(home)[1], (int(T + 60), "acme"))
        self.assertEqual(self.read("auths"), [])

    def test_a_manual_update_starts_at_once(self):
        (config.STATE / "harness-latest.json").unlink()
        self.write(ends=int(T + 60))
        with patch.object(update, "working_sessions", return_value=[]), \
                patch.object(update, "upgrade", return_value=0) as upgrade, \
                patch.object(update, "update_self", return_value=0):
            self.assertEqual(update.main([]), 0)
        upgrade.assert_called_once()
        self.assertEqual(self.read("auths"), [])


if __name__ == "__main__":
    unittest.main()
