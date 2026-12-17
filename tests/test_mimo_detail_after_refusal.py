"""A completed MiMo usage 403 still permits a plan reading in the same probe."""

import json
import unittest

from test_opencode import FIXTURES, OpenCodeFixture

API = "https://platform.xiaomimimo.com/api/v1/tokenPlan/"
TAB = r"""
const fs = require("node:fs");
global.location = {host: "platform.xiaomimimo.com"};
global.fetch = async (path, options) => {
    fs.appendFileSync(__dirname + "/fetches", path + " " + options.credentials + "\n");
    const file = __dirname + "/resp-tab_" + path.split("/").at(-1);
    const [status, ...body] = fs.readFileSync(file, "utf8").split("\n");
    const response = new Response(body.join("\n"), {status: Number(status)});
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

    def test_key(self):
        self.check_route("tokenPlan")

    def test_browser(self):
        self.FAKE_VENV = self.FAKE_VENV.replace('cat "$dir/bridge-eval"', 'exec node "$dir/eval.cjs" "$3"')
        (self.fake / "eval.cjs").write_text(TAB)
        self.fake_bridge()
        self.preselect_tab()
        self.answer("tokenPlan_usage", 401)
        self.check_route("tab")

    def check_route(self, route):
        expired = json.dumps({"code": 0, "data": {**self.detail, "expired": True}})
        active = json.dumps({"code": 0, "data": self.detail})
        malformed = '{"code":0,"data":{"expired":false,"expired":true}}'
        for usage, detail, interrupted, expected in (
            (self.usage, active, False, False),
            ("Forbidden", expired, False, True),
            (self.usage, malformed, False, None),
            ("", expired, True, None),
        ):
            with self.subTest(expected=expected, interrupted=interrupted):
                for log in ("asked-url", "asked-bridge", "fetches", "cli"):
                    (self.fake / log).unlink(missing_ok=True)
                self.answer(route + "_usage", 403, usage)
                self.answer(route + "_detail", 200, detail)
                proc = self.adapter("usage", env={"INTERRUPTED": "1" if interrupted else ""})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                answer = json.loads(proc.stdout)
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
                    self.assertEqual((self.fake / "fetches").read_text().splitlines(),
                                     [f"/api/v1/tokenPlan/{call} include" for call in calls])
                    self.assertEqual((self.fake / "cli").exists(), expected is not True)
                    self.assertEqual(self.asked_urls(), [] if expected else [API + "usage"])
                else:
                    self.assertEqual(self.asked_urls(), [API + call for call in calls])


if __name__ == "__main__":
    unittest.main()
