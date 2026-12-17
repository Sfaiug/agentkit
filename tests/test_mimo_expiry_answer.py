"""The MiMo usage adapter copies boolean detail.expired onto its JSON answer."""

import json
import unittest

from test_opencode import FIXTURES, OpenCodeFixture

MALFORMED_EXPIRY = (None, "true", "false", 1, 0, [], {})
CLI_METERS = [{"name": "month", "used": 12, "resets_at": 4102444800, "window_secs": 2592000}]
USE_FIXTURE = object()


class MimoExpiryAnswer(OpenCodeFixture):
    def setUp(self):
        super().setUp()
        self.write_config("tp-dummy")
        self.fake_curl()
        self.usage_body = (FIXTURES / "mimo-tokenplan-usage.json").read_text()
        self.detail_data = json.loads((FIXTURES / "mimo-tokenplan-detail.json").read_text())["data"]
        self.cli = self.bin / "mimo"
        self.set_cli(None)

    def set_cli(self, meters):
        if meters is None:
            self.cli.write_text("#!/bin/sh\nexit 1\n")
        else:
            self.cli.write_text("#!/bin/sh\necho '" + json.dumps({"meters": meters}) + "'\n")
        self.cli.chmod(0o755)

    def reading(self):
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        answer = json.loads(proc.stdout)
        self.assertEqual(answer["provider"], "mimo")
        self.assertIsNone(answer["error"])
        return answer

    def setup_route(self, route):
        (self.home / "fake" / "asked-url").unlink(missing_ok=True)
        if route == "browser":
            if not (self.home / ".local/share/browser-bridge").exists():
                self.fake_bridge()
                self.preselect_tab()
            self.answer("tokenPlan_usage", 401)
            self.answer("tokenPlan_detail", 401)
        else:
            self.answer("tokenPlan_usage", 200, self.usage_body)

    def reply(self, route, detail, usage=USE_FIXTURE, status=200):
        payload = self.bridge_payload()
        if route == "browser":
            self.bridge_answer({
                **payload,
                "usage": payload["usage"] if usage is USE_FIXTURE else usage,
                "detail": detail,
            })
        else:
            if usage is USE_FIXTURE:
                self.answer("tokenPlan_usage", 200, self.usage_body)
            else:
                usage_raw = usage if isinstance(usage, str) else json.dumps({"code": 0, "data": usage})
                self.answer("tokenPlan_usage", 200, usage_raw)
            detail_raw = detail if isinstance(detail, str) else json.dumps({"code": 0, "data": detail})
            self.answer("tokenPlan_detail", status, detail_raw)

    def test_boolean_missing_and_malformed_expiry_on_accepted_detail(self):
        base = {k: v for k, v in self.detail_data.items() if k != "expired"}
        for route in ("key", "browser"):
            self.setup_route(route)
            # true clears plan and meters even with valid counters and plan name
            with self.subTest(route=route, expired=True):
                self.reply(route, {**base, "expired": True})
                answer = self.reading()
                self.assertIs(answer["expired"], True)
                self.assertIsNone(answer["plan"])
                self.assertEqual(answer["meters"], [])
                self.assertIn("expired", answer["none"])
                self.assertEqual(set(answer), {"provider", "meters", "error", "plan", "expired", "none"})
            # false is preserved (never dropped by jq //) alongside plan naming and meters
            for fields, want_plan in (
                ({"expired": False}, "Standard"),
                ({"planName": " ", "planCode": "pro_plus", "expired": False}, "pro_plus"),
                ({"planName": "unknown", "planCode": "", "expired": False}, None),
            ):
                with self.subTest(route=route, fields=fields):
                    self.reply(route, {**base, **fields})
                    answer = self.reading()
                    self.assertIs(answer["expired"], False)
                    self.assertEqual([m["name"] for m in answer["meters"]], ["plan", "compensation", "month"])
                    self.assertNotIn("none", answer)
                    if want_plan is None:
                        self.assertNotIn("plan", answer)
                    else:
                        self.assertEqual(answer["plan"], want_plan)
            # missing and malformed non-boolean values omit expired and keep meters/plan
            for label, detail in (
                ("missing", base),
                *((f"malformed:{type(v).__name__}:{v!r}", {**base, "expired": v}) for v in MALFORMED_EXPIRY),
            ):
                with self.subTest(route=route, case=label):
                    self.reply(route, detail)
                    answer = self.reading()
                    self.assertNotIn("expired", answer)
                    self.assertEqual(answer["plan"], "Standard")
                    self.assertEqual([m["name"] for m in answer["meters"]], ["plan", "compensation", "month"])
                    self.assertNotIn("none", answer)
            if route == "browser":
                self.assertEqual(self.asked_urls(), [])

    def test_rejected_detail_never_sets_expired(self):
        rejected = (
            (500, '{"code":0,"data":{"expired":true}}'),
            (500, '{"code":0,"data":{"expired":false}}'),
            (200, '{"code":1,"data":{"expired":true}}'),
            (200, '{"code":1,"data":{"expired":false}}'),
            (200, '{"code":1e-400,"data":{"expired":true}}'),
            (200, '{"code":0,"data":{"expired":false,"expired":true}}'),
            (200, '{"code":0,"data":{"expired":true,"expired":false}}'),
            (200, '{"code":0,"data":{"expired":false,"currentPeriodEnd":NaN}}'),
            (200, '{"code":0,"data":{"expired":tr\x00ue}}'),
            (200, '{"code":0,"data":null}'),
            (200, '{"code":0,"data":[]}'),
            (200, '{"code":0,"data":false}'),
            (200, '{"code":0}'),
            (200, '{"code":0,"data":{"expired":false'),
        )
        self.setup_route("key")
        for status, body in rejected:
            with self.subTest(route="key", status=status, body=body):
                self.reply("key", body, status=status)
                answer = self.reading()
                self.assertNotIn("expired", answer)
                self.assertNotIn("plan", answer)
                self.assertEqual(answer["meters"], [])
                self.assertIn("none", answer)

        self.setup_route("browser")
        payload = self.bridge_payload()
        for ok in (False, "true"):
            for flag in (False, True):
                with self.subTest(route="browser", ok=ok, expired=flag):
                    self.bridge_answer({**payload, "ok": ok, "detail": {**self.detail_data, "expired": flag}})
                    answer = self.reading()
                    self.assertNotIn("expired", answer)
                    self.assertNotIn("plan", answer)
                    self.assertEqual(answer["meters"], [])
                    self.assertIn("none", answer)
        for bad_host in ("console.acme.test", "http://platform.xiaomimimo.com",
                         "platform.xiaomimimo.com\n", "", None, False):
            for flag in (False, True):
                with self.subTest(route="browser", host=bad_host, expired=flag):
                    (self.home / "fake" / "asked-url").unlink(missing_ok=True)
                    (self.home / "fake" / "asked-bridge").unlink(missing_ok=True)
                    case = {**payload, "detail": {**self.detail_data, "expired": flag}}
                    if bad_host is False:
                        del case["host"]
                    else:
                        case["host"] = bad_host
                    self.bridge_answer(case)
                    answer = self.reading()
                    self.assertNotIn("expired", answer)
                    self.assertNotIn("plan", answer)
                    self.assertEqual(answer["meters"], [])
                    self.assertIn("no Xiaomi login", answer["none"])
                    self.assertIn("location.href", self.asked_bridge()[-1])
                    self.assertEqual(self.asked_urls(),
                                     ["https://platform.xiaomimimo.com/api/v1/tokenPlan/usage"])
        for _, body in rejected[2:]:
            with self.subTest(route="browser", body=body):
                self.reply("browser", body)
                answer = self.reading()
                self.assertNotIn("expired", answer)
                self.assertNotIn("plan", answer)
                self.assertEqual(answer["meters"], [])
                self.assertIn("none", answer)

    def test_valid_detail_without_usable_counters_and_cli_or_key_fallback(self):
        payload = self.bridge_payload()
        for route in ("key", "browser"):
            self.setup_route(route)
            for usage, detail, want_expired in (
                ({"usage": {"items": []}}, {**self.detail_data, "planName": "Pro Plus", "expired": False}, False),
                (None, {"planName": "Pro Plus", "expired": False}, False),
                ('{"code":1,"data":null}', {"planName": "Pro Plus", "expired": False}, False),
                (payload["usage"], {"planName": "Pro Plus", "expired": False}, False),
                ({"usage": {"items": []}}, {"planName": "Pro Plus"}, None),
                ({"usage": {"items": []}}, {"planName": "Pro Plus", "expired": "false"}, None),
                (None, {"planName": "Pro Plus", "expired": True}, True),
            ):
                with self.subTest(route=route, usage=usage, detail=detail):
                    (self.home / "fake" / "asked-url").unlink(missing_ok=True)
                    self.reply(route, detail, usage=usage)
                    answer = self.reading()
                    self.assertEqual(answer["meters"], [])
                    self.assertIn("none", answer)
                    if want_expired is True:
                        self.assertIs(answer["expired"], True)
                        self.assertIsNone(answer["plan"])
                        self.assertIn("expired", answer["none"])
                        if route == "browser":
                            self.assertEqual(self.asked_urls(), [])
                    else:
                        self.assertEqual(answer["plan"], "Pro Plus")
                        self.assertNotIn("MiMo plan expired", answer["none"])
                        if want_expired is False:
                            self.assertIs(answer["expired"], False)
                        else:
                            self.assertNotIn("expired", answer)

        # CLI meters arriving after a meterless accepted browser detail keep expired/omission,
        # while confirmed expiry still settles before CLI or key.
        self.setup_route("browser")
        self.set_cli(CLI_METERS)
        for detail, want_expired in (
            ({**self.detail_data, "expired": False}, False),
            ({"planName": "Standard"}, None),
            ({"planName": "Standard", "expired": "false"}, None),
            ({**self.detail_data, "expired": True}, True),
        ):
            with self.subTest(cli=True, detail=detail):
                (self.home / "fake" / "asked-url").unlink(missing_ok=True)
                self.reply("browser", detail, usage={"usage": {"items": []}})
                answer = self.reading()
                self.assertEqual(self.asked_urls(), [])
                if want_expired is True:
                    self.assertIs(answer["expired"], True)
                    self.assertIsNone(answer["plan"])
                    self.assertEqual(answer["meters"], [])
                    self.assertIn("expired", answer["none"])
                else:
                    self.assertEqual(answer["plan"], "Standard")
                    self.assertEqual(answer["meters"], CLI_METERS)
                    self.assertNotIn("none", answer)
                    if want_expired is False:
                        self.assertIs(answer["expired"], False)
                    else:
                        self.assertNotIn("expired", answer)

        # A later accepted key detail replaces expired: omitting or malformed drops any
        # earlier browser false (with or without key meters); a rejected key detail keeps it.
        self.set_cli(None)
        self.reply("browser", {**self.detail_data, "expired": False}, usage={"usage": {"items": []}})
        for expiry in ({}, {"expired": "true"}):
            for with_meters in (True, False):
                with self.subTest(key_fallback=expiry, with_meters=with_meters):
                    usage_val = payload["usage"] if with_meters else {"usage": {"items": []}}
                    self.answer("tokenPlan_usage", 200, json.dumps({"code": 0, "data": usage_val}))
                    key_detail = {"planName": "Pro Plus", "planCode": "pro_plus",
                                  "currentPeriodEnd": self.detail_data["currentPeriodEnd"], **expiry}
                    self.answer("tokenPlan_detail", 200, json.dumps({"code": 0, "data": key_detail}))
                    answer = self.reading()
                    self.assertNotIn("expired", answer)
                    self.assertEqual(answer["plan"], "Pro Plus")
                    self.assertEqual(len(answer["meters"]), 3 if with_meters else 0)
                    self.assertEqual("none" in answer, not with_meters)

        self.answer("tokenPlan_detail", 200, '{"code":0,"data":null}')
        rejected_key = self.reading()
        self.assertIs(rejected_key["expired"], False)
        self.assertEqual(rejected_key["plan"], "Standard")
        self.assertEqual(rejected_key["meters"], [])
        self.assertIn("none", rejected_key)

        self.answer("tokenPlan_detail", 200, json.dumps({"code": 0, "data": {"expired": True}}))
        expired_answer = self.reading()
        self.assertIs(expired_answer["expired"], True)
        self.assertIsNone(expired_answer["plan"])
        self.assertEqual(expired_answer["meters"], [])
        self.assertIn("expired", expired_answer["none"])


if __name__ == "__main__":
    unittest.main()
