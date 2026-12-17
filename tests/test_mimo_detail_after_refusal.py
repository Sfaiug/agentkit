"""A completed MiMo usage 403 still permits a plan reading in the same probe."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from test_opencode import FIXTURES, OpenCodeFixture

API = "https://platform.xiaomimimo.com/api/v1/tokenPlan/"
TAB = r"""
const fs = require("node:fs");
global.location = {host: process.env.TAB_HOST || "platform.xiaomimimo.com"};
if (process.env.TAB_PROTOCOL) global.location.protocol = process.env.TAB_PROTOCOL;
global.fetch = async (path, options) => {
    fs.appendFileSync(__dirname + "/fetches", path + " " + options.credentials + "\n");
    const stage = path.split("/").at(-1);
    const file = __dirname + "/resp-tab_" + stage;
    const [status, ...body] = fs.readFileSync(file, "utf8").split("\n");
    const response = new Response(body.join("\n"), {status: Number(status)});
    const url = process.env["TAB_URL_" + stage.toUpperCase()];
    if (url) Object.defineProperty(response, "url", {value: url});
    if (status === "403" && process.env.INTERRUPTED)
        response.arrayBuffer = async () => { throw new Error("transfer interrupted"); };
    return response;
};
eval(process.argv[2]).then(value => console.log(JSON.stringify(value)));
"""


class DetailAfterRefusal(OpenCodeFixture):
    def setUp(self):
        super().setUp()
        self.write_config("tp-dummy")
        self.FAKE_CURL += 'if [ "$name" = tokenPlan_usage ] && [ "$INTERRUPTED" ]; then exit 28; fi\n'
        self.fake_curl()
        self.fake = self.home / "fake"
        cli = self.bin / "mimo"
        cli.write_text('#!/bin/sh\necho "$1" >>"$HOME/fake/cli"\nexit 1\n')
        cli.chmod(0o755)
        self.usage = (FIXTURES / "mimo-tokenplan-usage.json").read_text()
        self.detail = self.bridge_payload()["detail"]
        self.expired = json.dumps({"code": 0, "data": {**self.detail, "expired": True}})

    def reading(self, **env):
        proc = self.adapter("usage", env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def assert_fetches(self, *calls):
        self.assertEqual((self.fake / "fetches").read_text().splitlines(),
                         [f"/api/v1/tokenPlan/{call} include" for call in calls])

    def test_key(self):
        self.check_route("tokenPlan")

    def test_curl_before_fail_with_body(self):
        # curl 7.74 rejects the option before making any request.
        self.FAKE_CURL = self.FAKE_CURL.replace("#!/bin/sh\n", """#!/bin/sh
for option in "$@"; do
  case "$option" in
    --no-fail-with-body) exit 2 ;;
    --libcurl) [ "$NO_LIBCURL" ] && exit 2 ;;
    --version) exit 0 ;;
  esac
done
""")
        self.fake_curl()
        self.answer("tokenPlan_detail", 200, self.expired)
        for status in (200, 403):
            for no_libcurl in ("", "1"):
                with self.subTest(status=status, no_libcurl=no_libcurl):
                    (self.fake / "asked-url").unlink(missing_ok=True)
                    self.answer("tokenPlan_usage", status, self.usage)
                    self.assertIs(self.reading(NO_LIBCURL=no_libcurl)["expired"], True)
                    self.assertEqual(self.asked_urls(), [API + "usage", API + "detail"])

    def test_curlrc_cannot_hide_an_incomplete_refusal(self):
        # curl can report exit 22 for both a complete and a broken transfer.
        calls = []
        expired = self.expired.encode()

        class Console(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                usage = self.path.endswith("/usage")
                body = b"Forbidden" if usage else expired
                self.send_response(403 if usage else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[:4] if usage and truncated else body)

            def log_message(self, *_):
                pass

        (self.bin / "curl").write_text(r"""#!/usr/bin/env bash
PATH=/usr/bin:/bin exec curl --proto =http "${@/https:\/\/platform.xiaomimimo.com/$LOCAL}"
""")
        with HTTPServer(("127.0.0.1", 0), Console) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                for option in ("fail", "fail-with-body"):
                    (self.home / ".curlrc").write_text(option + "\n")
                    for truncated in (False, True):
                        with self.subTest(option=option, truncated=truncated):
                            calls.clear()
                            answer = self.reading(LOCAL=f"http://127.0.0.1:{server.server_port}")
                            expected = ["/api/v1/tokenPlan/usage"]
                            if truncated:
                                self.assertNotIn("expired", answer)
                            else:
                                self.assertIs(answer["expired"], True)
                                expected.append("/api/v1/tokenPlan/detail")
                            self.assertEqual(calls, expected)
            finally:
                server.shutdown()
                thread.join()

    def browser(self):
        self.FAKE_VENV = self.FAKE_VENV.replace('cat "$dir/bridge-eval"', """
