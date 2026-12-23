"""A login that replaced the one before it is kept with the time it did, in the one record of
state/logins.json that holds its owner and plan, so no reader ever pairs that time with the old
login's plan.

A fake adapter answers for each account; a clock injected into logins moves a second on as each
ask answers, as a real ask takes time, so the time kept is the answer's, not the asking's.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import config, logins
from fixtures.clock import Clock

FAR = 10 ** 9
FAKE_ADAPTER = r"""#!/usr/bin/env bash
[ "$1" = login-end ] || exit 2
account=${AGENTKIT_ACCOUNT:-default}
[ ! -e "$FAKE/fail-$account" ] || exit 1
cat "$FAKE/answer-$account"
"""


class LoginChange(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.fake = root / "fake"
        self.fake.mkdir()
        (self.fake / "claude.sh").write_text(FAKE_ADAPTER)
        (self.fake / "claude.sh").chmod(0o755)
        self.now, ask, clock = 0, logins._ask, Clock(time.sleep)
        clock.time = lambda: self.now

        def asking(harness, account, provider=None):
            answer = ask(harness, account, provider)
            self.now += 1
            self.answered = self.now
            return answer
        for patcher in (*(patch.object(config, name, root / name.lower()) for name in
                          ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK")),
                        patch.dict(os.environ, {"FAKE": str(self.fake), "AK_NOTIFY_SINK": "off",
                                                config.ADAPTER_DIR_ENV: str(self.fake)}),
                        patch.object(logins, "time", clock),
                        patch.object(logins, "_ask", side_effect=asking)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cfg = {"providers": {"anthropic": {"accounts": ["default", "second"]}},
                    "models": {"opus": {"harness": "claude", "provider": "anthropic"}}}
        self.answer("second", "two@acme.test", "pro")

    def answer(self, account, email, plan, ends=FAR):
        (self.fake / f"answer-{account}").write_text(
            json.dumps({"email": email, "ends": ends, "plan": plan}))

    def test_a_new_owner_or_plan_is_kept_with_when_its_answer_came(self):
        config._write_json(logins.path(), {"anthropic": {   # from before plans were kept
            "default": {"email": "a@acme.test", "ends": FAR, "checked_at": 0}}})
        self.assertEqual(logins.since("anthropic"), ("a@acme.test", None, None))
        steps = [   # (owner, plan) the default login answers, and whether it replaced the last
            (("a@acme.test", "pro"), False),        # a plan named the first time
            (("a@acme.test", "pro"), False),        # asked again
            (("a@acme.test", "pro", FAR + 1), False),   # its end moved
            (("a@acme.test", "max"), True),         # the same owner on another plan
            (None, False),                          # nothing read
            (("b@acme.test", "max"), True),         # another owner
            ((None, "max"), False),                 # owner unreadable a while ...
            (("b@acme.test", "max"), False),        # ... then the same one again
            ((None, None), False),
            (("b@acme.test", "max"), False),
            ((None, "ultra"), True),                # another plan while the owner is unreadable
            (("c@acme.test", "ultra"), True),       # ... still seen as the owner it was
            (("c@acme.test", None), False),         # plan unreadable ...
            (("d@acme.test", None), True),          # ... when another owner comes,
            (("d@acme.test", "pro"), False),        # whose plan is the first named for them
        ]
        replaced_at = owner = None
        for step, (login, replaced) in enumerate(steps):
            self.now = (step + 1) * logins.ASK_EVERY
            (self.fake / "fail-default").unlink(missing_ok=True)
            if login:
                self.answer("default", *login)
            else:
                (self.fake / "fail-default").touch()
            logins.refresh(self.cfg, now=self.now)
            replaced_at = self.now - 1 if replaced else replaced_at  # default answered, then second
            email, plan = (login or (email, plan))[:2]
            owner = email or owner          # unreadable a while, still the one last named
            self.assertEqual(logins.since("anthropic"), (email, plan, replaced_at), step)
            self.assertEqual(logins.whose("anthropic"), owner, step)
            if login == ("b@acme.test", "max") and replaced:   # exactly what is kept
                self.assertEqual(logins.read()["anthropic"]["default"], {
                    "email": "b@acme.test", "ends": FAR, "plan": "max",
                    "checked_at": self.now - 2, "replaced_at": self.now - 1})
        self.assertEqual(logins.since("anthropic", "second"), ("two@acme.test", "pro", None))

    def test_a_login_made_again_over_a_known_one_replaced_it(self):
        self.answer("default", "a@acme.test", "pro")
        first = {"email": "a@acme.test", "ends": FAR, "plan": "pro", "checked_at": 10}
        for before in ({}, {"anthropic": {"default": {"checked_at": 5}}}):  # none, or unanswered
            config._write_json(logins.path(), before)
            self.now = 10
            logins.renewed(self.cfg, "anthropic", "default")
            self.assertEqual(logins.read(), {"anthropic": {"default": {**first, "checked_at": 11}}})
        self.now = 20
        logins.renewed(self.cfg, "anthropic", "default", now=20)
        self.assertEqual(logins.read(), {"anthropic": {"default": {
            **first, "checked_at": 20, "replaced_at": 21}}})
        self.answer("default", None, None, ends=None)   # a login naming nothing replaced nothing
        logins.renewed(self.cfg, "anthropic", "default", now=30)
        self.assertEqual(logins.since("anthropic"), (None, None, 21))
        self.answer("default", "b@acme.test", "pro")  # another owner, after that gap
        self.now = 40 + logins.ASK_EVERY
        logins.refresh(self.cfg, now=self.now)
        self.assertEqual(logins.since("anthropic"), ("b@acme.test", "pro", 41 + logins.ASK_EVERY))

    def test_a_login_known_only_by_its_end_is_one_a_renewal_replaces_or_replaced_by(self):
        read, nobody = logins._read_for_update, {"email": None, "ends": None, "plan": None}
        second = {"email": "two@acme.test", "ends": FAR, "plan": "pro", "checked_at": 1}

        def read_late():    # unreadable until the adapter answered, and slow
            found = read() if self.now > 10 else {}
            self.now += 5
            return found
        for before, after in (({"ends": FAR}, ("a@acme.test", "pro", FAR)),
                              ({"ends": 0}, (None, None, 0)),    # an end long past is one
                              ({"email": "a@acme.test", "ends": FAR, "plan": "pro"},
                               (None, None, FAR))):
            for gap in (False, True):   # whether its credentials were briefly unreadable first
                config._write_json(logins.path(), {"anthropic": {
                    "default": {**nobody, **before, "checked_at": 1}, "second": second}})
                if gap:
                    self.answer("default", None, None, ends=None)
                    logins.refresh(self.cfg, now=1 + logins.ASK_EVERY)
                self.answer("default", *after)
                self.now = 10
                with patch.object(logins, "_read_for_update", side_effect=read_late):
                    logins.renewed(self.cfg, "anthropic", "default")
                self.assertEqual(logins.since("anthropic"), (*after[:2], self.answered), gap)
                self.assertEqual(logins.read()["anthropic"]["default"]["checked_at"], self.now)
                self.assertEqual(logins.since("anthropic", "second"), ("two@acme.test", "pro", None))

    def test_a_replacement_is_when_its_ask_answered_however_early_the_tick_began(self):
        config._write_json(logins.path(), {"anthropic": {
            account: {"email": email, "ends": FAR, "plan": "pro", "checked_at": 10 - logins.ASK_EVERY}
            for account, email in (("default", "a@acme.test"), ("second", "two@acme.test"))}})
        self.answer("default", "a@acme.test", "pro")
        self.answer("second", "new@acme.test", "plus")
        writes, write = [], config._write_json
        self.now = 10
        with patch.object(config, "_write_json", side_effect=lambda path, data, **kw: (
                writes.append(json.loads(json.dumps(data))), write(path, data, **kw))):
            logins.remind(self.cfg)     # began at 10; default answers at 11, second at 12
        self.assertEqual(writes, [logins.read()])
        self.assertEqual(writes[0]["anthropic"], {
            "default": {"email": "a@acme.test", "ends": FAR, "plan": "pro", "checked_at": 10},
            "second": {"email": "new@acme.test", "ends": FAR, "plan": "plus", "checked_at": 10,
                       "replaced_at": 12}})


if __name__ == "__main__":
    unittest.main()
