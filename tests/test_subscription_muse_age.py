"""A Muse frame keeps the age of the request that read it, even across a login change."""

import json
import os
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config
from agentkit.harness import muse, muse_usage


class MuseAge(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(muse_usage, "STEM", "usage-meta.second"))
        self.cache = config.STATE / "usage-meta.second-probe.json"

    def measured(self, answer):
        out = {"fetched_at": None}
        muse.usage_extra(out, {**answer, "account": "second"}, config.STATE)
        return out["fetched_at"]

    def refresh(self, **meters):
        auth = self.root / ".muse-second/muse/auth.json"
        auth.parent.mkdir(parents=True)
        auth.write_text("{}")

        def credential():
            clock.return_value += 10
            return "first", None

        started = time.time()
        frame = {"subscription": {"tier": "27681527378179523", **meters}}
        with patch.object(muse_usage, "AUTH", auth), \
                patch.dict(os.environ, META_API_KEY="", AK_MUSE_URL="https://acme.test"), \
                patch.object(muse_usage, "key_from_muse", side_effect=credential), \
                patch.object(muse_usage, "left", return_value=30), \
                patch.object(muse_usage.http.client, "HTTPSConnection") as connection, \
                patch.object(time, "time", return_value=started) as clock:
            response = connection.return_value.getresponse.return_value
            response.status = 200

            def stream():
                clock.return_value += 5
                auth.write_text(json.dumps({"providers": {"meta": {"api_key": "replacement"}}}))
                clock.return_value += 5
                yield b"data: " + json.dumps(frame).encode()

            response.__iter__.side_effect = stream
            answer = muse_usage.cached()
            finished = clock.return_value
            self.assertEqual(self.measured(answer), started)
            saved = self.cache.read_bytes()
            # The lookup and stream must not eat into the cooldown after the response.
            for at in (started + muse_usage.CACHE_TTL, finished + muse_usage.CACHE_TTL - 1):
                clock.return_value = at
                hit = muse_usage.cached()
                connection.return_value.request.assert_called_once()
                self.assertEqual(self.cache.read_bytes(), saved)
                self.assertEqual(hit, answer)
                self.assertEqual(self.measured(hit), started)
            clock.return_value = finished + muse_usage.CACHE_TTL
            muse_usage.cached()
            self.assertEqual(connection.return_value.request.call_count, 2)
        self.assertNotIn("fetched_at", answer)
        self.assertNotIn("started_at", answer)
        self.assertEqual(answer["plan"], "High Usage")
        return answer

    def test_request_spanning_replacement(self):
        hit = self.refresh(window={"used_percent": 20, "resets_at": 20000})
        self.assertEqual(hit["meters"][0]["used"], 20)
        self.assertIsNone(hit["error"])

    def test_tier_only_frame(self):
        hit = self.refresh()
        self.assertEqual(hit["meters"], [])
        self.assertEqual(hit["error"], "unknown: subscription frame carried no meters")

    def test_only_the_same_frame_can_date_an_answer(self):
        answer = muse_usage.result([{"name": "window", "used": 100, "resets_at": 20000}])
        for saved, returned in (({"plan": "Power Usage"}, {"plan": "High Usage"}),
                                ({"plan": None}, {}), ({}, {"plan": None})):
            with self.subTest(saved=saved, returned=returned):
                self.cache.write_text(json.dumps({**answer, **saved, "fetched_at": 9999}))
                self.assertIsNone(self.measured({**answer, **returned}))
                self.assertEqual(self.measured({**answer, **saved}), 9999)

    def test_quota_without_error_matches_only_the_frameless_answer(self):
        answer = muse_usage.result([{"name": "quota", "used": 100, "resets_at": 20000}])
        quota = config.STATE / "usage-meta.second.json"
        quota.write_text(json.dumps({"meters": answer["meters"]}))
        os.utime(quota, (9000, 9000))
        self.cache.write_text(json.dumps({**answer, "plan": None, "fetched_at": 8000}))
        self.assertEqual(self.measured(answer), 9000)
        self.assertEqual(self.measured({**answer, "plan": None}), 8000)


if __name__ == "__main__":
    unittest.main()
