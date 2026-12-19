"""Local Git object and parent-chain proof for candidate merge evidence."""

from contextlib import contextmanager
import copy, hashlib, json, os, shlex, shutil, subprocess, sys, unittest, zlib
from types import MappingProxyType
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from test_delivery_local_objects import git
from agentkit import (
    gitcall, local_objects, verification, verification_coverage, verification_history, verification_service,
)


def write_loose(repo, kind, body, force=None):
    raw = f"{kind} {len(body)}\0".encode() + body
    oid = force or hashlib.sha1(raw).hexdigest()
    path = repo / ".git/objects" / oid[:2] / oid[2:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    path.write_bytes(zlib.compress(raw))
    return oid


def prove(repo, tip, claims, algorithm="sha1"):
    with local_objects.reader(repo, algorithm) as (read, _):
        return local_objects.proven(read, tip, claims)


class ObjectProof(Sandbox):
    def setUp(self):
        super().setUp()
        self.fx = self.build_repo("repo")

    def build_repo(self, name, algorithm="sha1"):
        repo = self.root / name
        if subprocess.run(["git", "init", "-q", f"--object-format={algorithm}", str(repo)], capture_output=True).returncode:
            return None
        (repo / "dir").mkdir()
        run = lambda *args: git(repo, *args, env=gitcall.STAMP)
        def commit(rel, *prep):
            for args in prep:
                run(*args)
            (repo / rel).write_text(f"{rel}\n")
            return (run("add", rel), run("commit", "-qm", rel), run("rev-parse", "HEAD"))[2]
        base, side = commit("dir/base.py"), commit("dir/side.py", ("checkout", "-qb", "side"))
        main1 = commit("dir/main.py", ("checkout", "-q", "-"))
        run("merge", "--no-ff", "-qm", "merge", "side")
        merged, tip = run("rev-parse", "HEAD"), commit("dir/tip.py")
        other, _ = commit("dir/other.py", ("checkout", "-qb", "unrelated", base)), run("tag", "-am", "t", "tip-tag", tip)
        return dict(repo=repo, base=base, side=side, main1=main1, merged=merged, tip=tip, other=other,
                    tag=run("rev-parse", "tip-tag"), tree=run("rev-parse", f"{side}^{{tree}}"),
                    subdir=run("rev-parse", f"{side}:dir"), blob=run("rev-parse", f"{side}:dir/side.py"))

    @contextmanager
    def shim(self, body):
        path = self.root / "git"
        path.write_text(body)
        path.chmod(0o755)
        with patch.dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}"):
            yield

    def test_valid_ancestors_non_first_parent_unrelated_ids_and_algorithms(self):
        for alg, fx in (("sha1", self.fx), ("sha256", self.build_repo("repo-sha256", "sha256"))):
            if fx is None:
                continue
            repo, tip, side, main1 = fx["repo"], fx["tip"], fx["side"], fx["main1"]
            w, absent, wrong_w = len(tip), "f" * len(tip), "a" * (64 if len(tip) == 40 else 40)
            with local_objects.reader(repo, alg) as (read, _):
                claims = {tip: {fx["blob"]}, side: {fx["tree"], fx["subdir"], fx["blob"]}, main1: set(),
                          fx["other"]: {absent}, absent: {fx["blob"]}, fx["tag"]: {fx["blob"]}, fx["tree"]: set(),
                          "0" * w: set(), side.upper(): set(), side[:-1]: set(), wrong_w: set(),
                          fx["base"]: {"short"}, fx["merged"]: fx["blob"]}
                self.assertEqual(local_objects.proven(read, tip, claims), {tip, side, main1})
                self.assertEqual(local_objects.proven(read, tip, {side: {fx["blob"]}}), {side})
                for bad in (None, "", "0" * w, tip.upper(), tip[:-1], wrong_w, fx["tag"], fx["tree"], fx["blob"], absent):
                    self.assertEqual(local_objects.proven(read, bad, {side: set()}), set())
                self.assertEqual((local_objects.proven(read, tip, {}), local_objects.proven(read, tip, None)), (set(), set()))
                if alg == "sha256":
                    self.assertEqual(local_objects.proven(read, tip[:40], {tip[:40]: set()}), set())

    def test_corrupt_objects_missing_author_duplicate_tree_and_warnings_decline(self):
        repo, tip, side, other, blob = (self.fx[k] for k in ("repo", "tip", "side", "other", "blob"))
        self.assertEqual(prove(repo, tip, {side: {"a" * 40}}), set())
        raw_b = bytes.fromhex(blob)
        for bad_tree in (b"100644 f\0" + raw_b + b"100644 f\0" + raw_b, b"100664 f\0" + raw_b):
            self.assertEqual(prove(repo, tip, {side: {write_loose(repo, "tree", bad_tree)}}), set())
        c_obj = lambda p, a, ts, force=None: write_loose(
            repo, "commit", f"tree {self.fx['tree']}\nparent {p}\n{a}committer a <a@b> {ts} +0000\n\nm\n".encode(), force)
        self.assertEqual(prove(repo, c_obj(c_obj(side, "", 1000000001), "author a <a@b> 1000000002 +0000\n", 1000000002), {side: {blob}}), set())
        self.assertEqual(prove(repo, tip, {side: {write_loose(repo, "blob", b"bar", hashlib.sha1(b"blob 3\0foo").hexdigest())}}), set())
        c_obj(other, "author a <a@b> 1000000003 +0000\n", 1000000003, self.fx["merged"])
        self.assertEqual(prove(repo, tip, {other: set()}), set())
        tip_path = repo / ".git/objects" / tip[:2] / tip[2:]
        restored = tip_path.with_suffix(".restored")
        restored.write_bytes(tip_path.read_bytes())
        c_obj(other, "author a <a@b> 1000000004 +0000\n", 1000000004, tip)
        with patch.object(subprocess, "run", lambda argv, *a, real=subprocess.run, **kw: (
                restored.replace(tip_path) if "pack-objects" in argv and restored.exists() else None, real(argv, *a, **kw))[1]):
            self.assertEqual(prove(repo, tip, {other: set()}), set())

    def test_isolation_process_count_and_no_lazy_fetch(self):
        repo, tip, side, other, blob = (self.fx[k] for k in ("repo", "tip", "side", "other", "blob"))
        git(repo, "config", "uploadpack.allowFilter", "true")
        partial = self.root / "partial"
        git(self.root, "clone", "-q", "--no-checkout", "--filter=blob:none", repo.as_uri(), str(partial))
        (repo / ".git/info/grafts").write_text(f"{tip} {other}\n")
        git(repo, "replace", "--graft", tip, other, env=gitcall.STAMP)
        with patch.dict(os.environ, GIT_GRAFT_FILE=str(repo / ".git/info/grafts")):
            self.assertEqual(prove(repo, tip, {other: set(), side: {blob}}), {side})
        trace, snap = self.root / "trace", lambda: {p: p.read_bytes() for p in (partial / ".git/objects").rglob("*") if p.is_file()}
        before = snap()
        with self.shim(f"#!/bin/sh\nunset GIT_NO_LAZY_FETCH\nexport GIT_TRACE2_EVENT={shlex.quote(str(trace))}\n"
                       f'exec {shlex.quote(shutil.which("git"))} "$@"\n'):
            self.assertEqual((prove(partial, tip, {side: {blob}}), snap()), (set(), before))
            trace.write_text("")
            claims = {self.fx[k]: set() for k in ("tip", "merged", "main1", "side", "base")}
            self.assertEqual(prove(partial, tip, claims), set(claims))
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        self.assertEqual([e["name"] for e in events if e["event"] == "cmd_name"], ["rev-list", "pack-objects", "index-pack", "rev-list"])
        self.assertFalse(any("fetch" in e["argv"] for e in events if e["event"] == "child_start"))
        git(repo, "commit-graph", "write", "--reachable")
        (repo / ".git/objects" / tip[:2] / tip[2:]).unlink()
        self.assertEqual(prove(repo, tip, {side: {blob}}), set())

    def test_early_stop_short_output_warnings_and_unsupported_git(self):
        repo, tip, merged, main1, side, base, blob = (self.fx[k] for k in ("repo", "tip", "merged", "main1", "side", "base", "blob"))
        real_git, drained = shutil.which("git"), self.root / "drained"
        py_shim = lambda cond, code: (f"#!{sys.executable}\nimport os, signal, sys\nif {cond}:\n{code}\n"
                                      f"os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])\n")
        walk = "'rev-list' in sys.argv and '--stdin' not in sys.argv"
        prefix = f"{tip} {merged}\n{merged} {main1} {side}\n"
        valid_walk = f"{prefix}{side} {base}\n"
        flood = (f"    sys.stdout.buffer.write({valid_walk.encode()!r}); sys.stdout.buffer.flush()\n"
                 f"    for _ in range(200): sys.stdout.buffer.write(b'{base} {base}\\n' * 1000)\n    open({str(drained)!r}, 'w').write('all'); raise SystemExit(0)")
        with self.shim(py_shim(walk, flood)):
            self.assertEqual(prove(repo, tip, {side: {blob}}), {side})
        self.assertFalse(drained.exists())
        for case, claims in (("SIGTERM", {merged: set()}), ("SIGPIPE", {merged: set()}), ("short", {merged: set(), base: set()})):
            with self.subTest(case=case):
                die = f"    sig = signal.{case}; signal.signal(sig, signal.SIG_DFL); os.kill(os.getpid(), sig)" if case != "short" else "    raise SystemExit(0)"
                with self.shim(py_shim(walk, f"    sys.stdout.write({prefix!r}); sys.stdout.flush()\n{die}")), patch.object(
                        subprocess, "Popen", lambda argv, *a, real=subprocess.Popen, **kw: (p := real(argv, *a, **kw), p.wait(timeout=10) if "rev-list" in argv else None)[0]):
                    self.assertEqual(prove(repo, tip, claims), set())
        for cond, out, err, rc in (
            (walk, valid_walk[:-1], "", 0), (walk, valid_walk, "warning: old\n", 0), ("'--stdin' in sys.argv", "", "warning: recheck\n", 0),
            ("'pack-objects' in sys.argv", "", "", 0), ("'pack-objects' in sys.argv", "1" * 40 + "\n", "", 0), ("'pack-objects' in sys.argv", "", "bad\n", 129),
            ("'index-pack' in sys.argv", "", "warning: fsck\n", 0), ("'index-pack' in sys.argv", "unexpected\n", "", 0), ("'index-pack' in sys.argv", "", "bad\n", 129),
        ):
            with self.subTest(cond=cond, out=out, err=err, rc=rc), self.shim(
                    py_shim(cond, f"    sys.stdout.write({out!r}); sys.stderr.write({err!r}); raise SystemExit({rc})")):
                self.assertEqual(prove(repo, tip, {side: {blob}}), set())

    def test_window_is_the_first_parent_line_git_reports_up_to_the_exact_tip(self):
        fx, repo, tip = self.fx, self.fx["repo"], self.fx["tip"]
        line = [(fx[k], git(repo, "rev-parse", f"{fx[k]}^{{tree}}")) for k in ("main1", "merged", "tip")]
        w = lambda since, to, limit=3, at=repo: verification_history.window(at, fx.get(since, since), fx.get(to, to), limit)
        self.assertEqual([w("base", "tip"), w("main1", "tip", 2), w("merged", "tip", 1), w("tip", "tip", 1)], [line, line[1:], line[2:], []])
        for since, to, limit in (("side", "tip", 9), ("other", "tip", 9), ("tip", "merged", 9), ("base", "tip", 2), ("base", "tip", 0),
                                 ("tip", "tip", 0), ("merged", "tip", True), ("merged", "tip", 1.0), ("base", "tip", "3"), ("base", "tip", -1),
                                 ("tip", "tag", 1), ("tag", "tip", 9), ("tree", "tree", 1), ("tip", tip.upper(), 1), (tip.upper(), "tip", 1),
                                 ("tip", tip[:-1], 1), ("0" * 40, "tip", 9), ("f" * 40, "f" * 40, 1), ("f" * 64, "f" * 64, 1), (None, "tip", 1)):
            with self.subTest(since=since, to=to, limit=limit):
                self.assertIsNone(w(since, to, limit))
        with patch.object(verification_history, "CEILING", 2):
            self.assertEqual([w("base", "tip", 10**9), w("main1", "tip", 10**9)], [None, line[1:]])
        if other := self.build_repo("repo-sha256", "sha256"):
            at, config = other["repo"], other["repo"] / ".git/config"
            # Alternates lend this SHA-256 checkout the SHA-1 store's objects, which are still not its history.
            (at / ".git/objects/info/alternates").write_text(f"{repo / '.git/objects'}\n")
            self.assertEqual([c for c, _ in w(other["base"], other["tip"], at=at)], [other[k] for k in ("main1", "merged", "tip")])
            self.assertEqual([w("base", "tip", at=at), w("tip", "tip", 1, at=at)], [None, None])
            config.write_text(config.read_text().replace("sha256", "future"))
            self.assertIsNone(w(other["base"], other["tip"], at=at))
        # Git takes the last of several known formats and refuses any value it does not know.
        config = (repo / ".git/config").read_text()
        for value, want in (("sha1", line), ("sha256\n\tobjectFormat = sha1", line), ("sha1\n\tobjectFormat = sha1", line), ("future", None),
                            ('" sha1 "', None), ('"sha1\\n"', None), ("future\n\tobjectFormat = sha1", None)):
            (repo / ".git/config").write_text(f"{config.replace('formatversion = 0', 'formatversion = 1')}[extensions]\n\tobjectFormat = {value}\n")
            self.assertEqual([w("base", "tip"), w("tip", "tip", 1)], [want, want and []], value)
        (repo / ".git/config").write_text(config)
        real, out = shutil.which("git"), "".join(f"{c} {t}\n" for c, t in reversed(line))
        shim = lambda code: self.shim(f"#!{sys.executable}\nimport os, sys, time\nif 'log' in sys.argv:\n    {code}\n"
                                      f"os.execv({real!r}, [{real!r}, *sys.argv[1:]])\n")
        for stdout, err, rc, want in ((out, "", 0, line[1:]), (out, "warning: x\n", 0, None), (out, "", 1, None),
                                      (out + out, "", 0, None), (out.replace(" ", "  ", 1), "", 0, None)):
            with self.subTest(stdout=stdout, err=err, rc=rc), shim(f"print(end={stdout!r}); print(end={err!r}, file=sys.stderr); sys.exit({rc})"):
                self.assertEqual(w("main1", "tip", 2), want)
        with shim("time.sleep(60)"), patch.object(gitcall, "local_cap", return_value=1), self.assertRaises(gitcall.Stopped):
            w("main1", "tip", 2)
        # A shallow clone lacks merged's parents and says so: its history ends there, short of main1.
        shallow = self.root / "shallow"
        git(self.root, "clone", "-q", "--depth=2", "--branch=tip-tag", repo.as_uri(), str(shallow))
        self.assertEqual([w("merged", "tip", 5, at=shallow), w("merged", "merged", 1, at=shallow), w("main1", "tip", 5, at=shallow)],
                         [line[2:], [], None])
        # Fetching tip with --depth=1 records it as shallow too, though merged is present: that record never cuts the walk.
        (shallow / ".git/shallow").write_text(f"{fx['merged']}\n{tip}\n")
        self.assertEqual(w("merged", "tip", 1, at=shallow), line[2:])
        # A linked checkout answers for itself, even while the primary checkout's HEAD is gone.
        linked, head = self.root / "linked", repo / ".git/HEAD"
        git(repo, "worktree", "add", "-q", "--detach", str(linked), tip)
        head.rename(head.with_suffix(".saved"))
        self.assertEqual([w("merged", "tip", 1, at=linked), w("tip", "tip", 1, at=linked)], [line[2:], []])
        head.with_suffix(".saved").rename(head)
        # Neither the checkout's commit-graph, replace refs, grafts nor its place on disk decide the history.
        git(repo, "commit-graph", "write", "--reachable")
        git(repo, "replace", "--graft", tip, fx["base"], env=gitcall.STAMP)
        (repo / ".git/info/grafts").write_text(f"{fx['merged']} {fx['side']}\n")
        moved = repo.rename(self.root / "moved")
        with patch.dict(os.environ, GIT_GRAFT_FILE=str(moved / ".git/info/grafts")):
            self.assertEqual([w("base", "tip", at=moved), w("base", "tip")], [line, None])
        (moved / ".git/objects" / fx["main1"][:2] / fx["main1"][2:]).unlink()
        self.assertIsNone(w("base", "tip", at=moved))

    def test_recorded_omits_only_absent_commits_in_the_checkouts_format(self):
        for fx in (self.fx, self.build_repo("repo-sha256", "sha256")):
            repo, side, tip = fx["repo"], fx["side"], fx["tip"]
            tree, width = git(repo, "rev-parse", f"{tip}^{{tree}}"), len(tip)
            targets = ["origin/main", "origin/release/v1", "origin/main",
                       "origin/-release", gitcall.probe_decode(b"origin/caf\xe9")]
            read = lambda *ids: verification_history.recorded(repo, width, targets, list(ids))
            self.assertEqual(read(), {})
            self.assertEqual(read(side, tip, side), {side: fx["tree"], tip: tree})
            wrong = 64 if width == 40 else 40
            self.assertIsNone(verification_history.recorded(repo, wrong, targets, ["a" * wrong]))
            for bad in (None, "HEAD", tip[:-1], tip.upper(), "0" * width, "a" * wrong, fx["tag"], tree, fx["blob"]):
                self.assertIsNone(read(side, bad), bad)
            for bad in (None, "main", "origin/", "origin/HEAD", "origin/HEAD/sub",
                        "origin/@{bad", "origin/a..b", "origin/a\0b"):
                self.assertIsNone(verification_history.recorded(repo, width, [*targets, bad], [tip]), bad)
            objects = repo / ".git/objects"
            obj = objects / side[:2] / side[2:]
            data = obj.read_bytes()
            obj.unlink()
            self.assertEqual(read(side, tip), {tip: tree})
            self.assertEqual(read(side), {})
            obj.write_bytes(data[:5])
            self.assertIsNone(read(side, tip))
            (objects / tree[:2] / tree[2:]).unlink()
            self.assertIsNone(read(tip))

    def test_recorded_checks_the_format_of_the_store_it_borrows(self):
        old, new, checkout = (self.root / name for name in ("old", "new", "current"))
        git(self.root, "init", "-q", "--object-format=sha256", str(old))
        git(self.root, "init", "-q", "--object-format=sha1", str(new))
        # Only the wrong-format store can see the commit, through an alternate.
        (old / ".git/objects/info/alternates").write_text(f"{self.fx['repo'] / '.git/objects'}\n")
        checkout.mkdir()
        live = checkout / ".git"
        live.symlink_to(old / ".git")
        read = lambda: verification_history.recorded(checkout, 40, ["origin/main"], [self.fx["side"]])
        self.assertIsNone(read())
        reader = local_objects.reader

        @contextmanager
        def switch(*args, **kw):
            with reader(*args, **kw) as result:
                replacement = checkout / ".git.next"
                replacement.symlink_to(new / ".git")
                replacement.replace(live)
                yield result

        with patch.object(local_objects, "reader", switch):
            self.assertIsNone(read())
        self.assertEqual(read(), {})

    def test_recorded_requires_exact_replies_and_propagates_stops(self):
        repo, side, tree = self.fx["repo"], self.fx["side"], self.fx["tree"]
        read = lambda: verification_history.recorded(repo, 40, ["origin/main"], [side])
        commit, root = f"{side} commit\n".encode(), f"{tree} tree\n".encode()
        for good, bad in ((b"sha1\n", b"sha256\n"), (commit, f"{tree} missing\n".encode()), (root, b"0" * 40 + b" tree\n")):
            for out, err, rc in ((good, b"warning", 0), (good, b"", 1), (bad, b"", 0), (b"", b"", 0),
                                 (good + good, b"", 0), (good[:-1], b"", 0), (b"\xff\n", b"", 0)):
                def run(argv, real=subprocess.run, **kw):
                    result = real(argv, **kw)
                    if result.stdout == good:
                        result.stdout, result.stderr, result.returncode = out, err, rc
                    return result
                with self.subTest(good=good, out=out, err=err, rc=rc), patch.object(subprocess, "run", run):
                    self.assertIsNone(read())
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 1)), self.assertRaises(gitcall.Stopped):
            read()

    def test_recorded_batches_large_commits_with_bounded_git_memory(self):
        repo, tree = self.fx["repo"], self.fx["tree"]
        body = git(repo, "cat-file", "commit", self.fx["side"]).encode() + b"\n" + b"detail\n" * 130_000
        commits = [write_loose(repo, "commit", body + f"{i}\n".encode()) for i in range(256)]
        # A pack larger than the reader's budget exercises mapping as well as message retention.
        subprocess.run(["git", "-C", repo, "pack-objects", "-q", "--compression=0", "--window=0", ".git/objects/pack/pack"],
                       input="".join(f"{oid}\n" for oid in [*commits, tree]).encode(), check=True, stdout=subprocess.DEVNULL)
        git(repo, "prune-packed")
        calls = self.root / "calls"
        with self.shim(f"#!/bin/bash\nulimit -v 131072 || exit 1\necho git >> {shlex.quote(str(calls))}\n"
                       f'exec {shlex.quote(shutil.which("git"))} "$@"\n'):
            self.assertEqual(verification_history.recorded(repo, 40, ["origin/main"], commits), dict.fromkeys(commits, tree))
        self.assertLess(len(calls.read_text().splitlines()), len(commits))

    def test_inspect_batches_history_preserves_intervening_revisions_and_validates_replies(self):
        fx, repo, go = self.fx, self.fx["repo"], verification_service.inspect
        tree = lambda commit: git(repo, "rev-parse", f"{commit}^{{tree}}")
        line = [[fx[k], tree(fx[k])] for k in ("main1", "merged", "tip")]
        digest, calls = "a" * 64, []
        good = lambda commit, outcome="pass", seconds=0.25, **extra: {
            "commit": commit, "tree": tree(commit), "outcome": outcome,
            "command_sha256": digest, "seconds": seconds, **extra,
        }
        # Divergent, reversed, empty, over-limit and invalid windows return None with no callback.
        for since, to, limit in (("side", "tip", 9), ("other", "tip", 9), ("tip", "merged", 9),
                                 ("tip", "tip", 1), ("base", "tip", 2), ("base", "tip", 0)):
            with self.subTest(since=since, to=to, limit=limit):
                self.assertIsNone(go(repo, fx[since], fx[to], limit, lambda r, c: calls.append((r, c))))
        self.assertEqual(calls, [])

        # Merged history resolves the window once, probes only tip, drops extra fields and pays only tip.
        with patch.object(verification_history, "window", wraps=verification_history.window) as win, \
             patch.object(verification_coverage, "outstanding", wraps=verification_coverage.outstanding) as cov:
            got = go(repo, fx["base"], fx["tip"], 3,
                     lambda r, c: (calls.append((r, c)), good(c, authorized=True, extra=object()))[1])
        want_pass = {"commit": fx["tip"], "tree": tree(fx["tip"]), "outcome": "pass",
                     "command_sha256": digest, "seconds": 0.25, "unanswered": line[:-1]}
        self.assertEqual((win.call_count, cov.call_count, calls, got, json.loads(json.dumps(got, allow_nan=False))),
                         (1, 2, [(repo, fx["tip"])], want_pass, want_pass))

        # A duplicate log row makes the window unusable before the probe can run.
        calls.clear()
        rows = [f"{fx[k]} {tree(fx[k])}\n" for k in ("tip", "merged", "merged", "main1", "base")]
        with self.shim(f"#!{sys.executable}\nimport os, sys\nif 'log' in sys.argv:\n"
                       f"    sys.stdout.write({''.join(rows)!r}); raise SystemExit(0)\n"
                       f"os.execv({shutil.which('git')!r}, [{shutil.which('git')!r}, *sys.argv[1:]])\n"):
            self.assertIsNone(go(repo, fx["base"], fx["tip"], 4, lambda r, c: calls.append((r, c))))
        self.assertEqual(calls, [])

        # A failure keeps its digest and timing and leaves every revision unanswered; linear 1-commit window.
        self.assertEqual(
            go(repo, fx["base"], fx["tip"], 3, lambda _r, c: {**good(c, "fail", 0), "command_sha256": "0" * 64}),
            {"commit": fx["tip"], "tree": tree(fx["tip"]), "outcome": "fail",
             "command_sha256": "0" * 64, "seconds": 0, "unanswered": line})
        self.assertEqual([go(repo, fx["merged"], fx["tip"], 1, lambda _r, c, o=o: good(c, o))["unanswered"]
                          for o in ("pass", "fail")], [[], line[-1:]])

        # Mismatched, malformed, subclassed or missing replies yield unknown with no digest or timing.
        class SubDict(dict): pass
        class SubStr(str): pass
        base_reply = good(fx["tip"])
        unknown = {"commit": fx["tip"], "tree": tree(fx["tip"]), "outcome": "unknown",
                   "command_sha256": None, "seconds": None, "unanswered": line}
        for reply in (
            None, [], SubDict(base_reply), MappingProxyType(base_reply),
            {**base_reply, "commit": fx["main1"]}, {**base_reply, "tree": tree(fx["main1"])},
            {**base_reply, "commit": SubStr(fx["tip"])}, {**base_reply, "outcome": SubStr("pass")},
            {**base_reply, "outcome": "unknown"}, {**base_reply, "outcome": "PASS"},
            {**base_reply, "command_sha256": "a" * 63}, {**base_reply, "command_sha256": "A" * 64},
            {**base_reply, "command_sha256": "a" * 64 + "\n"}, {**base_reply, "command_sha256": "g" * 64},
            {**base_reply, "seconds": -1}, {**base_reply, "seconds": True},
            {**base_reply, "seconds": float("inf")}, {**base_reply, "seconds": float("nan")},
            {k: v for k, v in base_reply.items() if k != "seconds"},
        ):
            with self.subTest(reply=repr(reply)):
                self.assertEqual(go(repo, fx["base"], fx["tip"], 3, lambda _r, _c, r=reply: r), unknown)

        # Exceptions including stops propagate from both the window read and the probe.
        for exc in (RuntimeError("boom"), gitcall.Stopped("stopped")):
            with self.subTest(exc=type(exc).__name__), self.assertRaises(type(exc)):
                go(repo, fx["base"], fx["tip"], 3, lambda _r, _c, e=exc: (_ for _ in ()).throw(e))
        with patch.object(verification_history, "window", side_effect=gitcall.Stopped("timeout")), \
             self.assertRaises(gitcall.Stopped):
            go(repo, fx["base"], fx["tip"], 3, lambda _r, _c: self.fail("probe must not run"))

        # Linear history with an intermediate syntax break repaired back to tip's exact tree:
        # passing on the newest commit retains both the broken commit and the matching-tree ancestor.
        run = lambda *args: git(repo, *args, env=gitcall.STAMP)
        def commit_text(text, msg):
            (repo / "dir/tip.py").write_text(text)
            return (run("add", "dir/tip.py"), run("commit", "-qm", msg), run("rev-parse", "HEAD"))[2]
        def syntax_probe(r, c):
            calls.append((r, c))
            try:
                compile(git(r, "show", f"{c}:dir/tip.py"), "dir/tip.py", "exec")
                return good(c, "pass")
            except SyntaxError:
                return good(c, "fail")
        run("checkout", "-q", fx["tip"])
        broken = commit_text("def broken(:\n", "break")
        self.assertEqual(go(repo, fx["tip"], broken, 1, syntax_probe)["outcome"], "fail")
        repaired = commit_text("dir/tip.py\n", "repair")
        self.assertEqual(tree(repaired), tree(fx["tip"]))
        calls.clear()
        rep = go(repo, fx["merged"], repaired, 4, syntax_probe)
        self.assertEqual((calls, rep["outcome"], rep["unanswered"]),
                         ([(repo, repaired)], "pass", [[fx["tip"], tree(fx["tip"])], [broken, tree(broken)]]))

        # Moving the checkout during probe keeps the observation bound to the original window's tip and tree.
        tip_tree = tree(repaired)
        def move_probe(reply_for_moved):
            def _probe(_r, _c):
                moved = commit_text(f"moved-{reply_for_moved}\n", f"move-{reply_for_moved}")
                return good(moved) if reply_for_moved else good(repaired)
            return go(repo, fx["merged"], repaired, 4, _probe)
        with patch.object(verification_history, "window", wraps=verification_history.window) as win:
            kept, mismatched = move_probe(False), move_probe(True)
        self.assertEqual((win.call_count, kept["commit"], kept["tree"], kept["outcome"]),
                         (2, repaired, tip_tree, "pass"))
        self.assertEqual(mismatched, {
            "commit": repaired, "tree": tip_tree, "outcome": "unknown", "command_sha256": None,
            "seconds": None, "unanswered": [[fx["tip"], tree(fx["tip"])], [broken, tree(broken)], [repaired, tip_tree]],
        })


    def test_observe_pays_only_a_whole_run_of_tips_own_rule_and_carries_what_stays_unpaid(self):
        fx, repo, calls = self.fx, self.fx["repo"], []
        run = lambda *args: git(repo, *args, env=gitcall.STAMP)
        tree = lambda commit: run("rev-parse", f"{commit}^{{tree}}")
        pair = lambda commit: [commit, tree(commit)]
        digest = lambda cmd: hashlib.sha256(json.dumps([cmd], separators=(",", ":")).encode()).hexdigest()
        def commit(path, text):
            (repo / path).write_text(text)
            return (run("add", path), run("commit", "-qm", path), run("rev-parse", "HEAD"))[2]
        def go(since, to, previous=None, **diff):
            def probe(r, c):
                calls.append(c)
                return {"commit": c, "tree": tree(c), "kind": "whole", "rules": run("rev-parse", f"{c}:AGENTS.md"),
                        "command_sha256": digest("bin/check"), "seconds": 1, "outcome": "pass", **diff}
            return verification_service.observe(repo, since, to, previous, probe)
        run("checkout", "-q", fx["tip"])
        focused = commit("AGENTS.md", "---\ntests: bin/check --only api\n---\n")
        whole = commit("AGENTS.md", "---\ntests: bin/check\n---\n")
        owed = [pair(focused), pair(whole)]

        # A passing subset, another rule or command, or a kind that is not the plain "whole" pays nothing.
        class SubStr(str): pass
        for diff in ({"kind": "selected"}, {"kind": SubStr("whole")}, {"kind": None}, {"tree": tree(focused)},
                     {"rules": run("rev-parse", f"{focused}:AGENTS.md")}, {"command_sha256": digest("bin/check --only api")}):
            with self.subTest(diff=diff):
                obs, debt = go(fx["tip"], whole, **diff)
                self.assertEqual((obs["outcome"], obs["seconds"], debt),
                                 ("unknown", None, {"unanswered": owed, "failed": None, "incomplete": False}))

        # A whole failure stays visible: a later green tip pays itself, never the failure or earlier debt.
        failed = go(fx["tip"], whole, outcome="fail")[1]
        self.assertEqual(failed, {"unanswered": owed, "failed": pair(whole), "incomplete": False})
        green, kept = commit("dir/tip.py", "green\n"), copy.deepcopy(failed)
        calls.clear()
        obs, debt = go(whole, green, failed, release=True)
        self.assertEqual((calls, obs, debt, failed), ([green], {
            "commit": green, "tree": tree(green), "outcome": "pass", "command_sha256": digest("bin/check"),
            "seconds": 1, "unanswered": []}, kept, kept))

        # Cold, off tip's first-parent line or past MAX_PENDING, tip alone is observed and coverage turns incomplete.
        for since in (None, fx["other"], fx["side"]):
            with self.subTest(since=since):
                self.assertEqual(go(since, green, failed), (obs, dict(kept, incomplete=True)))
        self.assertEqual(go(None, green, outcome="fail")[1], {"unanswered": [pair(green)], "failed": pair(green), "incomplete": True})
        with patch.object(verification, "MAX_PENDING", 1):
            self.assertEqual(go(fx["tip"], whole)[1], {"unanswered": [], "failed": None, "incomplete": True})

        # A readable tip declaring no whole check runs no worker, yet stays owed with its window,
        # or alone and incomplete without one.
        calls.clear()
        quiet, none = commit("AGENTS.md", "---\ntests: none\n---\n"), {"outcome": "unknown", "command_sha256": None, "seconds": None}
        self.assertEqual([go(green, quiet, kept), go(None, fx["tip"], kept), calls], [
            ({"commit": quiet, "tree": tree(quiet), **none, "unanswered": [pair(quiet)]}, dict(kept, unanswered=[*owed, pair(quiet)])),
            ({"commit": fx["tip"], "tree": tree(fx["tip"]), **none, "unanswered": [pair(fx["tip"])]},
             dict(kept, unanswered=[*owed, pair(fx["tip"])], incomplete=True)), []])

        # Invalid input, a malformed account or one at odds with Git's IDs or trees observes nothing
        # and runs no worker; an unchanged window or a tip Git cannot read is no work either.
        observe = lambda at, since, previous=None, probe=lambda *args: calls.append(args): \
            verification_service.observe(at, since, green, previous, probe)
        self.assertEqual([go(whole, "f" * 40), go(green, green), go("HEAD", green), go("a" * 64, green),
                          observe({"path": str(repo)}, whole), observe(repo, whole, probe={"kind": "whole"}), calls],
                         [None] * 6 + [[]])
        for bad in ({"unanswered": [], "failed": None}, dict(kept, unanswered=[["a" * 64, "b" * 64]], failed=None),
                    dict(kept, unanswered=[[green, tree(whole)]])):
            with self.subTest(bad=bad):
                self.assertEqual([observe(repo, whole, bad), observe(repo, None, bad)], [None, None])
        self.assertEqual((calls, failed), ([], kept))

        # Stops propagate from any worker, even one with an empty length, and from reading the
        # subject, which an unchanged window never reads.
        class Stopping:
            __len__ = lambda self: 0
            def __call__(self, *_): raise gitcall.Stopped("x")
        with self.assertRaises(gitcall.Stopped):
            observe(repo, whole, probe=Stopping())
        with patch.object(verification_history, "subject", side_effect=gitcall.Stopped("x")):
            self.assertIsNone(go(green, green))
            with self.assertRaises(gitcall.Stopped):
                go(whole, green)
        # Git still names a root tree it cannot read, and the window still reads, yet such a tip is unreadable.
        (repo / ".git/objects" / tree(green)[:2] / tree(green)[2:]).unlink()
        self.assertEqual([observe(repo, whole), verification_history.root(repo, green)], [None, None])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
