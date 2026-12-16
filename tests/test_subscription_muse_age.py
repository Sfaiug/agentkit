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
            again = clock.return_value = finished + muse_usage.CACHE_TTL
            self.assertEqual(muse_usage.cached(), {**answer, "measured_at": again})
            self.assertEqual(connection.return_value.request.call_count, 2)
            # The replacement's identical reading, now cached, cannot redate the earlier hit.
            self.assertEqual(self.measured(hit), started)
        self.assertNotIn("fetched_at", answer)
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

    def test_a_quota_record_is_dated_by_its_time_before_its_bytes(self):
        quota = config.STATE / "usage-meta.second.json"
        spent = [{"name": "quota", "used": 100, "resets_at": time.time() + 3600,
                  "window_secs": 18000}]

        read = muse_usage.read

        def record(meters, when):
            quota.write_text(json.dumps({"meters": meters}))
            os.utime(quota, (when, when))

        def replaced_after_read(path):
            data = read(path)
            if path == quota:
                record([{**spent[0], "resets_at": spent[0]["resets_at"] + 100}], 9010)
            return data

        record(spent, 9000)
        with patch.object(muse_usage, "read", side_effect=replaced_after_read):
            answer = muse_usage.cached()
        self.assertEqual((answer["meters"], self.measured(answer)), (spent, 9000))
        # An answer that does not say when it was read has no age, whatever files hold.
        self.assertIsNone(self.measured({"meters": spent, "error": None}))


if __name__ == "__main__":
    unittest.main()
