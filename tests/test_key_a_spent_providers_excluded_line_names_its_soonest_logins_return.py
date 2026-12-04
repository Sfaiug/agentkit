"""Where every login of a provider is spent, `ak usage` names the soonest login's return.

Black-box: `AK_BIN` runs `ak usage`, `ak watch` and `ak orch why` in a temporary HOME through
tests/fixtures/akbin.py, beside a seat of tests/fixtures/akseat.py on a fake Claude harness of
fakeadapter.py.  Fails against /bin/false.
"""

import json, os, re, shlex, socket, sys, time, unittest, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import PANE, Seat

PROXIES = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
fmt = lambda when: time.strftime("%Y-%m-%d %H:%M", time.gmtime(when))


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class SpentProvidersExcludedLineNamesSoonestReturn(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"),
                            GIT_ALLOW_PROTOCOL="file", TZ="UTC")
        akconfig.write(home, ["opus"], providers={"anthropic": {"accounts": ["default", "second", "third"]}})
        self.fake = fakeadapter.install(home, claude="pass")["claude"]

    def seat(self):
        conv = str(uuid.uuid4())
        seat = Seat(self.home, "acme", model="opus",
                    record={"account": "default", "home_account": "default", "conversation": conv})
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
        self.home.write(f".claude/projects/{folder}/{conv}.jsonl",
                        json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
        os.utime(self.home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip(),
                 (time.time() - 600,) * 2)
        self.fake.answer("interactive", shlex.join([sys.executable, str(PANE), str(seat.screen_file), str(seat.typed_file)]))

    def put(self, now, accounts):
        self.home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
            "providers": {"anthropic": {**accounts["default"], "accounts": accounts}}})

    def login(self, now, until=None, *, used=40, resets_at=..., extra=(), credits=0):
        meter = {"name": "weekly_all", "used": used, "elapsed": 50, "window_secs": 604800,
                 "resets_at": now + 86400 if resets_at is ... else resets_at}
        reading = {"provider": "anthropic", "resets": 0, "meters": [meter, *extra], **({"credits": credits} if credits else {})}
        if until is not None:
            reading.update(exhausted_until=until, exhausted_at=now - 30, exhausted_ends={},
                           exhausted_used={}, exhausted_by=None, exhausted_meters=[["weekly_all", None]])
        return reading

    def assert_excluded(self, want, others):
        shown = self.home.ak("usage")
        self.assertEqual(shown.code, 0, shown.out + shown.err)
        self.assertIn(f"opus excluded: anthropic ran dry; nothing is picked on it until {fmt(want)}", shown.err)
        for other in others:
            self.assertNotIn(fmt(other), shown.out + shown.err)

    def test_excluded_line_and_seat_wait_name_soonest_login_return(self):
        self.seat()
        now = float(int(time.time()))
        soon, mid, late = now + 1800, now + 2400, now + 5400
        self.put(now, {"default": self.login(now, mid), "second": self.login(now, soon), "third": self.login(now, late)})
        self.assert_excluded(soon, (mid, late))
        self.assertEqual(self.home.ak("watch", boxed=True).code, 0)
        why = self.home.ak("orch", "why", "acme")
        self.assertEqual(why.code, 0, why.err)
        self.assertIn(f"out of usage until {fmt(soon)}", why.out)
        for other in (mid, late):
            self.assertNotIn(fmt(other), why.out)
        # Spent meter outlasting refusal delays its login; cap hold ends at cap reset; expired credit window does not waive hold; huge cap reset does not crash.
        self.put(now, {"default": self.login(now, mid), "third": self.login(now, late), "second": self.login(now, soon, used=100, resets_at=late)})
        self.assert_excluded(mid, (soon, late))
        cap = lambda at: {"name": "weekly_scoped", "scope": "Fable", "used": 20, "held": 40, "elapsed": 50, "window_secs": 604800, "resets_at": at}
        ses = {"name": "session", "used": 100, "elapsed": 50, "window_secs": 18000, "resets_at": now + 600}
        for want, others, d_kw in (
            (soon, (mid, late), {"used": 60, "extra": (cap(soon),)}),
            (mid, (soon, late), {"used": 60, "credits": 12, "extra": (ses, cap(late))}),
            (soon, (mid, late), {"used": 60, "resets_at": None, "extra": (cap(2**63 - 1),)}),
        ):
            self.put(now, {"default": self.login(now, soon, **d_kw), "second": self.login(now, mid), "third": self.login(now, late)})
            self.assert_excluded(want, others)
        # With one login's refusal lifted, the model is not excluded.
        self.put(now, {"default": self.login(now, mid), "second": self.login(now, None), "third": self.login(now, late)})
        shown = self.home.ak("usage")
        self.assertEqual(shown.code, 0, shown.out + shown.err)
        self.assertNotIn("opus excluded:", shown.err)
        self.assertIn("drawn per run among: opus", shown.out)


if __name__ == "__main__":
    unittest.main()
