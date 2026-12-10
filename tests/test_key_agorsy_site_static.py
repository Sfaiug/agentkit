"""Static agorsy.com landing page, nginx vhost, and sync systemd units."""
import configparser, pathlib, re, shutil, subprocess, unittest

SITE, OWNER = pathlib.Path(__file__).resolve().parents[1] / "site", "".join(map(chr, (83, 102, 97, 105, 117, 103)))
CMDS = ("curl -fsSL https://agorsy.com/install | sh", "irm https://agorsy.com/install.ps1 | iex",
        "curl -fsSL https://agorsy.com/install | sh -s -- --client NAME")
DRIVER = """
const assert = require('assert'), fs = require('fs'), vm = require('vm'), html = fs.readFileSync(process.argv[1], 'utf8');
const seen = [], mk = (prompt = '', cmd = '') => ({ _t: '', get textContent() { return this._t; },
  set textContent(v) { this._t = v; seen.push(v); }, dataset: { prompt, cmd }, attrs: {}, fn: {},
  setAttribute(k, v) { this.attrs[k] = v; }, addEventListener(e, f) { this.fn[e] = f; }, click() { this.fn.click(); } });
const tabs = [...html.matchAll(/role="tab"[^>]*data-prompt="([^"]*)"[^>]*data-cmd="([^"]*)"/g)].map((m) => mk(m[1], m[2]));
const els = { prompt: mk(), cmd: mk(), copy: mk() }, nav = { clipboard: { writeText: () => Promise.reject(new Error('no')) } };
els.cmd._t = tabs[0].dataset.cmd; els.copy._t = 'Copy';
vm.runInNewContext(html.match(/<script>([\\s\\S]*?)<\\/script>/)[1], { navigator: nav, setTimeout: () => 1, clearTimeout() {},
  document: { querySelectorAll: () => tabs, getElementById: (id) => els[id] } });
(async () => {
  for (const i of [1, 2]) { tabs[i].click(); assert.strictEqual(els.cmd.textContent, tabs[i].dataset.cmd); }
  seen.length = 0; els.copy.click(); await new Promise((r) => setImmediate(r)); assert.deepStrictEqual(seen, ['Failed']);
  let got = ''; nav.clipboard.writeText = (t) => { got = t; return Promise.resolve(); }; seen.length = 0;
  els.copy.click(); await new Promise((r) => setImmediate(r)); assert.deepStrictEqual([got, ...seen], [tabs[2].dataset.cmd, 'Copied']);
  delete nav.clipboard; seen.length = 0; els.copy.click(); assert.deepStrictEqual(seen, ['Failed']);
})().catch((e) => { console.error(e); process.exit(1); });
"""


class AgorsySiteStatic(unittest.TestCase):
    def test_landing_page_commands_no_cdn_and_clipboard_rejection(self):
        html = (SITE / "index.html").read_text(encoding="utf-8")
        self.assertNotIn(OWNER, html)
        for expected in (*CMDS, "macOS &amp; Linux", "Windows", "Client"):
            self.assertIn(expected, html)
        self.assertEqual(set(re.findall(r"https?://[^\s\"'<>]+", html)),
                         {"https://agorsy.com/install", "https://agorsy.com/install.ps1"})
        self.assertIsNone(re.search(r"(?:src|href)\s*=\s*[\"']?//|@import|url\(", html, re.I))
        self.assertRegex(html, r"navigator\.clipboard\.writeText\([^;]+\.then\([^;]+\.catch\([^;]+Failed")
        if node := shutil.which("node"):
            res = subprocess.run([node, "-e", DRIVER, str(SITE / "index.html")], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

    def test_nginx_vhost_routes_and_no_default_server_or_ipv6only(self):
        conf = (SITE / "nginx.conf").read_text(encoding="utf-8")
        for forbidden in ("default_server", "ipv6only", OWNER):
            self.assertNotIn(forbidden, conf)
        for pat in (r"listen\s+80\s*;", r"server_name\s+agorsy\.com\s+www\.agorsy\.com\s*;", r"root\s+/var/www/agorsy\s*;"):
            self.assertRegex(conf, rf"(?m)^\s*{pat}")
        found = re.findall(r"(?m)^\s*location\s+([^{]+?)\s*\{((?:[^{}]|\{[^{}]*\})*)\}", conf)
        blocks = {tuple(head.split()): body for head, body in found}
        self.assertEqual(len(found), len(blocks))
        for route, target in ((("=", "/install"), "/get.sh"), (("=", "/install.ps1"), "/install.ps1"), (("=", "/join"), "/join.sh")):
            self.assertIn(target, blocks[route])
            self.assertRegex(blocks[route], r"default_type\s+text/plain\s*;[\s\S]*charset\s+utf-8\s*;")
        self.assertTrue(("/agentkit.git/",) in blocks and "index.html" in blocks[("/",)])

    def test_systemd_sync_units(self):
        for name, sec in (("agorsy-sync.service", "Service"), ("agorsy-sync.timer", "Timer")):
            raw, cp = (SITE / name).read_text(encoding="utf-8"), configparser.ConfigParser(interpolation=None)
            cp.read_string(raw)
            self.assertTrue({"Unit", sec} <= set(cp.sections()) and "site/sync.sh" in raw and OWNER not in raw)
            self.assertEqual((cp["Service"]["Type"], cp["Service"]["ExecStart"]) if sec == "Service" else cp["Timer"]["OnUnitActiveSec"],
                             ("oneshot", "/opt/agentkit/site/sync.sh /opt/agentkit /var/www/agorsy") if sec == "Service" else "2min")


if __name__ == "__main__":
    unittest.main()
