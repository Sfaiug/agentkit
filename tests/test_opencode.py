"""OpenCode plugs in as a harness: the adapter's verbs, its screen rules, its tokens.

Offline and deterministic: a stub `opencode` on PATH answers `run`, `session export` and
`auth list` with canned output, every HOME is a temporary directory, and the panes are the
real 2.0.13 captures under tests/fixtures/.  Nothing here contacts a provider -- the one
live proof, a real headless turn through the adapter, is the task's proof command, run by
hand on the host.  Never print or copy a real API key here; the only keys in this file are
the stub's blanks and dummies.
"""

import calendar
from contextlib import ExitStack, closing, redirect_stdout
import datetime
import io
import json
import os
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, done_check, history, orch, stop, transitions, watch  # noqa: E402

ADAPTER = str(REPO / "adapters/opencode.sh")
FIXTURES = REPO / "tests/fixtures"

STUB = """#!/usr/bin/env bash
# canned opencode for tests/test_opencode.py: run cats $STUB_EVENTS and exits $STUB_RC,
# session export cats $STUB_EXPORT, auth list prints $STUB_AUTH_LIST, `api model.list` cats
# $STUB_MODEL_LIST and exits $STUB_LIST_RC (and fails without one), `api integration.list`,
# `api provider.list` and `api config.get` print $STUB_INTEGRATION_LIST, $STUB_PROVIDER_LIST
# and $STUB_CONFIG_GET, `api --standalone config.get` $STUB_STANDALONE_CONFIG_GET, else the
# same; provider.list lists none until integration.list was asked under this HOME, as a fresh
# service lists none before its plugins are active.  Every argv lands in $STUB_ARGV_LOG, and
# run's OPENCODE_CONFIG_CONTENT in $STUB_ARGV_LOG.content.
[ -n "${STUB_ARGV_LOG:-}" ] && printf '%s\\n' "$*" >>"$STUB_ARGV_LOG"
[ "$1" = api ] && [ "${STUB_API_RC:-0}" -ne 0 ] && exit "$STUB_API_RC"
case "$1 ${2:-}" in
  run*) [ -n "${STUB_ARGV_LOG:-}" ] && printf '%s\\n' "$OPENCODE_CONFIG_CONTENT" >"$STUB_ARGV_LOG.content"
        cat -- "$STUB_EVENTS"; exit "${STUB_RC:-0}" ;;
  "api model.list") cat -- "$STUB_MODEL_LIST" && exit "${STUB_LIST_RC:-0}" ;;
  "api integration.list") : >"$HOME/.stub-plugins-active"; printf '%s' "${STUB_INTEGRATION_LIST:-}" ;;
  "api provider.list") [ -e "$HOME/.stub-plugins-active" ] || STUB_PROVIDER_LIST='{"data":[]}'
                       printf '%s' "${STUB_PROVIDER_LIST:-}" ;;
  "api config.get") printf '%s' "${STUB_CONFIG_GET:-}" ;;
  "api --standalone") printf '%s' "${STUB_STANDALONE_CONFIG_GET:-${STUB_CONFIG_GET:-}}" ;;
  session*) cat -- "$STUB_EXPORT" ;;
  "auth export"*) printf '%s' "${STUB_AUTH_EXPORT:-[]}" ;;
  auth*) printf '%s' "${STUB_AUTH_LIST:-[]}" ;;
  --version*) echo "opencode v9.9.9-test" ;;
  *) echo "stub opencode: $*" >&2; exit 2 ;;
esac
"""

def listed(*ids):
    """`opencode auth list` as 2.0.24 prints it: every provider holding a saved login."""
    return json.dumps([{"id": i, "name": i.title(), "connections": [
        {"type": "credential", "id": f"cred_{i}", "label": i.title(), "method": "key"}]}
        for i in ids], indent=4)


EVENTS_OK = """\
{"type": "step_start", "timestamp": 1, "sessionID": "ses_first", "part": {"type": "step-start"}}
{"type": "text", "timestamp": 2, "sessionID": "ses_first", "part": {"type": "text", "text": "hello"}}
{"type": "step_finish", "timestamp": 3, "sessionID": "ses_first", "part": {"type": "step-finish", "reason": "stop", "tokens": {"input": 90, "output": 8, "reasoning": 2, "cache": {"read": 10, "write": 0}}}}
{"type": "text", "timestamp": 4, "sessionID": "ses_last", "part": {"type": "text", "text": "world"}}
"""

EXPORT_OK = """\
{"info": {"id": "ses_last", "tokens": {"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 50, "write": 0}}}}
"""

EVENTS_AUTH_ERROR = """\
{"type": "step_start", "timestamp": 1, "sessionID": "ses_bad", "part": {"type": "step-start"}}
{"type": "error", "timestamp": 2, "sessionID": "ses_bad", "error": {"type": "provider.auth", "message": "Invalid API Key", "status": 401}}
"""


class OpenCodeFixture(unittest.TestCase):
    def setUp(self):
        for d in (os.environ.get("TMPDIR", ""), tempfile.gettempdir(), "/tmp", "/var/tmp", str(REPO)):
            if d.startswith("/") and len(d) < 3500 and not {".", ".."}.intersection(d.split("/")) and all(32 <= ord(c) <= 126 and c != ":" for c in d):
                try: self.tmp = tempfile.TemporaryDirectory(prefix="ak-test-opencode-", dir=d); break
                except OSError: pass
        else: self.tmp = tempfile.TemporaryDirectory(prefix="ak-test-opencode-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.bin / "opencode").write_text(STUB)
        (self.bin / "opencode").chmod(0o755)
        # every verb here is asked about MiMo, as ak names the provider of a mimo/ model
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin",
                    "AGENTKIT_SESSION": "fakesession", "AGENTKIT_PROVIDER": "mimo",
                    "STUB_PROVIDER_LIST": '{"data":[]}', "STUB_CONFIG_GET": "[]"}
        self.cfgdir = self.home / ".config" / "opencode"
        self.argv_log = self.root / "argv.log"

    def adapter(self, *args, **kwargs):
        env = dict(self.env)
        env.update(kwargs.pop("env", {}))
        return subprocess.run([ADAPTER, *args], capture_output=True, text=True,
                              env=env, **kwargs)

    def write_config(self, key):
        self.cfgdir.mkdir(parents=True, exist_ok=True)
        (self.cfgdir / "opencode.json").write_text(json.dumps(
            {"provider": {"mimo": {"options": {"apiKey": key}}}}))

    # A fake `curl` beside the stub `opencode`: each console call is answered from
    # the `resp-<call>` file the test writes -- the code on the first line, the body
    # on the rest, 000 with no body where no file is -- and a CDP tab creation
    # from `resp-cdp-new`, so no usage test reaches a real endpoint or browser.
    # Every URL probed and every header line sent are appended to `asked-url`
    # and `asked-hdr`, under $HOME/fake beside the temp HOME.
    FAKE_CURL = """#!/bin/sh
dir="$HOME/fake"
printf '%s %s %s\\n' "${1:-}" "${2:-}" "${3:-}" >>"$dir/asked-curl-argv"
url=""; hf=""; prev=""
for a in "$@"; do
  case "$a" in
    *json/new*)
      printf 'PUT %s\\n' "$a" >>"$dir/asked-url"
      f="$dir/resp-cdp-new"; [ -f "$f" ] || exit 7; cat "$f"; exit 0 ;;
  esac
  if [ "$prev" = "-H" ]; then case "$a" in @*) hf=${a#@};; esac; fi
  case "$a" in https://*) url=$a; printf '%s\\n' "$a" >>"$dir/asked-url";; esac
  prev=$a
done
[ -n "$hf" ] && cat "$hf" >>"$dir/asked-hdr"
name=$(printf '%s' "$url" | sed 's|.*/api/v1/||; s|/|_|g')
resp="$dir/resp-$name"
[ -f "$resp" ] || { printf '\\n000\\n'; exit 0; }
# Stream the body unchanged. Shell variables discard NUL bytes.
sed -n '2,$p' "$resp"
sed -n '1p' "$resp"
"""

    # A fake bridge venv python beside the fake curl: it records its argv and
    # answers `eval` from the `bridge-eval` file -- but only once a tab is
    # selected, the way the real bridge refuses without one, and failing the
    # first `fail-evals` rounds outright, the way a navigating tab destroys its
    # round.
    FAKE_VENV = """#!/bin/sh
dir="$HOME/fake"
printf '%s\\n' "$*" >>"$dir/asked-bridge"
if [ -f "$dir/fail-evals" ]; then
  n=$(cat "$dir/fail-evals")
  if [ "$n" -gt 0 ] 2>/dev/null; then echo $((n - 1)) >"$dir/fail-evals"; exit 1; fi
fi
sel="$HOME/.local/share/browser-bridge/selections/agentkit-mimo-usage.json"
[ -f "$sel" ] || { echo "bridge: No selected tab" >&2; exit 1; }
cat "$dir/bridge-eval"
"""

    def fake_curl(self):
        fake = self.home / "fake"
        fake.mkdir(exist_ok=True)
        (self.bin / "curl").write_text(self.FAKE_CURL)
        (self.bin / "curl").chmod(0o755)

    def fake_bridge(self):
        """A bridge of scripts under the temp HOME: nothing real answers."""
        bridge = self.home / ".local/share/browser-bridge"
        (bridge / "venv/bin").mkdir(parents=True)
        (bridge / "bridge.py").write_text("# fake bridge for tests/test_opencode.py\n")
        venv = bridge / "venv/bin/python"
        venv.write_text(self.FAKE_VENV)
        venv.chmod(0o755)

    def answer(self, call, code, body=""):
        """What the console says to one call: the code, then the body."""
        (self.home / "fake" / f"resp-{call}").write_text(f"{code}\n{body}\n")

    def bridge_answer(self, payload):
        """What the remembered tab's fetch round says, as the bridge prints it."""
        payload = payload.copy()
        for field in ("usage", "detail"):
            if field in payload and not isinstance(payload[field], str):
                payload[field] = json.dumps({"code": 0, "data": payload[field]})
        (self.home / "fake" / "bridge-eval").write_text(json.dumps(json.dumps(payload)))

    def bridge_payload(self):
        """The logged-in tab's answer, built from the console fixtures."""
        usage = json.loads((FIXTURES / "mimo-tokenplan-usage.json").read_text())
        detail = json.loads((FIXTURES / "mimo-tokenplan-detail.json").read_text())
        return {"ok": True, "usage": usage["data"], "detail": detail["data"],
                "host": "platform.xiaomimimo.com"}

    def preselect_tab(self, target="fixture-remembered"):
        """A console tab the bridge already remembers, from an earlier probe."""
        selections = self.home / ".local/share/browser-bridge/selections"
        selections.mkdir(parents=True, exist_ok=True)
        (selections / "agentkit-mimo-usage.json").write_text(
            json.dumps({"target_id": target}))

    def asked_urls(self):
        """Every URL the console API was probed at, in order."""
        try:
            return (self.home / "fake" / "asked-url").read_text().splitlines()
        except OSError:
            return []

    def asked_bridge(self):
        """Every bridge invocation's argv, in order."""
        try:
            return (self.home / "fake" / "asked-bridge").read_text().splitlines()
        except OSError:
            return []

    def asked_headers(self):
        """Every header line the probes went out with, in order."""
        try:
            return (self.home / "fake" / "asked-hdr").read_text()
        except OSError:
            return ""

    def plan_meters(self):
        """The three meters the console fixtures read as: plan and compensation
        reset at the fixture period end, the month counter at month end."""
        reset = calendar.timegm((2026, 10, 22, 23, 59, 59))
        now = datetime.datetime.now(datetime.timezone.utc)
        start = calendar.timegm((now.year, now.month, 1, 0, 0, 0))
        if now.month == 12:
            mend = calendar.timegm((now.year + 1, 1, 1, 0, 0, 0))
        else:
            mend = calendar.timegm((now.year, now.month + 1, 1, 0, 0, 0))
        return [("plan", 6.0, reset, 2592000),
                ("compensation", 5.0, reset, 2592000),
                ("month", 34.8, mend, mend - start)]


