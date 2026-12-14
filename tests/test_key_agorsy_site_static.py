"""Static agorsy.com landing page, nginx vhost, and sync systemd units."""
import configparser, html.parser, json, pathlib, re, shutil, subprocess, unittest

SITE = pathlib.Path(__file__).resolve().parents[1] / "site"
TABS = (("macOS & Linux", "curl -fsSL https://agorsy.com/install | sh"), ("Windows", "irm https://agorsy.com/install.ps1 | iex"),
        ("Client", "curl -fsSL https://agorsy.com/install | sh -s -- --client NAME"))
DRIVER = """
const assert = require('assert'), fs = require('fs'), vm = require('vm');
const html = fs.readFileSync(process.argv[1], 'utf8'), expected = JSON.parse(process.argv[2]), seen = [], q = [];
const mk = (prompt = '', cmd = '') => ({ _t: '', get textContent() { return this._t; }, set textContent(v) { this._t = v; seen.push(v); },
  dataset: { prompt, cmd }, fn: {}, setAttribute() {}, addEventListener(e, f) { this.fn[e] = f; }, click() { this.fn.click(); } });
const tabs = [...html.matchAll(/role="tab"[^>]*data-prompt="([^"]*)"[^>]*data-cmd="([^"]*)"/g)].map((m) => mk(m[1], m[2]));
const els = { prompt: mk('$'), cmd: mk(), copy: mk() }, nav = { clipboard: {} }, tick = () => new Promise((r) => setImmediate(r));
let clip = ''; els.cmd._t = html.match(/id="cmd">([^<]*)</)[1]; els.copy._t = 'Copy';
vm.runInNewContext(html.match(/<script>([\\s\\S]*?)<\\/script>/)[1], { navigator: nav, setTimeout: () => 1, clearTimeout() {},
  document: { querySelectorAll: () => tabs, getElementById: (id) => els[id] } });
(async () => {
  assert.strictEqual(els.cmd.textContent, expected[0]);
  for (const i of [1, 2, 0]) { tabs[i].click(); assert.strictEqual(els.cmd.textContent, expected[i]); }
  nav.clipboard.writeText = () => Promise.reject(new Error('no')); seen.length = 0; els.copy.click(); await tick(); assert.deepStrictEqual(seen, ['Failed']);
  nav.clipboard.writeText = (t) => { clip = t; return Promise.resolve(); }; seen.length = 0; els.copy.click(); await tick(); assert.deepStrictEqual([clip, ...seen], [expected[0], 'Copy', 'Copied']);
  nav.clipboard.writeText = (t) => new Promise((res, rej) => q.push({ ok: () => { clip = t; res(); }, no: () => rej(new Error('no')) }));
  els.copy.click(); tabs[1].click(); q.shift().ok(); await tick(); assert.strictEqual(els.copy.textContent, 'Copy');
  els.copy.click(); tabs[2].click(); q.shift().no(); await tick(); assert.strictEqual(els.copy.textContent, 'Copy');
  tabs[0].click(); els.copy.click(); tabs[1].click(); els.copy.click();
  if (q.length === 2) { q.pop().ok(); await tick(); q.shift().ok(); await tick(); } else { while (q.length) { q.shift().ok(); await tick(); } } assert.deepStrictEqual([clip, els.copy.textContent], [expected[1], 'Copied']);
  els.copy.click(); els.copy.click();
  if (q.length === 2) { q.pop().no(); await tick(); q.shift().ok(); await tick(); } else { q.shift().ok(); await tick(); q.shift().no(); await tick(); } assert.strictEqual(els.copy.textContent, 'Failed');
  delete nav.clipboard; seen.length = 0; els.copy.click(); assert.deepStrictEqual(seen, ['Failed']);
})().catch((e) => { console.error(e); process.exit(1); });
"""

