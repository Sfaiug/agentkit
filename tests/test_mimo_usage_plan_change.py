"""MiMo's token plan can change or expire between usage readings on the same login."""

import json
import unittest

from test_opencode import FIXTURES, OpenCodeFixture


class PlanChange(OpenCodeFixture):
    def setUp(self):
        super().setUp()
        self.write_config("tp-dummy")
        self.fake_curl()
        self.answer("tokenPlan_usage", 200, (FIXTURES / "mimo-tokenplan-usage.json").read_text())

    def reading(self):
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        answer = json.loads(proc.stdout)
        self.assertEqual(answer["provider"], "mimo")
        self.assertIsNone(answer["error"])
        return answer

    def assert_expired(self, answer):
        self.assertIsNone(answer["plan"])
        self.assertEqual(answer["meters"], [])
        self.assertIn("expired", answer["none"])

    def test_browser_reports_a_change_then_expiry_even_with_a_month_meter(self):
        self.fake_bridge()
        self.preselect_tab()
        payload = self.bridge_payload()
        self.bridge_answer(payload)
        first = self.reading()
        self.assertEqual(first["plan"], "Standard")
        self.assertIn("month", [m["name"] for m in first["meters"]])
        payload["detail"]["planName"] = "Pro Plus"
        self.bridge_answer(payload)
        self.assertEqual(self.reading(), {**first, "plan": "Pro Plus"})
        payload["detail"]["expired"] = True
        self.bridge_answer(payload)
        self.assert_expired(self.reading())
        self.assertEqual(self.asked_urls(), [])
        self.assertEqual(len(self.asked_bridge()), 3)

    def test_a_failed_or_malformed_browser_answer_cannot_clear_the_plan(self):
        self.fake_bridge()
        self.preselect_tab()
        payload = self.bridge_payload()
        payload["detail"]["expired"] = True
        for ok in (False, "true"):
            self.bridge_answer({**payload, "ok": ok})
            self.assertNotIn("plan", self.reading())

    def test_failed_transfers_cannot_confirm_expiry(self):
        self.FAKE_VENV += "exit 1\n"
        self.FAKE_CURL += 'if [ "$name" = tokenPlan_detail ]; then exit 18; fi\n'
        self.fake_curl()
        self.fake_bridge()
        self.preselect_tab()
        payload = self.bridge_payload()
        payload["detail"]["expired"] = True
        self.bridge_answer(payload)
        self.answer("tokenPlan_detail", 200, json.dumps({"code": 0, "data": payload["detail"]}))
        self.assertNotIn("plan", self.reading())

    def test_key_uses_name_then_code_and_keeps_meters_without_either(self):
        detail = self.bridge_payload()["detail"]
        for fields, expected in (
            (detail, "Standard"),
            ({"planCode": "pro_plus"}, "pro_plus"),
            ({"planName": "  ", "planCode": "standard"}, "standard"),
            ({"planName": "unknown", "planCode": " standard "}, "standard"),
            ({"planName": 42, "planCode": "standard"}, "standard"),
            ({"planName": "Pro\nPlus", "planCode": []}, None),
            ({"planName": {}, "planCode": " "}, None),
            ({"expired": "true"}, None),
            ({"expired": 1}, None),
            ({}, None),
        ):
            with self.subTest(fields=fields):
                data = {"currentPeriodEnd": detail["currentPeriodEnd"], **fields}
                self.answer("tokenPlan_detail", 200, json.dumps({"code": 0, "data": data}))
                answer = self.reading()
                self.assertEqual(len(answer["meters"]), 3)
                if expected is None:
                    self.assertNotIn("plan", answer)
                else:
                    self.assertEqual(answer["plan"], expected)

    def test_only_confirmed_expiry_clears_the_plan_even_without_a_period_end(self):
        expired = {"code": 0, "data": {"expired": True}}
        self.answer("tokenPlan_detail", 200, json.dumps(expired))
        self.assert_expired(self.reading())
        for status, body in ((500, json.dumps(expired)), (200, json.dumps({**expired, "code": 1})),
                             (200, '{"code":0,"data":null}'), (200, '{"code":0,"data":')):
            with self.subTest(status=status, body=body):
                self.answer("tokenPlan_detail", status, body)
                answer = self.reading()
                self.assertNotIn("plan", answer)
                self.assertEqual(answer["meters"], [])


if __name__ == "__main__":
    unittest.main()