class OpenCode(OpenCodeFixture):
    def pane(self, kind):
        return (FIXTURES / f"opencode-{kind}-pane.txt").read_text()

    def decide(self, kind, fact=None):
        return watch.classify("opencode", watch.pane_tail(self.pane(kind)), fact,
                              None, {}, time.time())

    # --- run ---------------------------------------------------------------
    def test_run_writes_final_session_tokens_and_usage(self):
        rundir = self.root / "runs" / "rid1"
        out = rundir / "round-1" / "executor"
        out.mkdir(parents=True)
        (rundir / "run.json").write_text("{}")
        prompt = self.root / "prompt.md"
        prompt.write_text("say hello\n")
        events = self.root / "events.jsonl"
        events.write_text(EVENTS_OK)
        export = self.root / "export.json"
        export.write_text(EXPORT_OK)
        proc = self.adapter("run", "mimo/mimo-v2.6-pro", "high", str(self.root),
                            str(prompt), str(out),
                            env={"STUB_EVENTS": str(events), "STUB_EXPORT": str(export),
                                 "STUB_ARGV_LOG": str(self.argv_log)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # the turn's last message alone, as every other harness hands back
        self.assertEqual((out / "final.md").read_text(), "world\n")
        self.assertEqual((out / "session_id").read_text(), "ses_last")
        argv = self.argv_log.read_text()
        self.assertIn("-m mimo/mimo-v2.6-pro#high", argv)
        self.assertIn("--title rid1/executor", argv)
        self.assertIn("--standalone", argv)
        self.assertIn("--auto", argv)
        lines = (out / "events.jsonl").read_text().splitlines()
        usage = json.loads(lines[-1])
        self.assertEqual(usage["type"], "result")
        # output_tokens folds reasoning in: OpenCode counts the two apart
        self.assertEqual(usage["usage"], {"input_tokens": 100, "output_tokens": 25,
                                         "cache_read_input_tokens": 50,
                                         "cache_creation_input_tokens": 0})

    def test_run_resume_passes_session_and_failure_mirrors_error(self):
        out = self.root / "out"
        out.mkdir()
        prompt = self.root / "prompt.md"
        prompt.write_text("hi\n")
        events = self.root / "events.jsonl"
        events.write_text(EVENTS_AUTH_ERROR)
        proc = self.adapter("run", "mimo/mimo-v2.6-pro", "high", str(self.root),
                            str(prompt), str(out), "ses_bad",
                            env={"STUB_EVENTS": str(events), "STUB_RC": "1",
                                 "STUB_ARGV_LOG": str(self.argv_log),
                                 "STUB_EXPORT": str(self.root / "missing.json")})
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--session ses_bad", self.argv_log.read_text())
        self.assertEqual((out / "final.md").read_text(), "")
        self.assertEqual((out / "session_id").read_text(), "ses_bad")
        # the failure is said in the event log, and mirrored to stderr where the auth
        # watch reads; with no export there is no usage line to count
        self.assertIn("Invalid API Key", (out / "stderr.log").read_text())
        logged = (out / "events.jsonl").read_text()
        self.assertIn('"type": "error"', logged)
        self.assertNotIn('"type": "result"', logged)
        self.assertIsNone(history.event_tokens(out / "events.jsonl"))

    def test_the_effort_is_a_variant_and_none_one_the_turn_defines(self):
        prompt = self.root / "prompt.md"
        prompt.write_text("hi\n")
        events = self.root / "events.jsonl"
        events.write_text(EVENTS_OK)
        # `none` is defined empty, which OpenCode merges into a model's own `none` by name and
        # which runs any other bare; MiMo's is thinking off (tests/test_effort_step.py)
        off = {"none": {"extraBody": {"thinking": {"type": "disabled"}}},
               "high": {"extraBody": {"thinking": {"type": "enabled"}}}}
        for name, effort, model, variants in (
                ("acme/big", "none", "acme/big#none", {"none": {}}),
                ("acme/big", "high", "acme/big#high", {"none": {}}),
                ("mimo/mimo-v2.6-pro", "none", "mimo/mimo-v2.6-pro#none", off)):
            defined = {"provider": {name.split("/")[0]: {"models": {
                name.split("/")[1]: {"variants": variants}}}}}
            self.argv_log.unlink(missing_ok=True)
            proc = self.adapter("run", name, effort, str(self.root),
                                str(prompt), str(self.root / f"out-{effort}"),
                                env={"STUB_EVENTS": str(events), "STUB_ARGV_LOG": str(self.argv_log),
                                     "STUB_EXPORT": str(self.root / "missing.json")})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            words = self.argv_log.read_text().splitlines()[0].split()
            self.assertEqual(words[words.index("-m") + 1], model)
            self.assertEqual(json.loads(Path(f"{self.argv_log}.content").read_text()), defined)
            # and the seat is pinned to the same model and variants
            proc = self.adapter("interactive", name, effort)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            content = json.loads(next(word for word in shlex.split(proc.stdout)
                                      if word.startswith("OPENCODE_CONFIG_CONTENT=")).split("=", 1)[1])
            self.assertEqual((content["model"], content["provider"]), (model, defined["provider"]))

    def test_variants_run_and_interactive_escape_special_provider_and_model_ids(self):
        prompt = self.root / "prompt.md"
        prompt.write_text("hi\n")
        events = self.root / "events.jsonl"
        events.write_text(EVENTS_OK)
        off = {"none": {"extraBody": {"thinking": {"type": "disabled"}}},
               "high": {"extraBody": {"thinking": {"type": "enabled"}}}}
        cases = (
            ('acme"dev', "flash", "", "high", {"none": {}}),
            ("acme", 'flash"preview', "", "none", {"none": {}}),
            ('acme "dev"', "flash", "", "low", {"none": {}}),
            ("acme", 'flash "preview"', "", "low", {"none": {}}),
            ('acme\\dev', 'flash\\"preview', "#low", "high", {"none": {}}),
            ('acme"\t\n\x01é', 'flash"\r\x1f\\é', "", "high", {"none": {}}),
            ("mimo", 'mimo-v2.6"pro', "", "none", off),
        )
        for idx, (provider, model, suffix, effort, variants) in enumerate(cases):
            spec = f"{provider}/{model}{suffix}"
            tagged = spec if suffix else f"{spec}#{effort}"
            defined = {"provider": {provider: {"models": {model: {"variants": variants}}}}}
            with self.subTest(spec=spec):
                for extra in ({}, {"BASH_COMPAT": "4.2"}):
                    var = subprocess.run(
                        ["/bin/bash", ADAPTER, "variants", spec], capture_output=True, text=True,
                        env={"HOME": "/dev/null", "PATH": "/nonexistent", "LC_ALL": "C",
                             "AGENTKIT_ACCOUNT": "", **extra},
                    )
                    self.assertEqual((var.returncode, var.stderr), (0, ""))
                    self.assertEqual(json.loads(var.stdout), defined)
                self.argv_log.unlink(missing_ok=True)
                run = self.adapter("run", spec, effort, str(self.root),
                                   str(prompt), str(self.root / f"out-special-{idx}"),
                                   env={"STUB_EVENTS": str(events), "STUB_ARGV_LOG": str(self.argv_log),
                                        "STUB_EXPORT": str(self.root / "missing.json")})
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(json.loads(Path(f"{self.argv_log}.content").read_text()), defined)
                seat = self.adapter("interactive", spec, effort)
                self.assertEqual(seat.returncode, 0, seat.stderr)
                self.assertTrue(seat.stdout.isascii(), seat.stdout)
                content = json.loads(next(word for word in shlex.split(seat.stdout)
                                          if word.startswith("OPENCODE_CONFIG_CONTENT=")).split("=", 1)[1])
                self.assertEqual((content["model"], content["provider"]), (tagged, defined["provider"]))

    # --- interactive ---------------------------------------------------------
    def test_interactive_rulebook_is_byte_identical_to_claude(self):
        proc = self.adapter("interactive", "mimo/mimo-v2.6-pro", "high")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        words = shlex.split(proc.stdout)
        # permissions bypassed, as every harness ak launches: one of OpenCode's own options,
        # after its executable and before any `--` of its own
        opencode = words[words.index(str(self.bin / "opencode")) + 1:]
        self.assertIn("--auto", opencode[:opencode.index("--")] if "--" in opencode else opencode)
        content = next(word for word in words
                       if word.startswith("OPENCODE_CONFIG_CONTENT=")).split("=", 1)[1]
        config_doc = json.loads(content)
        # the model with the effort as its variant, the seat plugin beside the rulebook
        self.assertEqual(config_doc["model"], "mimo/mimo-v2.6-pro#high")
        self.assertEqual(config_doc["plugins"], [str(REPO / "hooks/opencode-seat")])
        injected = config_doc["agents"]["build"]["system"].encode()
        claude = subprocess.run(
            [str(REPO / "adapters/claude.sh"), "interactive", "opus", "xhigh"],
            capture_output=True, text=True, env=self.env)
        self.assertEqual(claude.returncode, 0, claude.stderr)
        cwords = shlex.split(claude.stdout)
        rulebook = cwords[cwords.index("--append-system-prompt-file") + 1]
        self.assertEqual(injected, Path(rulebook).read_bytes())

    def test_interactive_resumes_and_refuses_a_launcher_id(self):
        proc = self.adapter("interactive", "mimo/mimo-v2.6-pro", "high", "ses_123")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--session ses_123", proc.stdout)
        proc = self.adapter("interactive", "mimo/mimo-v2.6-pro", "high", "launched-id", "new")
        self.assertEqual(proc.returncode, 3)

    # --- auth, usage, install, login, hooks ----------------------------------
    def test_logout_signs_out_the_named_provider_alone(self):
        for saved, signed_out in (("mimo", ["auth logout --standalone mimo cred_mimo"]),
                                  ("zai", [])):
            self.argv_log.unlink(missing_ok=True)
            proc = self.adapter("logout", env={"STUB_AUTH_LIST": listed(saved, "deepseek"),
                                               "STUB_ARGV_LOG": str(self.argv_log)})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual([line for line in self.argv_log.read_text().splitlines()
                              if line.startswith("auth logout")], signed_out)

    def test_auth_reports_key_presence_and_absence(self):
        self.write_config("tp-dummy")
        proc = self.adapter("auth")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        proc = self.adapter("auth", "seat")
        self.assertEqual(proc.returncode, 0)
        self.write_config("")
        proc = self.adapter("auth")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(len(proc.stderr.splitlines()), 1)
        # a key ahead of a part that is not JSON is no login either
        self.write_config("tp-dummy")
        with (self.cfgdir / "opencode.json").open("a") as f:
            f.write("\n{")
        proc = self.adapter("auth")
        self.assertEqual(proc.returncode, 1)
        # and the auth store beside the config answers when the config has no key
        proc = self.adapter("auth", env={"STUB_AUTH_LIST": '[{"id": "mimo"}]'})
        self.assertEqual(proc.returncode, 0)
        self.assertIn("auth store", proc.stdout)
        # missing jq cannot read the config, but a saved login is still a yes
        self.write_config("tp-dummy")
        # jq lives in /bin and /usr/bin. A bash on this PATH, and nothing else,
        # is what lets the adapter and the stub start without finding jq.
        (self.bin / "bash").symlink_to(shutil.which("bash"))
        bare = str(self.bin)
        proc = self.adapter("auth", env={"PATH": bare,
                                         "STUB_AUTH_LIST": '[{"id": "mimo"}]'})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("auth store", proc.stdout)
        proc = self.adapter("auth", env={"PATH": bare})
        self.assertEqual(proc.returncode, 2)

    def test_only_the_named_provider_s_login_counts(self):
        # `auth list` names every provider holding a saved login; only MiMo's serves a
        # `mimo/` turn, so a store holding another provider's alone is a no
        proc = self.adapter("auth", env={"STUB_AUTH_LIST": listed("anthropic")})
        self.assertEqual(proc.returncode, 1, proc.stdout)
        proc = self.adapter("login", env={"STUB_AUTH_LIST": listed("anthropic")},
                            stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("not logged in", proc.stderr)
        proc = self.adapter("auth", env={"STUB_AUTH_LIST": listed("anthropic", "mimo")})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("auth store", proc.stdout)
        # none named is any provider with a saved login
        proc = self.adapter("auth", env={"STUB_AUTH_LIST": listed(),
                                         "AGENTKIT_PROVIDER": ""})
        self.assertEqual(proc.returncode, 1, proc.stdout)
        proc = self.adapter("auth", env={"STUB_AUTH_LIST": listed("anthropic"),
                                         "AGENTKIT_PROVIDER": ""})
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_each_provider_named_needs_its_own_login(self):
        # a key in OpenCode's config is that provider's login and no other's, the auth store
        # answers for the rest, and several named each need their own
        self.write_config("tp-dummy")
        acme = {"STUB_AUTH_LIST": listed("acme")}
        for named, rc in (("mimo", 0), ("acme", 0), ("zeta", 1), ("mimo acme", 0), ("acme zeta", 1)):
            proc = self.adapter("auth", env={**acme, "AGENTKIT_PROVIDER": named})
            self.assertEqual(proc.returncode, rc, (named, proc.stdout, proc.stderr))
        self.assertEqual(proc.stderr.strip(),
                         "opencode: no login for zeta; run `opencode auth login zeta`")
        proc = self.adapter("login", env={**acme, "AGENTKIT_PROVIDER": "zeta"},
                            stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("`opencode auth login zeta`", proc.stderr)

    def test_a_provider_with_no_meter_is_none_once_logged_in(self):
        acme = {"STUB_AUTH_LIST": listed("acme")}
        out = json.loads(self.adapter("usage", env={**acme, "AGENTKIT_PROVIDER": "acme"}).stdout)
        self.assertEqual((out["provider"], out["meters"], out["error"]), ("acme", [], None))
        self.assertIn("no meter", out["none"])
        out = json.loads(self.adapter("usage", env={**acme, "AGENTKIT_PROVIDER": "zeta"}).stdout)
        self.assertEqual((out["provider"], out["meters"]), ("zeta", []))
        self.assertIn("no login for zeta", out["error"])
        self.assertNotIn("none", out)

    def test_usage_escapes_special_provider_names_in_json(self):
        providers = ('acme"dev', 'acme\\dev', 'acme\\"dev', 'acme"\b\f\t\n\r\x01\x1f\\é\n')
        for provider in providers:
            with self.subTest(provider=provider):
                # Refusal path must emit valid JSON with no PATH, including under BASH_COMPAT=4.2.
                for extra in ({}, {"BASH_COMPAT": "4.2"}):
                    proc = subprocess.run(
                        ["/bin/bash", ADAPTER, "usage"], capture_output=True, text=True,
                        env={"HOME": "/dev/null", "PATH": "/nonexistent", "LC_ALL": "C",
                             "AGENTKIT_ACCOUNT": "second", "AGENTKIT_PROVIDER": provider,
                             "XDG_DATA_HOME": "relative", **extra},
                    )
                    self.assertEqual((proc.returncode, proc.stderr), (0, ""))
                    refused = json.loads(proc.stdout)
                    self.assertEqual((refused["provider"], refused["meters"]), (provider, []))
                    self.assertIsInstance(refused["error"], str)
                    self.assertNotIn("none", refused)
                # Usual login: missing login error path.
                (self.cfgdir / "opencode.json").unlink(missing_ok=True)
                miss = self.adapter("usage", env={"AGENTKIT_PROVIDER": provider,
                                                  "STUB_AUTH_LIST": "[]"})
                self.assertEqual(miss.returncode, 0, miss.stderr)
                mdata = json.loads(miss.stdout)
                self.assertEqual((mdata["provider"], mdata["meters"]), (provider, []))
                self.assertIn(provider, mdata["error"])
                # Usual login: logged-in no-meter path via config key.
                self.cfgdir.mkdir(parents=True, exist_ok=True)
                (self.cfgdir / "opencode.json").write_text(json.dumps(
                    {"provider": {provider: {"options": {"apiKey": "acme-dummy"}}}}))
                hit = self.adapter("usage", env={"AGENTKIT_PROVIDER": provider})
                self.assertEqual(hit.returncode, 0, hit.stderr)
                hdata = json.loads(hit.stdout)
                self.assertEqual((hdata["provider"], hdata["meters"], hdata["error"]),
                                 (provider, [], None))
                self.assertIn(provider, hdata["none"])
                # Named account: both missing-login error and stored-credential none paths.
                exported = json.dumps([{"id": "cred_p", "integrationID": provider, "active": True,
                                        "value": {"type": "key", "key": "acme-dummy"}}])
                for auth_list, auth_export, logged in (("[]", "[]", False), (listed(provider), exported, True)):
                    acct = self.adapter("usage", env={"AGENTKIT_ACCOUNT": "second",
                                                      "AGENTKIT_PROVIDER": provider,
                                                      "STUB_AUTH_LIST": auth_list,
                                                      "STUB_AUTH_EXPORT": auth_export})
                    self.assertEqual(acct.returncode, 0, acct.stderr)
                    adata = json.loads(acct.stdout)
                    self.assertEqual((adata["provider"], adata["meters"]), (provider, []))
                    if logged:
                        self.assertIsNone(adata["error"])
                        self.assertIn(provider, adata["none"])
                    else:
                        self.assertIn(provider, adata["error"])
                        self.assertNotIn("none", adata)

    def test_provider_discovery_failure_is_unknown(self):
        for code in ("7", "124"):
            proc = self.adapter("auth", env={"AGENTKIT_PROVIDER": "opencode", "STUB_API_RC": code})
            self.assertEqual(proc.returncode, 2, (proc.stdout, proc.stderr))
            self.assertIn("unavailable", proc.stderr)
            self.assertNotIn("auth login", proc.stderr)

    def test_a_provider_opencode_runs_on_its_own_needs_no_login(self):
        # OpenCode enables its own free provider with no entry in any config document it merged
        # and no saved login; an entry alone enables one too, key or not, and is no login, in
        # whichever document it is; the first query here is a fresh service's
        own = {"STUB_PROVIDER_LIST": json.dumps({"data": [
            {"id": "opencode", "activation": "enabled"}, {"id": "nova", "activation": "enabled"},
            {"id": "zeta", "activation": "auto"}]}), "STUB_CONFIG_GET": json.dumps([
                {"type": "document", "path": "opencode.json", "info": {}},
                {"type": "document", "path": "opencode.jsonc",
                 "info": {"providers": {"nova": {"settings": {}}}}}])}
        for named, rc in (("opencode", 0), ("nova", 1), ("zeta", 1), ("opencode nova", 1)):
            proc = self.adapter("auth", env={**own, "AGENTKIT_PROVIDER": named})
            self.assertEqual(proc.returncode, rc, (named, proc.stdout, proc.stderr))
        # A service that did not answer cannot say whether a login is missing.
        proc = self.adapter("auth", env={**own, "STUB_CONFIG_GET": "",
                                         "AGENTKIT_PROVIDER": "opencode"})
        self.assertEqual(proc.returncode, 2, proc.stdout)
        # the service's documents are the ones it started with, a turn's this environment's
        proc = self.adapter("auth", env={**own, "AGENTKIT_PROVIDER": "opencode",
                                         "STUB_STANDALONE_CONFIG_GET": json.dumps([{
                                             "type": "document",
                                             "info": {"providers": {"opencode": {}}}}])})
        self.assertEqual(proc.returncode, 1, proc.stdout)
        # a saved login answers before the service is asked, which may not answer at all
        proc = self.adapter("auth", env={**own, "AGENTKIT_PROVIDER": "zeta",
                                         "STUB_AUTH_LIST": listed("zeta"),
                                         "STUB_ARGV_LOG": str(self.argv_log)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("provider.list", self.argv_log.read_text())
        proc = self.adapter("auth", env={**own, "AGENTKIT_PROVIDER": "opencode"})
        self.assertEqual(proc.stdout.strip(), "opencode: OpenCode runs opencode with no login")
        out = json.loads(self.adapter("usage", env={**own, "AGENTKIT_PROVIDER": "opencode"}).stdout)
        self.assertEqual((out["meters"], out["error"]), ([], None))
        proc = self.adapter("login", env={**own, "AGENTKIT_PROVIDER": "opencode"},
                            stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_providers_lists_the_logged_in_first_with_the_mode_their_prices_say(self):
        free, priced = {"input": 0, "output": 0}, {"input": 0.15, "output": 0.6}
        models = self.root / "model-list.json"
        models.write_text(json.dumps({"data": [
            {"providerID": "opencode", "id": "free-1", "cost": [free]},
            {"providerID": "acme", "id": "rocket-1", "cost": [free], "settings": {"apiKey": "x"}},
            {"providerID": "zeta", "id": "comet-1", "cost": [free]},
            {"providerID": "zeta", "id": "comet-2", "cost": [priced]},
            {"providerID": "vega", "id": "star-1", "cost": []}]}))
        # a key in the config is acme's login, a saved one zeta's and vega's; nova's entry
        # holds no key, which OpenCode enables all the same, and is no login
        self.cfgdir.mkdir(parents=True, exist_ok=True)
        (self.cfgdir / "opencode.json").write_text(json.dumps({"provider": {
            "acme": {"options": {"apiKey": "acme-dummy"}}, "nova": {"options": {}}}}))
        # and OpenCode runs its own free one, enabled with no entry in its config, with none;
        # nova takes an account's sign-in beside a key, and coda a key alone
        key, env_key = {"type": "key", "label": "API key"}, {"type": "env", "names": ["KEY"]}
        methods = {"nova": [key, {"id": "nova-account", "type": "oauth", "label": "Sign in"}],
                   "coda": [key, env_key]}
        env = {"STUB_AUTH_LIST": listed("zeta", "vega"), "STUB_MODEL_LIST": str(models),
               "STUB_INTEGRATION_LIST": json.dumps({"data": [
                   {"id": name, "name": name.title(), "methods": methods.get(name, [key])}
                   for name in ("vega", "nova", "zeta", "opencode", "acme", "coda")]}),
               "STUB_PROVIDER_LIST": json.dumps({"data": [
                   {"id": name, "activation": "enabled"} for name in ("acme", "nova", "opencode")]}),
               "STUB_CONFIG_GET": json.dumps([{"type": "document", "info": json.loads(
                   (self.cfgdir / "opencode.json").read_text())}])}
        proc = self.adapter("providers", env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # a plan prices every model at nothing behind a login, and OpenCode's own free provider
        # with none; one priced, or not priced at all (MiMo's), is pay as you go; the rest have
        # no login, so no mode, and each says what a login to it takes
        self.assertEqual([line.split("\t") for line in proc.stdout.splitlines()], [
            ["acme", "Acme", "subscription", ""], ["zeta", "Zeta", "payg", ""],
            ["vega", "Vega", "payg", ""], ["opencode", "Opencode", "free", ""],
            ["nova", "Nova", "", "sign-in"], ["coda", "Coda", "", "key"]])
        self.assertNotIn("dummy", proc.stdout + proc.stderr)
        proc = self.adapter("providers", env={**env, "STUB_INTEGRATION_LIST": ""})
        self.assertEqual((proc.returncode, proc.stdout), (1, ""))
        self.assertIn("did not list its providers", proc.stderr)

    def test_usage_reports_none_with_reason(self):
        # no key is a failed probe: an unauthenticated account must not rank neutral
        self.write_config("")
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual(usage["provider"], "mimo")
        self.assertEqual(usage["meters"], [])
        self.assertIn("is missing", usage["error"])
        self.assertNotIn("none", usage)
        # a configured key and no meter source is [usage] none, with the reason
        self.write_config("tp-dummy")
        self.fake_curl()
        self.fake_bridge()
        self.preselect_tab()
        self.bridge_answer({"ok": False, "stage": "usage", "http": 401,
                            "code": 401, "host": "platform.xiaomimimo.com"})
        self.answer("tokenPlan_usage", 401,
                    (FIXTURES / "mimo-401.json").read_text())
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual((usage["provider"], usage["meters"], usage["error"]),
                         ("mimo", [], None))
        self.assertIn("no meter", usage["none"])
        self.assertIn("platform.xiaomimimo.com/console/plan-manage", usage["none"])

    def test_usage_reads_plan_meters_from_the_browser_session(self):
        # The remembered console tab's fetch round: every item the plan has
        # becomes a meter, plan and compensation resetting at the fixture
        # period end, the month counter at month end.  The fixtures mirror the
        # console's real response shape -- envelope and field names read off
        # the live API's own answers and the bundle it serves, values invented
        # -- and the bridge is scripts: no live call, and nothing real leaves
        # the temp HOME.
        self.write_config("tp-dummy")
        self.fake_curl()
        self.fake_bridge()
        self.preselect_tab()
        self.bridge_answer(self.bridge_payload())
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual(usage["provider"], "mimo")
        self.assertIsNone(usage["error"])
        self.assertEqual([(m["name"], m["used"], m["resets_at"], m["window_secs"])
                          for m in usage["meters"]],
                         self.plan_meters())
        self.assertNotIn("none", usage)
        # one fetch round in the remembered tab, and curl never asked: the tab
        # already stood, so no tab was created and the key was never tried
        self.assertEqual(len(self.asked_bridge()), 1)
        self.assertIn("eval", self.asked_bridge()[0])
        self.assertEqual(self.asked_urls(), [])

    def test_usage_opens_a_console_tab_when_the_browser_has_none(self):
        # No remembered tab: the first fetch round fails, a console tab is
        # created over CDP and remembered the bridge's own way, and the second
        # round reads the meters off it.
        self.write_config("tp-dummy")
        self.fake_curl()
        self.fake_bridge()
        self.bridge_answer(self.bridge_payload())
        (self.home / "fake" / "resp-cdp-new").write_text(
            json.dumps({"id": "fixture-target"}))
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual([(m["name"], m["used"], m["resets_at"], m["window_secs"])
                          for m in usage["meters"]],
                         self.plan_meters())
        self.assertNotIn("none", usage)
        self.assertEqual(self.asked_urls(),
                         ["PUT http://127.0.0.1:9222/json/new?"
                          "https://platform.xiaomimimo.com/console/plan-manage"])
        remembered = json.loads(
            (self.home / ".local/share/browser-bridge/selections"
             / "agentkit-mimo-usage.json").read_text())
        self.assertEqual(remembered, {"target_id": "fixture-target"})
        self.assertEqual(len(self.asked_bridge()), 2)   # eval, eval

    def test_usage_replaces_a_remembered_tab_that_is_gone(self):
        # The remembered tab was reaped: the first round fails, the stale
        # selection is dropped for a console tab created over CDP, and the
        # second round reads the meters off it.
        self.write_config("tp-dummy")
        self.fake_curl()
        self.fake_bridge()
        self.preselect_tab(target="fixture-reaped")
        self.bridge_answer(self.bridge_payload())
        (self.home / "fake" / "fail-evals").write_text("1\n")
        (self.home / "fake" / "resp-cdp-new").write_text(
            json.dumps({"id": "fixture-target"}))
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual([(m["name"], m["used"], m["resets_at"], m["window_secs"])
                          for m in usage["meters"]],
                         self.plan_meters())
        self.assertNotIn("none", usage)
        self.assertEqual(len(self.asked_urls()), 1)
        self.assertIn("json/new?", self.asked_urls()[0])
        remembered = json.loads(
            (self.home / ".local/share/browser-bridge/selections"
             / "agentkit-mimo-usage.json").read_text())
        self.assertEqual(remembered, {"target_id": "fixture-target"})
        self.assertEqual(len(self.asked_bridge()), 2)   # eval, eval

    def test_usage_fetches_again_when_navigation_destroys_the_round(self):
        # A fresh tab still navigating destroys the round that lands in it:
        # the probe fetches once more instead of reporting the bridge down.
        self.write_config("tp-dummy")
        self.fake_curl()
        self.fake_bridge()
        self.bridge_answer(self.bridge_payload())
        (self.home / "fake" / "fail-evals").write_text("2\n")
        (self.home / "fake" / "resp-cdp-new").write_text(
            json.dumps({"id": "fixture-target"}))
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual(len(usage["meters"]), 3)
        self.assertNotIn("none", usage)
        self.assertEqual(len(self.asked_bridge()), 3)   # eval, eval, eval

    def test_usage_reads_plan_meters_from_the_provider_key(self):
        # No bridge at all: the provider key is tried against the same two
        # console calls, and code-0 answers are meters the same way.  (The
        # live API refuses the key with 401 today; this is the shape an
        # accepted key would take.)  Another provider's key ahead of MiMo's
        # is never the one sent.
        self.cfgdir.mkdir(parents=True, exist_ok=True)
        (self.cfgdir / "opencode.json").write_text(json.dumps(
            {"provider": {"acme": {"options": {"apiKey": "acme-dummy"}},
                          "mimo": {"options": {"apiKey": "tp-dummy"}}}}))
        self.fake_curl()
        self.answer("tokenPlan_usage", 200,
                    (FIXTURES / "mimo-tokenplan-usage.json").read_text())
        self.answer("tokenPlan_detail", 200,
                    (FIXTURES / "mimo-tokenplan-detail.json").read_text())
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual([(m["name"], m["used"], m["resets_at"], m["window_secs"])
                          for m in usage["meters"]],
                         self.plan_meters())
        self.assertNotIn("none", usage)
        self.assertEqual(self.asked_urls(),
                         ["https://platform.xiaomimimo.com/api/v1/tokenPlan/usage",
                          "https://platform.xiaomimimo.com/api/v1/tokenPlan/detail"])
        self.assertIn("Authorization: Bearer tp-dummy", self.asked_headers())
        self.assertEqual((self.home / "fake" / "asked-curl-argv").read_text().splitlines(),
                         ["--no-verbose --libcurl /dev/null"] * 2)

    def test_usage_usual_login_keeps_curlrc_proxy_without_writing_diagnostics(self):
        # The usual login keeps legitimate .curlrc settings such as a proxy,
        # while suppressing curl diagnostics that could persist the MiMo key.
        self.assertIsNotNone(shutil.which("curl"), "curl is required")
        self.write_config("tp-dummy-usual")
        seen = []
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        port = listener.getsockname()[1]

        def serve():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                with conn:
                    conn.settimeout(2)
                    try:
                        seen.append(conn.recv(1024).decode("latin-1", "replace").splitlines()[0])
                    except (OSError, IndexError):
                        pass
                    try:
                        conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                    except OSError:
                        pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(listener.close)
        for name, line, must_not_exist in (
            ("libcurl", 'libcurl = "{out}"\n', True),
            ("trace", 'trace = "{out}"\n', True),
            ("trace-ascii", 'trace-ascii = "{out}"\n', True),
            ("verbose-stderr", 'verbose\nstderr = "{out}"\n', False),
        ):
            with self.subTest(diagnostic=name):
                seen.clear()
                out = self.home / f"diag-{name}.out"
                out.unlink(missing_ok=True)
                (self.home / ".curlrc").write_text(
                    f'proxy = "http://127.0.0.1:{port}"\n' + line.format(out=out))
                proc = self.adapter("usage", stdin=subprocess.DEVNULL)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                usage = json.loads(proc.stdout)
                self.assertEqual((usage["provider"], usage["meters"], usage["error"]),
                                 ("mimo", [], None))
                self.assertIn("unreachable", usage["none"])
                self.assertTrue(any(req.startswith("CONNECT platform.xiaomimimo.com:443 ")
                                    for req in seen), seen)
                if must_not_exist:
                    self.assertFalse(out.exists(), f"{name} created {out}")
                elif out.exists():
                    self.assertNotIn("tp-dummy-usual", out.read_text(errors="replace"))

    def test_usage_usual_login_falls_back_when_curl_lacks_libcurl_option(self):
        # Curl built with --disable-libcurl-option exits 2 before connecting when
        # passed --libcurl (printing to stdout too when .curlrc sets stderr = "-");
        # the usual probe drops --libcurl while keeping --no-verbose.
        self.write_config("tp-dummy")
        self.fake_curl()
        no_libcurl = self.FAKE_CURL.replace(
            'dir="$HOME/fake"\n',
            'dir="$HOME/fake"\nfor a in "$@"; do case "$a" in --libcurl|--libcurl=*) '
            'printf "curl: option --libcurl: is unknown\\n"; exit 2 ;; esac; done\n',
            1,
        )
        (self.bin / "curl").write_text(no_libcurl)
        (self.bin / "curl").chmod(0o755)
        self.answer("tokenPlan_usage", 200,
                    (FIXTURES / "mimo-tokenplan-usage.json").read_text())
        self.answer("tokenPlan_detail", 200,
                    (FIXTURES / "mimo-tokenplan-detail.json").read_text())
        proc = self.adapter("usage", stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual([(m["name"], m["used"], m["resets_at"], m["window_secs"])
                          for m in usage["meters"]],
                         self.plan_meters())
        self.assertNotIn("none", usage)
        self.assertEqual(self.asked_urls(),
                         ["https://platform.xiaomimimo.com/api/v1/tokenPlan/usage",
                          "https://platform.xiaomimimo.com/api/v1/tokenPlan/detail"])
        self.assertEqual((self.home / "fake" / "asked-curl-argv").read_text().splitlines(),
                         ["--no-verbose -s -m"] * 2)

    def test_usage_prefers_the_browser_session_over_the_key(self):
        # Both sources would answer: the browser session wins and the key is
        # never tried -- curl is never asked at all.
        self.write_config("tp-dummy")
        self.fake_curl()
        self.fake_bridge()
        self.preselect_tab()
        self.bridge_answer(self.bridge_payload())
        self.answer("tokenPlan_usage", 200,
                    (FIXTURES / "mimo-tokenplan-usage.json").read_text())
        self.answer("tokenPlan_detail", 200,
                    (FIXTURES / "mimo-tokenplan-detail.json").read_text())
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual(len(usage["meters"]), 3)
        self.assertEqual(self.asked_urls(), [])
        self.assertEqual(self.asked_headers(), "")

    def test_usage_reports_none_naming_every_source_tried(self):
        # Every source tried and none a meter: the remembered tab's session is
        # refused (401), no mimo CLI answers, and the key is refused (401).
        # The reason names each source and says exactly where to log in.
        self.write_config("tp-dummy")
        self.fake_curl()
        self.fake_bridge()
        self.preselect_tab()
        self.bridge_answer({"ok": False, "stage": "usage", "http": 401,
                            "code": 401, "host": "platform.xiaomimimo.com"})
        refused = (FIXTURES / "mimo-401.json").read_text()
        self.answer("tokenPlan_usage", 401, refused)
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual((usage["provider"], usage["meters"], usage["error"]),
                         ("mimo", [], None))
        for word in ("no meter", "browser", "mimo", "401",
                     "platform.xiaomimimo.com/console/plan-manage",
                     "ak browser login"):
            self.assertIn(word, usage["none"])
        # the refused tab is sent to the console once and refused again, which
        # answers for the browser, so curl goes out once, for the key; a
        # refused usage call is never followed by a detail call
        self.assertEqual(len([a for a in self.asked_bridge() if "tokenPlan" in a]), 2)
        self.assertIn("location.href", self.asked_bridge()[1])
        self.assertEqual(self.asked_urls(),
                         ["https://platform.xiaomimimo.com/api/v1/tokenPlan/usage"])
        # and a tab a login elsewhere left behind is moved to the console in
        # place, while this round still says the login itself is missing
        self.bridge_answer({"ok": False, "stage": "usage", "http": 404,
                            "host": "account.xiaomi.com"})
        (self.home / "fake" / "asked-bridge").unlink()
        (self.home / "fake" / "asked-url").unlink()
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual((usage["meters"], usage["error"]), ([], None))
        self.assertIn("no Xiaomi login", usage["none"])
        self.assertIn("platform.xiaomimimo.com/console/plan-manage", usage["none"])
        self.assertIn("location.href", self.asked_bridge()[-1])
        self.assertEqual(self.asked_urls(),
                         ["https://platform.xiaomimimo.com/api/v1/tokenPlan/usage"])

    def test_usage_ignores_a_meterless_mimo_cli(self):
        # A mimo CLI that answers no meter-shaped JSON is tried and passed
        # over, never trusted as the plan: the key attempt behind it decides.
        self.write_config("tp-dummy")
        (self.bin / "mimo").write_text("#!/bin/sh\necho 'mimo: no such command'\n")
        (self.bin / "mimo").chmod(0o755)
        self.fake_curl()
        self.answer("tokenPlan_usage", 401,
                    (FIXTURES / "mimo-401.json").read_text())
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual((usage["meters"], usage["error"]), ([], None))
        self.assertIn("mimo", usage["none"])
        self.assertEqual(self.asked_urls(),
                         ["https://platform.xiaomimimo.com/api/v1/tokenPlan/usage"])
        # one answering the adapter's own meter shape is meters, and the
        # console is never asked: the CLI stands ahead of the key
        (self.bin / "mimo").write_text("#!/bin/sh\n"
            "printf '%s' '{\"meters\":[{\"name\":\"plan\",\"used\":12,"
            "\"resets_at\":1999999999,\"window_secs\":2592000}]}'\n")
        (self.home / "fake" / "asked-url").unlink()
        proc = self.adapter("usage")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        usage = json.loads(proc.stdout)
        self.assertEqual(usage["meters"],
                         [{"name": "plan", "used": 12,
                           "resets_at": 1999999999, "window_secs": 2592000}])
        self.assertNotIn("none", usage)
        self.assertEqual(self.asked_urls(), [])

    def test_install_login_hooks_verbs(self):
        proc = self.adapter("install")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("already installed", proc.stdout)
        self.write_config("tp-dummy")
        proc = self.adapter("login", stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("already logged in", proc.stdout)
        proc = self.adapter("login", "again", stdin=subprocess.DEVNULL)   # afresh, over it
        self.assertEqual(proc.returncode, 1)
        self.assertIn("opencode auth login", proc.stderr)
        self.write_config("")
        proc = self.adapter("login", stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("opencode auth login", proc.stderr)
        proc = self.adapter("hooks")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("nothing to write", proc.stdout)

    def test_login_starts_the_sign_in_its_provider_offers_and_none_unlisted(self):
        # MiMo, as setUp names it, taking a key or an account's sign-in; a terminal on stdin
        env = {"STUB_ARGV_LOG": str(self.argv_log), "STUB_INTEGRATION_LIST": json.dumps(
            {"data": [{"id": "mimo", "name": "MiMo", "methods": [
                {"type": "key"}, {"id": "mimo-account", "type": "oauth", "label": "Sign in"}]}]})}

        def login(**more):
            self.argv_log.unlink(missing_ok=True)
            typist, terminal = os.openpty()
            try:
                proc = self.adapter("login", stdin=terminal, env={**env, **more})
            finally:
                os.close(typist)
                os.close(terminal)
            return proc, [line.split() for line in self.argv_log.read_text().splitlines()
                          if line.startswith("auth login")]

        proc, logins = login()
        self.assertEqual((proc.returncode, logins),
                         (0, [["auth", "login", "--method", "mimo-account", "mimo"]]), proc.stderr)
        # a list that does not answer starts no login, never the key prompt in its place
        proc, logins = login(STUB_API_RC="7")
        self.assertEqual((proc.returncode, logins), (1, []))
        self.assertIn("did not list how mimo signs in", proc.stderr)

    # --- accounts ------------------------------------------------------------
    def test_a_named_account_is_refused_by_every_other_verb(self):
        # Only login, logout, auth, forget, usage, models, run and interactive act in an
        # account's database; every other verb for `second` refuses it in one line without calling
        # opencode.
        self.write_config("tp-dummy")
        named = {"AGENTKIT_ACCOUNT": "second", "STUB_ARGV_LOG": str(self.argv_log)}
        for args in (("variants", "mimo/mimo-v2.6-pro"),
                     ("install",), ("lend", str(self.root / "lent")),
                     ("hooks",), ("providers",)):
            with self.subTest(args=args):
                proc = self.adapter(*args, env=named, stdin=subprocess.DEVNULL)
                said = (proc.stdout + proc.stderr).splitlines()
                self.assertEqual((proc.returncode, len(said)), (1, 1), said)
                self.assertIn("account second refused", said[0])
        self.assertFalse(self.argv_log.exists())
        self.assertEqual([p.relative_to(self.home) for p in self.home.rglob("*") if p.is_file()],
                         [Path(".config/opencode/opencode.json")])
        # with no provider named, `usage` still answers in its own shape
        unnamed = {k: v for k, v in {**self.env, **named}.items() if k != "AGENTKIT_PROVIDER"}
        proc = subprocess.run([ADAPTER, "usage"], capture_output=True, text=True, env=unnamed)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("no provider named", json.loads(proc.stdout)["error"])
        # `default` is the empty name, and the usual login is today's
        proc = self.adapter("auth", env={"AGENTKIT_ACCOUNT": ""})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(str(self.cfgdir / "opencode.json"), proc.stdout)

    # --- screen --------------------------------------------------------------
    def test_screen_rules_read_the_captures(self):
        self.assertEqual(self.decide("prompt")["state"], "at_prompt")
        self.assertEqual(self.decide("prompt")["authority"], "screen")
        self.assertEqual(self.decide("working")["state"], "working")
        self.assertEqual(self.decide("dialog")["state"], "asking")
        # a failed turn is still a prompt: `Error: ` is a stall word, not a state
        self.assertEqual(self.decide("auth")["state"], "at_prompt")

    def test_a_draft_beside_the_sidebar_card_reads_as_with_the_sidebar_hidden(self):
        # one draft as 2.0.32 draws it beside its `Getting started` card, then with its sidebar
        # hidden (ctrl+x b): wide characters and emoji level with the card's words
        typed = "日本語のテキストを書きます" * 9 + "❤️" * 40 + "andaddthesepoststoo" * 9 + "end"
        self.assertEqual([watch.composer_draft("opencode", self.pane(kind))
                          for kind in ("draft-beside-card", "draft-sidebar-hidden")], [typed] * 2)

    def test_a_draft_s_blank_rows_are_part_of_it(self):
        # a newline the owner typed draws a row of bare frame inside the box, as its padding is
        prompt = self.pane("prompt")
        placeholder = 'Ask anything… "What is the tech stack of this project?"'
        for typed in ("Keep my draft\n", "Keep\n\nmy draft"):
            with self.subTest(typed=typed):
                pane = prompt.replace(placeholder, typed.replace("\n", "\n             ┃  "))
                self.assertEqual(watch.composer_draft("opencode", pane), "Keepmydraft")

    def test_stall_and_auth_panes_answer_in_opencode_s_own_words(self):
        stall = self.pane("stall")
        mark = watch.stalled_on("opencode", watch.pane_tail(stall), "opencode",
                                lambda _: None)
        self.assertIn(mark, watch.quotas("opencode"))   # the quota policy runs first
        auth = self.pane("auth")
        self.assertIsNotNone(watch.auth_expired_on("opencode", watch.pane_tail(auth)))

    def test_the_status_line_under_an_error_hides_neither_signature(self):
        # as captured, and as 2.0.14 draws a turn that never completed: with no duration
        for status in ("Build · mimo-v2.6-pro · 166ms", "Build · mimo-v2.6-pro"):
            with self.subTest(status=status):
                auth = self.pane("auth").replace("Build · mimo-v2.6-pro · 166ms", status)
                self.assertIn(status, auth)
                self.assertEqual(watch.auth_expired_on("opencode", auth), "Invalid API Key")
                stall = self.pane("stall").replace("Build · mimo-v2.6-pro · 166ms", status)
                self.assertEqual(watch.stalled_on("opencode", stall, "opencode", self.fail),
                                 "429")

    def test_hook_facts_decide_and_yield_to_the_dialog(self):
        now = time.time()
        stop = {"session": "seat", "event": "Stop", "kind": "", "text": "", "at": now}
        found = self.decide("prompt", stop)
        self.assertEqual((found["state"], found["authority"]), ("at_prompt", "hook"))
        begun = {"session": "seat", "event": "UserPromptSubmit", "kind": "",
                 "text": "do it", "at": now}
        # no rule on a bare transcript tail, so the hook decides the turn is running; the
        # finished-turn footer stays out of it, since it reads as a prompt rule of its own now
        transcript = "     ok\n\n     still streaming"
        found = watch.classify("opencode", transcript, begun, None, {}, now)
        self.assertEqual((found["state"], found["authority"]), ("working", "hook"))
        # but a rule that positively names another state overrides a stale hook fact
        found = self.decide("prompt", begun)
        self.assertEqual((found["state"], found["authority"]), ("at_prompt", "screen"))
        self.assertEqual(found["hooked"], "working")
        found = self.decide("dialog", stop)
        self.assertEqual((found["state"], found["authority"]), ("asking", "screen"))
        self.assertEqual(found["hooked"], "at_prompt")

    # --- history ---------------------------------------------------------------
    def test_history_counts_opencode_tokens(self):
        out = self.root / "executor"
        out.mkdir()
        (out / "events.jsonl").write_text(
            EVENTS_OK
            + json.dumps({"type": "result", "sessionID": "ses_last",
                          "usage": {"input_tokens": 100, "output_tokens": 25,
                                    "cache_read_input_tokens": 50,
                                    "cache_creation_input_tokens": 0}}) + "\n")
        retry = self.root / "executor-retry1"
        retry.mkdir()
        (retry / "events.jsonl").write_text(
            json.dumps({"type": "result",
                        "usage": {"input_tokens": 10, "output_tokens": 5}}) + "\n")
        self.assertEqual(history.event_tokens(out / "events.jsonl"), 175)
        with patch.object(config, "HOME", self.home):
            history.start_run("r1")
            transitions.history_role_tokens("r1", "executor", out)
            row = history.get("r1")
            # the next round resumes the session, whose total holds the first turn again
            resumed = self.root / "round-2-executor"
            resumed.mkdir()
            (resumed / "events.jsonl").write_text(json.dumps({
                "type": "result", "sessionID": "ses_last", "usage": {
                    "input_tokens": 130, "output_tokens": 35, "cache_read_input_tokens": 60}}) + "\n")
            for began, turn in enumerate((out, resumed)):
                (turn / "harness").write_text("opencode")
                os.utime(turn / "harness", (began, began))
            both = []
            for run_id, turns in (("r2", (out, resumed)), ("r3", (resumed, out))):   # counted in either order
                history.start_run(run_id)
                for turn in turns:
                    history.add_turn_tokens(run_id, "executor", [turn], harness="opencode")
                both.append(history.get(run_id)["executor_tokens"])
        self.assertEqual((row["executor_tokens"], *both), (190, 225, 225))

    def test_step_tokens_alone_report_nothing(self):
        # OpenCode streams per-step tokens on tool turns and none at all on trivial ones;
        # neither is counted.  The adapter appends the session's own totals as the `result`
        # record, and that line alone is what history reads, so a turn is never half
        # counted from its steps and never counted twice.
        out = self.root / "executor"
        out.mkdir()
        (out / "events.jsonl").write_text(EVENTS_OK)
        self.assertIsNone(history.event_tokens(out / "events.jsonl"))

    def test_plugin_translates_lifecycle_events(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required to load the OpenCode plugin")
        # ESM pinned, not auto-detected: without it an older Node fails the plugin.
        pkg = json.loads((REPO / "hooks/opencode-seat/package.json").read_text())
        self.assertEqual(pkg.get("type"), "module")
        events = [
            {"type": "session.idle", "data": {}},
            {"type": "session.inbox.enqueued", "data": {
                "item": {"type": "user", "payload": {"text": "do the thing"}}}},
            {"type": "session.execution.succeeded", "data": {"sessionID": "ses_plug"}},
            {"type": "session.execution.failed", "data": {"sessionID": "ses_plug"}},
            {"type": "session.execution.interrupted", "data": {"sessionID": "ses_plug"}},
            {"type": "permission.asked", "data": {
                "action": "bash", "resources": ["ls", 7]}},
        ]
        driver = r"""
import { pathToFileURL } from "node:url";
const { seatFact } = await import(pathToFileURL(process.argv[1]).href);
const events = JSON.parse(process.argv[2]);
const facts = [];
for (const event of events) {
  const fact = seatFact(event);
  if (fact) facts.push(fact);
}
console.log(JSON.stringify(facts));
"""
        plugin = str(REPO / "hooks/opencode-seat/index.js")
        proc = subprocess.run(
            [node, "--input-type=module", "-e", driver, plugin, json.dumps(events)],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        facts = json.loads(proc.stdout)
        self.assertEqual(facts, [
            {"hook_event_name": "UserPromptSubmit", "message": "do the thing"},
            {"hook_event_name": "Stop", "session_id": "ses_plug"},
            {"hook_event_name": "StopFailure", "session_id": "ses_plug"},
            {"hook_event_name": "Interrupt", "session_id": "ses_plug"},
            {"hook_event_name": "PermissionRequest", "tool_name": "bash", "message": "bash ls"},
        ])

    def test_plugin_stop_carries_the_turns_last_text_alone(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required to load the OpenCode plugin")
        # tool turn (two blocks, another session interleaved), blank text, pre-start text, and
        # failed/interrupted turns (both drop remembered text and keep their keys unchanged).
        ev = lambda kind, sid="ses_1", **more: {"type": f"session.{kind}", "data": {"sessionID": sid, **more}}
        events = [
            ev("execution.started"), ev("text.ended", text="checking"),
            ev("text.ended", "ses_2", text="other"), ev("text.ended", text="done"),
            ev("execution.succeeded"), ev("execution.succeeded"),
            ev("execution.started"), ev("text.ended", text="  \n\t \u0085\u001c"), ev("execution.succeeded"),
            ev("execution.started"), ev("text.ended", text="ready\ud800"), ev("execution.succeeded"),
            ev("text.ended", text="stale"), ev("execution.started"), ev("execution.succeeded"),
            ev("execution.started"), ev("text.ended", text="partial"), ev("execution.failed"),
            ev("execution.succeeded"),
            ev("execution.started"), ev("text.ended", text="cut"), ev("execution.interrupted"),
            ev("execution.succeeded"),
        ]
        driver = ('import { pathToFileURL } from "node:url";'
                  'const { seatFact } = await import(pathToFileURL(process.argv[1]).href);'
                  'const said = new Map();'
                  'console.log(JSON.stringify(JSON.parse(process.argv[2])'
                  '.map((e) => seatFact(e, said)).filter(Boolean)));')
        proc = subprocess.run([node, "--input-type=module", "-e", driver,
                               str(REPO / "hooks/opencode-seat/index.js"), json.dumps(events)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        stop = {"hook_event_name": "Stop", "session_id": "ses_1"}
        self.assertEqual(json.loads(proc.stdout), [
            {**stop, "last_assistant_message": "done"}, stop, stop,
            {**stop, "last_assistant_message": "ready\ufffd"}, stop,
            {"hook_event_name": "StopFailure", "session_id": "ses_1"}, stop,
            {"hook_event_name": "Interrupt", "session_id": "ses_1"}, stop,
        ])

    def test_plugin_refuses_a_finished_seat_s_question_before_its_dialog(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required to load the OpenCode plugin")
        # the tool hook OpenCode 2.1.1 hands a plugin, and the two calls it then makes of it
        driver = r"""
import { pathToFileURL } from "node:url";
const plugin = (await import(pathToFileURL(process.argv[1]).href)).default;
let before;
const ctx = { session: { get: async () => ({}) }, event: { subscribe: async function* () {} },
  tool: { hook: async (name, fn) => { if (name === "execute.before") before = fn; return {}; } } };
const stop = await plugin.setup(ctx);
await new Promise((resolve) => setTimeout(resolve, 0));
const refused = [];
for (const tool of ["question", "bash"]) {
  try { await before({ tool, sessionID: "ses_seat", input: {} }); refused.push(null); }
  catch (error) { refused.push(error.message); }
}
stop();
console.log(JSON.stringify(refused));
"""
        state = self.home / ".agentkit/state"
        token, sid = "a" * 32, "ses_0fa1c2d3e4ffAcmeFixture01"
        (state / f"opencode-launch-{token}").mkdir(parents=True)
        (state / f"opencode-launch-{token}/session").write_text(sid)
        (state / "session-fakesession.json").write_text(json.dumps(
            {"orchestrator": "mimo", "cwd": str(self.home), "opencode_launch": token}))
        db = self.home / ".local/share/opencode/opencode.db"
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript((FIXTURES / "said-opencode.sql").read_text())
        plan = state / "plan-fakesession.md"
        # its done check passed: without that receipt a finished plan owes the check first
        (state / "checked-fakesession.txt").write_text(done_check.fingerprint([
            (0.001, "Rename the acme report to fix-api."),
            (0.007, "Thanks, that is all.")], ["- [x] the parser parses"]) + "\n")
        # the third: the owner wrote in the seat's session after its plan was done
        for lines, wrote, refused in (("- [x] the parser parses\n", False, [stop.DONE_ASKING, None]),
                                      ("- [ ] the parser parses\n", False, [None, None]),
                                      ("- [x] the parser parses\n", True, [None, None])):
            with self.subTest(plan=lines, wrote=wrote):
                plan.write_text(lines)
                os.utime(plan, (100, 100))
                if wrote:
                    with closing(sqlite3.connect(db)) as conn, conn:
                        conn.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", (
                            "msg_10", sid, "user", 10, 200000, 200000,
                            json.dumps({"text": "Please add CSV export."})))
                proc = subprocess.run(
                    [node, "--input-type=module", "-e", driver,
                     str(REPO / "hooks/opencode-seat/index.js")],
                    capture_output=True, text=True, env=self.env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout.splitlines()[-1]), refused)

    # --- the session a seat comes back to ----------------------------------------
    def test_a_dead_seat_comes_back_on_its_own_session(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {
            **self.env, "AGENTKIT_TMUX_SOCKET": "agentkit-test",
            "TMUX_TMPDIR": str(self.root / "sockets"), "AGENTKIT_DISCORD_WEBHOOK": "off"}))
        os.environ.pop(config.ADAPTER_DIR_ENV, None)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, key, self.home / ".agentkit" / key.lower()))
        config.ensure_dirs()
        launched = []
        # tmux has lost every seat -- a reboot -- and nothing here starts one for real
        stack.enter_context(patch.object(orch, "sessions", return_value=[]))
        stack.enter_context(patch.object(orch, "start", side_effect=lambda name, cwd, cmd, *_a:
                                         launched.append((name, cmd))))
        cfg = config.load()
        cwd = self.root / "one directory"
        cwd.mkdir()
        # two seats in one directory, each opened with no id, and beta's session the latest
        for name, sid in (("alpha", "ses_alpha"), ("beta", "ses_beta")):
            config.save_session(cfg, name, "mimo", ["mimo"], {"cwd": str(cwd)})
            orch.launch(name, "mimo", cwd, ["opencode"], None)
            cmd = launched[-1][1]
            self.assertEqual(cmd[0], "env")
            receipt = Path(cmd[1].split("=", 1)[1])
            self.assertTrue(cmd[1].startswith("AGENTKIT_OPENCODE_RECEIPT="))
            self.assertEqual(json.loads((receipt / "title-request.json").read_text())["title"], name)
            (receipt / "session").write_text(sid)        # as ak follows its first prompt
        for name, sid, other in (("alpha", "ses_alpha", "ses_beta"),
                                 ("beta", "ses_beta", "ses_alpha")):
            with self.subTest(seat=name):
                self.assertTrue(orch.resumable(orch.records()[name]))
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(orch.resume(cfg, name, log=lambda _: None,
                                                 dry_run=True), 0)
                words = shlex.split(out.getvalue())
                self.assertEqual(words[words.index("--session") + 1], sid)
                self.assertNotIn(other, words)
                # reopened for real, the new launch's receipt holds the session from the start,
                # so a seat that dies again before its next turn still comes back to it
                before = orch.records()[name]["opencode_launch"]
                self.assertEqual(orch.resume(cfg, name, log=lambda _: None, hand_over=False),
                                 "resumed")
                record = orch.records()[name]
                self.assertNotEqual(record["opencode_launch"], before)
                self.assertFalse((config.STATE / f"opencode-launch-{before}").exists())
                words = launched[-1][1]
                self.assertEqual(words[words.index("--session") + 1], sid)
                self.assertEqual(orch.seat_conversation(record), sid)
        # each seat's current receipt, and nothing of the launches before
        self.assertEqual({path.name for path in config.STATE.glob("opencode-launch-*")},
                         {f"opencode-launch-{orch.records()[name]['opencode_launch']}"
                          for name in ("alpha", "beta")})

    # --- models ------------------------------------------------------------------
    def models(self, **env):
        proc = self.adapter("models", env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [line.split("\t") for line in proc.stdout.splitlines()]

    def test_a_live_listing_gives_mimo_its_thinking_and_any_other_model_its_variants(self):
        listing = str(FIXTURES / "opencode-model-list.json")
        rows = self.models(STUB_MODEL_LIST=listing)
        self.assertEqual(rows[-3:], [
            ["opencode/big-pickle", "Big Pickle", "none"],
            ["mimo/mimo-v2.6-pro", "MiMo V2.6 Pro", "none high"],
            ["mimo/mimo-v2.6-flash", "MiMo V2.6 Flash", "none high"],
        ])
        self.assertIn(["opencode/nemotron-3.5-super-vl-free", "Nemotron 3.5 Super VL Free",
                       "none minimal low medium high xhigh"], rows)
        # a list OpenCode printed and then failed is no list, and neither is none
        for env in ({"STUB_MODEL_LIST": listing, "STUB_LIST_RC": "1"}, {}):
            proc = self.adapter("models", env=env)
            self.assertEqual((proc.returncode, proc.stdout), (1, ""), env)

    def test_a_model_s_own_variants_outrank_the_table(self):
        listing = json.loads((FIXTURES / "opencode-model-list.json").read_text())
        for model in listing["data"]:
            if model["id"] == "deepseek-v4.1-flash-free":
                model["variants"] = [{"id": "low"}, {"id": "high"}]
        (self.root / "models.json").write_text(json.dumps(listing))
        self.assertIn(["opencode/deepseek-v4.1-flash-free", "DeepSeek V4.1 Flash Free",
                       "low high"], self.models(STUB_MODEL_LIST=str(self.root / "models.json")))

    def test_a_failed_listing_gives_the_table_the_same_answer_mimo_thinking_off_or_on(self):
        with patch.dict(os.environ, self.env), patch.dict(config._ASKED, clear=True), \
                patch.object(config, "STATE", self.home / "state"):
            os.environ.pop(config.ADAPTER_DIR_ENV, None)
            self.assertEqual([[model["id"], model["label"], " ".join(model["efforts"])]
                              for model in config.catalog("opencode")], [
                ["mimo/mimo-v2.6-pro", "MiMo V2.6 Pro", "none high"],
                ["mimo/mimo-v2.6-flash", "MiMo V2.6 Flash", "none high"],
                ["opencode/deepseek-v4.1-flash-free", "DeepSeek V4.1 Flash Free", "low high max"],
                ["opencode/glm-5.3-flash-free", "GLM-5.3-Flash Free", "low high max"],
            ])

    # --- config ------------------------------------------------------------------
    def test_config_offers_mimo_last(self):
        with open(REPO / "config.default.toml", "rb") as fh:
            cfg = tomllib.load(fh)
        self.assertEqual(config.offered(cfg)[-1], "mimo")
        self.assertEqual(cfg["models"]["mimo"],
                         {"harness": "opencode", "model": "mimo/mimo-v2.6-pro",
                          "effort": "high", "provider": "mimo"})
        # no mode: its mode is the endpoint's
        self.assertEqual(cfg["providers"]["mimo"], {"maker": "Xiaomi"})

    def test_session_readers_pick_the_database_holding_the_newest_copy(self):
        from agentkit import harness
        from agentkit.harness import opencode

        sid, folder = "ses_0fa1c2d3e4ffAcmeCopy01", self.home / ".local/share/opencode"
        folder.mkdir(parents=True)
        first, second, third = folder / "opencode.db", folder / "opencode-second.db", self.root / "third.sqlite"

        def write(path, updated, tag, model, req_ms, err, extra=()):
            card = {"type": "tool", "name": "question", "time": {"completed": req_ms}, "state": {
                "status": "completed", "input": {"questions": [{"question": "Pick?", "options": [{"label": tag}]}]},
                "metadata": {"answers": [[tag]]}}}
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, parent_id TEXT, time_updated INTEGER);"
                                 "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, time_created INTEGER, time_updated INTEGER, data TEXT);")
                db.executemany("INSERT INTO session_v2 VALUES (?, ?, ?)", ((sid, None, updated), *extra))
                db.executemany("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", [
                    ("m1", sid, "user", 1, 1000, 1000, json.dumps({"text": f"prompt-{tag}"})),
                    ("m2", sid, "assistant", 2, req_ms, req_ms, json.dumps({"model": {"providerID": "mimo", "id": model, "variant": "high"}, "content": [{"type": "text", "text": f"reply-{tag}"}, card]})),
                    ("m3", sid, "idle", 3, req_ms + 1000, req_ms + 1000, json.dumps({"outcome": "failed", "error": {"type": "provider.error", "status": 500, "message": err}}))])

        write(first, 1000, "old", "mimo-v2.6-pro", 2000, "err-old")
        write(second, 5000, "new", "mimo-v2.6-flash", 6000, "err-new", extra=(("ses_onlysecond", None, 100),))
        (folder / "backup.db").mkdir()
        env = {k: v for k, v in self.env.items() if k not in ("XDG_DATA_HOME", "OPENCODE_DB")}
        with patch.dict(os.environ, env, clear=True):
            with harness.strictly():
                self.assertEqual(opencode.said({}, None, "ses_absent"), [])
            (folder / "corrupt.db").write_text("not a sqlite database")
            self.assertEqual((opencode.said({}, None, sid), list(opencode.user_messages({}, None, sid)), list(opencode.answers({}, None, sid))[0]["answer"], opencode.running({}, None, sid), opencode.last_request({}, None, sid), "err-new" in opencode.error({}, None, sid), opencode.idle_conversations(10)),
                             ([{"who": "user", "text": "prompt-new"}, {"who": "model", "text": "reply-new"}], [{"at": 1.0, "text": "prompt-new"}], "new", ("mimo/mimo-v2.6-flash", "high", 6.0), 6.0, True, [sid]))
            with harness.strictly():
                self.assertEqual(opencode.said({}, None, sid)[0]["text"], "prompt-new")
                self.assertRaises(OSError, opencode.said, {}, None, "ses_onlyInCorrupt")
            with closing(sqlite3.connect(third)) as db, db:
                db.executescript(f"CREATE TABLE session_v2 (id TEXT PRIMARY KEY, parent_id TEXT, time_updated INTEGER); INSERT INTO session_v2 VALUES ('{sid}', NULL, 9000);")
            os.environ["OPENCODE_DB"] = str(third)
            with harness.strictly():
                self.assertEqual((opencode.last_request({}, None, sid), opencode.said({}, None, sid)[0]["text"]), (6.0, "prompt-new"))
            third.unlink(); write(third, 9000, "third", "mimo-v2.6-pro", 8000, "err-third")
            self.assertEqual((opencode.last_request({}, None, sid), "err-third" in opencode.error({}, None, sid)), (8.0, True))
            os.environ["OPENCODE_DB"] = ""; self.assertEqual(opencode.idle_conversations(10), [])


if __name__ == "__main__":
    unittest.main()