case "$3" in
  *location.href*) exit 0 ;;
  *document.readyState*) echo '"platform.xiaomimimo.com complete"' ;;
  *) exec node "$dir/eval.cjs" "$3" ;;
esac""")
        (self.fake / "eval.cjs").write_text(TAB)
        self.fake_bridge()
        self.preselect_tab()
        self.answer("tokenPlan_usage", 401)

    def test_browser(self):
        self.browser()
        self.check_route("tab")

    def test_other_host_returns_to_console_without_reading_detail(self):
        self.browser()
        self.answer("tab_detail", 200, self.expired)
        for status, body, env, expected_calls in (
            (403, "Forbidden", {"TAB_HOST": "console.acme.test"}, ("usage",)),
            (200, '{"code":0,"data":{}}', {"TAB_HOST": "console.acme.test"}, ("usage",)),
            (200, self.usage, {"TAB_HOST": "console.acme.test"}, ("usage",)),
            (200, '{"code":0,"data":{}}', {"TAB_PROTOCOL": "http:"}, ("usage",)),
            (200, '{"code":0,"data":{}}',
             {"TAB_URL_DETAIL": "https://console.acme.test/api/v1/tokenPlan/detail"},
             ("usage", "detail")),
            (200, '{"code":0,"data":{}}',
             {"TAB_URL_DETAIL": "http://platform.xiaomimimo.com/api/v1/tokenPlan/detail"},
             ("usage", "detail")),
        ):
            with self.subTest(status=status, env=env):
                for log in ("asked-url", "asked-bridge", "fetches"):
                    (self.fake / log).unlink(missing_ok=True)
                self.answer("tab_usage", status, body)
                answer = self.reading(**env)
                self.assertNotIn("expired", answer)
                self.assertNotIn("plan", answer)
                self.assertEqual(answer["meters"], [])
                self.assertIn("no Xiaomi login", answer["none"])
                self.assert_fetches(*expected_calls)
                self.assertIn("location.href", self.asked_bridge()[1])
                self.assertEqual(self.asked_urls(), [API + "usage"])

        # Same console host over HTTPS with matching response URLs is accepted.
        for log in ("asked-url", "asked-bridge", "fetches"):
            (self.fake / log).unlink(missing_ok=True)
        self.answer("tab_usage", 200, '{"code":0,"data":{}}')
        answer = self.reading(TAB_PROTOCOL="https:", TAB_URL_USAGE=API + "usage",
                              TAB_URL_DETAIL=API + "detail")
        self.assertIs(answer["expired"], True)
        self.assertEqual(self.asked_urls(), [])

    def test_detail_401_does_not_retry_a_refused_usage(self):
        self.browser()
        self.answer("tab_usage", 403, "Forbidden")
        self.answer("tab_detail", 401, "Unauthorized")
        self.assertNotIn("expired", self.reading())
        self.assert_fetches("usage", "detail")
        self.assertEqual(len(self.asked_bridge()), 1)
        self.assertEqual(self.asked_urls(), [API + "usage"])

    def test_usage_401_still_renews_once(self):
        self.browser()
        self.answer("tab_usage", 401, "Unauthorized")
        self.assertNotIn("expired", self.reading())
        self.assert_fetches("usage", "usage")
        self.assertIn("akRenew", self.asked_bridge()[1])
        self.assertEqual(self.asked_urls(), [API + "usage"])

    def check_route(self, route):
        active = json.dumps({"code": 0, "data": self.detail})
        malformed = '{"code":0,"data":{"expired":false,"expired":true}}'
        for usage, detail, interrupted, expected in (
            (self.usage, active, False, False),
            ("Forbidden", self.expired, False, True),
            (self.usage, malformed, False, None),
            ("", self.expired, True, None),
        ):
            with self.subTest(expected=expected, interrupted=interrupted):
                for log in ("asked-url", "asked-bridge", "fetches", "cli"):
                    (self.fake / log).unlink(missing_ok=True)
                self.answer(route + "_usage", 403, usage)
                self.answer(route + "_detail", 200, detail)
                answer = self.reading(INTERRUPTED="1" if interrupted else "")
                self.assertIsNone(answer["error"])
                self.assertEqual(answer["meters"], [])
                self.assertIn("none", answer)
                if expected is None:
                    self.assertNotIn("expired", answer)
                    self.assertNotIn("plan", answer)
                else:
                    self.assertIs(answer["expired"], expected)
                    self.assertEqual(answer["plan"], None if expected else "Standard")
                    if expected:
                        self.assertIn("expired", answer["none"])

                calls = ["usage"] if interrupted else ["usage", "detail"]
                if route == "tab":
                    self.assertEqual(len(self.asked_bridge()), 1)
                    self.assert_fetches(*calls)
                    self.assertEqual((self.fake / "cli").exists(), expected is not True)
                    self.assertEqual(self.asked_urls(), [] if expected else [API + "usage"])
                else:
                    self.assertEqual(self.asked_urls(), [API + call for call in calls])


if __name__ == "__main__":
    unittest.main()