class Parser(html.parser.HTMLParser):
    def __init__(self): super().__init__(); self.items, self.ext, self.cur = [], [], None
    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag in {"link", "iframe", "object", "embed", "base"} or any(k.endswith(("src", "href")) or k in {"srcset", "action", "formaction", "poster", "data", "http-equiv"} for k in d):
            self.ext.append(tag)
        if d.get("role") == "tab": self.cur = ("tab", d.get("data-cmd"), [])
        elif d.get("id") == "cmd": self.cur = ("cmd", None, [])
    def handle_data(self, data):
        if self.cur: self.cur[2].append(data)
    def handle_endtag(self, tag):
        if self.cur and tag in {"button", "code"}: self.items.append((self.cur[0], "".join(self.cur[2]), self.cur[1])); self.cur = None

class AgorsySiteStatic(unittest.TestCase):
    def test_landing_page_commands_no_cdn_and_clipboard_rejection(self):
        html, p = (SITE / "index.html").read_text(encoding="utf-8"), Parser()
        p.feed(html)
        self.assertEqual((p.items, p.ext), ([("tab", k, v) for k, v in TABS] + [("cmd", TABS[0][1], None)], []))
        self.assertEqual(set(re.findall(r"[a-z][a-z0-9+.-]*://[^\s\"'<>]+", html, re.I)), {"https://agorsy.com/install", "https://agorsy.com/install.ps1"})
        self.assertIsNone(re.search(r"@import|url\s*\(|github\.com|[\"'`(]\s*//", html, re.I))
        self.assertIsNotNone(node := shutil.which("node"), "node is required")
        res = subprocess.run([node, "-e", DRIVER, str(SITE / "index.html"), json.dumps([c for _, c in TABS])], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

    def test_nginx_vhost_routes_and_no_default_server_or_ipv6only(self):
        conf = (SITE / "nginx.conf").read_text(encoding="utf-8")
        for forbidden in ("default_server", "ipv6only", "github.com"): self.assertNotIn(forbidden, conf.lower())
        for pat in (r"listen\s+80\s*;", r"server_name\s+agorsy\.com\s+www\.agorsy\.com\s*;", r"root\s+/var/www/agorsy\s*;"):
            self.assertRegex(conf, rf"(?m)^\s*{pat}")
        found = re.findall(r"(?m)^\s*location\s+([^{]+?)\s*\{((?:[^{}]|\{[^{}]*\})*)\}", conf)
        blocks = {tuple(head.split()): body for head, body in found}
        self.assertEqual(len(found), len(blocks))
        for route, target in ((("=", "/install"), "/get.sh"), (("=", "/install.ps1"), "/install.ps1"), (("=", "/windows-machine.ps1"), "/windows-machine.ps1"), (("=", "/join"), "/join.sh")):
            self.assertRegex(blocks[route], rf"default_type\s+text/plain\s*;[\s\S]*charset\s+utf-8\s*;[\s\S]*try_files\s+{re.escape(target)}\s+=404\s*;")
        self.assertTrue(("/agentkit.git/",) in blocks and "index.html" in blocks[("/",)])

    def test_systemd_sync_units(self):
        for name, sec in (("agorsy-sync.service", "Service"), ("agorsy-sync.timer", "Timer")):
            raw, cp = (SITE / name).read_text(encoding="utf-8"), configparser.ConfigParser(interpolation=None)
            cp.read_string(raw)
            self.assertTrue({"Unit", sec} <= set(cp.sections()) and "site/sync.sh" in raw and "github.com" not in raw.lower())
            self.assertEqual((cp["Service"]["Type"], cp["Service"]["ExecStart"]) if sec == "Service" else (cp["Timer"]["OnUnitActiveSec"], cp["Timer"]["Unit"]),
                             ("oneshot", "/opt/agentkit/site/sync.sh /opt/agentkit /var/www/agorsy") if sec == "Service" else ("2min", "agorsy-sync.service"))


if __name__ == "__main__":
    unittest.main()
