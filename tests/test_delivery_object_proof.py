"""Local Git object and parent-chain proof for candidate merge evidence."""

from contextlib import contextmanager
import copy, errno, hashlib, json, os, shlex, shutil, subprocess, sys, tempfile, unittest, zlib
from types import MappingProxyType, SimpleNamespace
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

    def test_a_missing_parent_only_cuts_paths_through_it(self):
        repo, tip, merged, side, main, base, other, blob = (
            self.fx[k] for k in ("repo", "tip", "merged", "side", "main1", "base", "other", "blob"))
        claims = {oid: {blob} for oid in (tip, main, side, base, other)}
        for gone, expected in ((side, {tip, main, base}), (main, {tip, side, base}),
                               (base, {tip, main, side}), (merged, {tip})):
            with self.subTest(gone=gone):
                path = repo / ".git/objects" / gone[:2] / gone[2:]
                saved = path.rename(self.root / "missing")
                try:
                    self.assertEqual(prove(repo, tip, claims), expected)
                finally:
                    saved.rename(path)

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
            (walk, f"?{side}\n" + valid_walk, "", 0),
            (walk, prefix + f"?{main1}\n?{main1}\n{side} {base}\n", "", 0),
            (walk, valid_walk[:-1], "", 0), (walk, valid_walk, "warning: old\n", 0), ("'--stdin' in sys.argv", "", "warning: recheck\n", 0),
            ("'pack-objects' in sys.argv", "", "", 0), ("'pack-objects' in sys.argv", "1" * 40 + "\n", "", 0), ("'pack-objects' in sys.argv", "", "bad\n", 129),
            ("'index-pack' in sys.argv", "", "warning: fsck\n", 0), ("'index-pack' in sys.argv", "unexpected\n", "", 0), ("'index-pack' in sys.argv", "", "bad\n", 129),
        ):
            with self.subTest(cond=cond, out=out, err=err, rc=rc), self.shim(
                    py_shim(cond, f"    sys.stdout.write({out!r}); sys.stderr.write({err!r}); raise SystemExit({rc})")):
                self.assertEqual(prove(repo, tip, {side: {blob}}), set())

    def test_large_blobs_stream_with_loose_zlib_verification_across_alternates(self):
        repo, tip, side = (self.fx[k] for k in ("repo", "tip", "side"))
        (repo / "large.bin").write_bytes(b"a" * (1024 * 1024 + 1))
        oid1 = git(repo, "hash-object", "-w", "--", "large.bin")
        (repo / "large2.bin").write_bytes(b"b" * (1024 * 1024 + 1))
        oid2 = git(repo, "hash-object", "-w", "--", "large2.bin")
        cfg, calls, real = (repo / ".git/config").read_bytes(), [], subprocess.run

        def trace(cmd, *a, **kw):
            if cmd[0] == "git":
                calls.append(cmd[1:])
            return real(cmd, *a, **kw)

        with patch.object(subprocess, "run", trace):
            self.assertEqual(prove(repo, tip, {side: {oid1, oid2}}), {side})
        self.assertEqual((repo / ".git/config").read_bytes(), cfg)
        packed = [c for c in calls if "pack-objects" in c or "index-pack" in c]
        self.assertEqual({next(k for k in ("pack-objects", "index-pack") if k in c) for c in packed},
                         {"pack-objects", "index-pack"})
        self.assertTrue(all(any(str(v).lower() == "core.bigfilethreshold=1m" for v in c) for c in packed))
        self.assertEqual(sum("count-objects" in c for c in calls), 2)
        self.assertFalse(any("core.bigfilethreshold=1m" in (str(v).lower() for v in c)
                             for c in calls if c not in packed))

        # Bounded streaming checks trailing bytes, truncation, checksum errors, double streams and
        # non-regular entries across chunk boundaries, special paths, nested alternates and both hashes.
        for alg in ("sha1", "sha256"):
            fx = self.build_repo('test space\\é\n"dir-' + alg, alg)
            if fx is None:
                continue
            src_repo, a_tip, a_side = fx["repo"], fx["tip"], fx["side"]
            store = src_repo / ".git/objects"
            mirror, linked = self.root / f"mirror-{alg}", self.root / f"linked-{alg}"
            for target in (mirror, linked):
                git(self.root, "init", f"--object-format={alg}", "-q", str(target))
            quoted = b"".join(b"\\%03o" % n for n in os.fsencode(store))
            (mirror / ".git/objects/info/alternates").write_bytes(b'"' + quoted + b'"\n')
            (linked / ".git/objects/info/alternates").write_bytes(os.fsencode(mirror / ".git/objects") + b"\n")
            (src_repo / "large.bin").write_bytes(b"x" * (1024 * 1024 + 1))
            oid = git(src_repo, "hash-object", "-w", "--", "large.bin")
            loose = store / oid[:2] / oid[2:]
            packed_bytes = loose.read_bytes()
            loose.chmod(0o644)
            ask = lambda view=linked: prove(view, a_tip, {a_side: {oid}}, alg)
            with patch.object(local_objects, "_STREAM_CHUNK", 16):
                self.assertEqual((ask(src_repo), ask(linked)), ({a_side}, {a_side}))
                for fault, wrong in (("trailing", packed_bytes + b"junk"), ("nul", packed_bytes + b"\x00"),
                                     ("double", packed_bytes + packed_bytes), ("cut", packed_bytes[:-1]),
                                     ("wrong", packed_bytes[:-1] + bytes([packed_bytes[-1] ^ 16]))):
                    with self.subTest(alg=alg, fault=fault):
                        loose.write_bytes(wrong)
                        try:
                            self.assertEqual(ask(), set())
                        finally:
                            loose.write_bytes(packed_bytes)
                self.assertEqual(ask(), {a_side})
            git(src_repo, "add", "large.bin")
            git(src_repo, "commit", "-qm", "packed", env=gitcall.STAMP)
            git(src_repo, "gc", "--quiet")
            self.assertFalse(loose.exists())
            self.assertEqual(ask(), {a_side})
            loose.parent.mkdir(parents=True, exist_ok=True)
            loose.mkdir()
            self.assertEqual(ask(), set())
            loose.rmdir()
            loose.write_bytes(packed_bytes + b"junk")
            self.assertEqual(ask(), set())
            loose.unlink()
            self.assertEqual(ask(), {a_side})

        # Failing or malformed count-objects output declines; timeouts propagate from _prove.
        real_git = shutil.which("git")
        for out, err, rc in (("", "", 128), ("count: 0\n", "", 0), ("alternate: /nonexistent\n", "", 0),
                             ('alternate: "unterminated\n', "", 0), ("alternate: relative/store\n", "", 0),
                             (f"alternate: {repo / '.git/objects'}", "", 0),
                             (f"alternate: {repo / '.git/objects'}\n", "warning\n", 0)):
            with self.subTest(count_objects=(out, err, rc)), self.shim(
                    f"#!{sys.executable}\nimport os, sys\nif 'count-objects' in sys.argv:\n"
                    f"    sys.stdout.write({out!r}); sys.stderr.write({err!r}); raise SystemExit({rc})\n"
                    f"os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])\n"):
                self.assertEqual(prove(repo, tip, {side: {oid1}}), set())
        timeout_count = lambda cmd, *a, **kw: (
            (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 1)) if "count-objects" in cmd else real(cmd, *a, **kw))
        with local_objects.reader(repo, "sha1") as (read, _):
            with patch.object(subprocess, "run", timeout_count), self.assertRaises(subprocess.TimeoutExpired):
                local_objects._prove(read, tip, {side: {oid1}})
            with patch.object(subprocess, "run", timeout_count):
                self.assertEqual(local_objects.proven(read, tip, {side: {oid1}}), set())
            # gitcall.Stopped from inspection must propagate immediately, never retry as a dep failure.
            with self.assertRaises(gitcall.Stopped):
                local_objects._prove(read, tip, {side: {oid1}},
                                     lambda _pg, _f: (_ for _ in ()).throw(gitcall.Stopped("stop")))
        with patch.object(local_objects.time, "monotonic", return_value=1.0), self.assertRaises(subprocess.TimeoutExpired):
            local_objects._loose_sig(repo / ".git/objects" / oid1[:2] / oid1[2:], 0.0)

        # Concurrent store mutations around pack-objects (pruned corrupt loose, newly written corrupt
        # loose, or edited alternates) decline, and missing-loose scans honor the local cap.
        src1 = repo / ".git/objects" / oid1[:2] / oid1[2:]
        saved1 = src1.read_bytes()
        src1.chmod(0o644)
        src1.write_bytes(saved1 + b"junk")
        def prune_after_pack(cmd, *a, **kw):
            res = real(cmd, *a, **kw)
            if "pack-objects" in cmd and src1.exists():
                git(repo, "prune", "--expire=now")
            return res
        with patch.object(subprocess, "run", prune_after_pack):
            self.assertEqual(prove(repo, tip, {side: {oid1}}), set())
        src1.write_bytes(saved1)
        git(repo, "gc", "--quiet")
        deps = {self.fx[k] for k in ("blob", "tree", "subdir")}
        dep_paths = {repo / ".git/objects" / x[:2] / x[2:] for x in deps}
        self.assertFalse(any(p.exists() for p in dep_paths))
        def write_corrupt_before_pack(cmd, *a, **kw):
            if "pack-objects" in cmd and not src1.exists():
                src1.parent.mkdir(parents=True, exist_ok=True)
                src1.write_bytes(saved1 + b"junk")
            return real(cmd, *a, **kw)
        with patch.object(subprocess, "run", write_corrupt_before_pack):
            self.assertEqual(prove(repo, tip, {side: {oid1}}), set())
        src1.unlink(missing_ok=True)
        alt_file = repo / ".git/objects/info/alternates"
        def edit_alt_before_pack(cmd, *a, **kw):
            if "pack-objects" in cmd and not alt_file.exists():
                alt_file.write_text("# changed\n")
            return real(cmd, *a, **kw)
        with patch.object(subprocess, "run", edit_alt_before_pack):
            self.assertEqual(prove(repo, tip, {side: deps}), set())
        alt_file.unlink(missing_ok=True)

        # A new store can appear after Git lists stores but before the first alternates stat.
        writer = self.root / "secondary"
        damaged = write_loose(writer, "blob", b"data" * 300000)
        store = writer / ".git/objects"
        with (store / damaged[:2] / damaged[2:]).open("ab") as stream:
            stream.write(b"junk")
        def add_after_count(cmd, *a, **kw):
            result = real(cmd, *a, **kw)
            if "count-objects" in cmd and not alt_file.exists():
                alt_file.write_bytes(os.fsencode(store) + b"\n")
            return result
        with local_objects.reader(repo, "sha1") as (read, _):
            for oid in (damaged, self.fx["blob"]):
                with patch.object(subprocess, "run", add_after_count):
                    self.assertEqual(local_objects.proven(read, tip, {side: {oid}}), set())
                self.assertEqual(local_objects.proven(read, tip, {side: deps}), {side})
                alt_file.unlink()

        opened, real_open = [], os.open
        def slow_open(path, *a, **kw):
            if path in dep_paths:
                opened.append(path)
            return real_open(path, *a, **kw)
        clock = SimpleNamespace(monotonic=lambda: 1.1 * len(opened))
        with local_objects.reader(repo, "sha1") as (read, _), patch.object(local_objects, "time", clock), \
             patch.object(gitcall, "local_cap", return_value=2), patch.object(os, "open", slow_open), \
             self.assertRaises(subprocess.TimeoutExpired):
            local_objects._prove(read, tip, {side: deps})
        self.assertLess(len(opened), len(deps))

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
        for tag in ({}, {"kind": "whole"}):
            self.assertEqual([go(repo, fx["merged"], fx["tip"], 1, lambda _r, c, o=o: good(c, o, **tag))["unanswered"]
                              for o in ("pass", "fail")], [[], line[-1:]], tag)

        # Mismatched, malformed, subclassed, missing or not whole replies yield unknown with no digest
        # or timing, from the one probe call.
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
            *({**base_reply, "kind": kind} for kind in ("selected", "piece", "split", None, SubStr("whole"))),
        ):
            with self.subTest(reply=repr(reply)):
                calls.clear()
                self.assertEqual((go(repo, fx["base"], fx["tip"], 3, lambda _r, c, r=reply: (calls.append(c), r)[1]), calls),
                                 (unknown, [fx["tip"]]))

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
        checkpoint_tree = tree(fx["tip"])
        (repo / ".git/objects" / checkpoint_tree[:2] / checkpoint_tree[2:]).unlink()
        self.assertEqual(go(fx["tip"], whole)[1], dict(unanswered=owed[:1], failed=None, incomplete=False))

    def test_visit_owes_each_published_revision_but_exact_passes_and_keeps_the_first_failure_and_cost(self):
        fx, repo, calls = self.fx, self.fx["repo"], []
        run = lambda *args: git(repo, *args, env=gitcall.STAMP)
        pair = lambda commit: [commit, run("rev-parse", f"{commit}^{{tree}}")]
        def put(text, rule="bin/check"):
            (repo / "AGENTS.md").write_text(f"---\ntests: {rule}\n---\n")
            (repo / "dir/tip.py").write_text(text)
            return (run("add", "."), run("commit", "-qm", text), pair(run("rev-parse", "HEAD")))[2]
        run("checkout", "-q", fx["tip"])
        a, b, c, d, e = map(put, "abcde")
        other, moved = pair(fx["other"]), [fx["main1"], a[1]]
        digest, costs = hashlib.sha256(b'["bin/check"]').hexdigest(), {"peak_mb": 91, "box_cpu_seconds": 2.5}
        def visit(row, prior=None, reply=None, **diff):
            def check(*args):
                calls.append(args)
                return reply if reply is not None else {
                    "kind": "whole", "commit": args[1], "tree": pair(args[1])[1], "rules": run("rev-parse", f"{args[1]}:AGENTS.md"),
                    "command_sha256": digest, "seconds": 2, "outcome": "fail" if args[1] == b[0] else "pass", "argv": ["bin/check"], **costs, **diff}
            kept = copy.deepcopy([row, prior])
            got = verification_service.visit(repo, row, prior, "turn", check=check)
            self.assertEqual([row, prior, json.loads(json.dumps(got, allow_nan=False))], [*kept, got])
            return got
        row = lambda tip, *pending, target="origin/main": {"target": target, "tip": tip[0], "noticed": 1, "incomplete": True, "pending": [*pending]}
        at = lambda tip, report, completed=True: {"target": "origin/main", "tip": tip[0], "completed": completed, "report": report}
        cover = lambda *owed, failed=None, incomplete=False: {"unanswered": [*owed], "failed": failed, "incomplete": incomplete}
        report = lambda tip, outcome, coverage, passed=(), **more: {"v": 1, "target": "origin/main", "commit": tip[0], "tree": tip[1], "command_sha256": digest,
                                                                    "seconds": 2, "outcome": outcome, "coverage": coverage, "invoked": True, "passed": [*passed], **more}
        clean = report(a, "pass", cover(), [a])

        self.assertEqual([visit(row(b, a, b)), calls],
                         [report(b, "fail", cover(a, b, failed=b, incomplete=True), **costs), [(repo, b[0], "origin/main", "turn")]])

        failing = visit(row(b, a, b), at(a, clean))
        self.assertEqual(failing, report(b, "fail", cover(b, failed=b), [a], **costs))
        repaired = visit(row(e, a, b, c, d, e), at(b, failing))
        self.assertEqual(repaired, report(e, "pass", cover(b, c, d, failed=b), [a, e], **costs))
        self.assertEqual(visit(row(d), at(a, dict(clean, passed=[c, a])))["coverage"], cover(b))
        quiet = put("quiet", "none")
        self.assertEqual(visit(row(quiet, a, b, c, d, e, other, e, quiet), at(e, repaired)), report(
            quiet, "unknown", cover(b, c, d, other, quiet, failed=b), [a, e], command_sha256=None, seconds=None, invoked=False))
        # A path-filtered ls-tree stops at z and hides the second rule, even on a repeat.
        rules, disabled = (bytes.fromhex(run("rev-parse", f"{tip[0]}:AGENTS.md")) for tip in (a, quiet))
        entry = b"100644 AGENTS.md\0"
        tree = write_loose(repo, "tree", entry + rules + b"100644 z\0" + disabled + entry + disabled)
        imported = [run("commit-tree", tree, "-m", "import"), tree]
        self.assertIsNone(verification_history.subject(repo, imported[0]))
        self.assertEqual(visit(row(imported)), report(
            imported, "unknown", cover(imported, incomplete=True), command_sha256=None, seconds=None, invoked=False))
        self.assertIsNone(visit(row(imported, a), at(imported, report(imported, "pass", cover(), [imported]))))
        with patch.object(verification_history, "TREE_BYTES", 1):
            self.assertEqual(visit(row(a)), report(
                a, "unknown", cover(a, incomplete=True), command_sha256=None, seconds=None, invoked=False))

        # Back at a reported tip no worker runs, even when Git cannot walk: its answer, costs and failure
        # stand, what was published meanwhile is owed once after its debt, never a credit, and history
        # turns incomplete.
        calls.clear()
        with patch.object(verification_history, "window", return_value=None):
            back = visit(row(e, a, c, other, e, other), at(e, repaired))
        self.assertEqual([back, visit(row(b, a, b, c), at(b, failing)), calls],
                         [dict(repaired, coverage=cover(b, c, d, other, failed=b, incomplete=True)),
                          dict(failing, coverage=cover(b, c, failed=b, incomplete=True)), []])
        # A duplicate needs only the checkout's format, even without space for a scratch directory.
        real_run = subprocess.run
        def only_format(argv, *args, **kw):
            if "--show-object-format" not in argv:
                raise AssertionError(f"unexpected git call: {argv}")
            return real_run(argv, *args, **kw)
        with patch.object(subprocess, "run", only_format), \
             patch.object(tempfile, "mkdtemp", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertEqual([visit(row(e, a, other, e), at(e, back)), visit(row(b, a, b), at(b, failing)), calls],
                             [back, failing, []])
        for exc in (subprocess.TimeoutExpired("git", 1), OSError(errno.EAGAIN, "busy"), OSError(errno.EDQUOT, "quota")):
            with patch.object(subprocess, "run", side_effect=exc), self.assertRaises(verification.Deferred):
                visit(row(e, a, other, e), at(e, back))
        for bad_format in (subprocess.CompletedProcess(["git"], 0, b"sha256\n", b""),
                           subprocess.CompletedProcess(["git"], 128, b"", b"fatal\n"),
                           OSError(errno.EACCES, "denied")):
            with patch.object(subprocess, "run", side_effect=[bad_format]):
                self.assertIsNone(visit(row(e, a, other, e), at(e, back)))
        self.assertEqual(visit(row(quiet, a, b, c, d, e, other, quiet), at(e, back))["coverage"], cover(b, c, d, other, quiet, failed=b, incomplete=True))
        # Over the byte bound older credits go first, and only then the newest debt.
        lean, kept, thin = (dict(repaired, coverage=cover(*owed, failed=b, incomplete=True), passed=[e]) for owed in ([b, c, d, other], [b, c, d], [b]))
        with patch.object(verification, "REPORT_BYTES", len(json.dumps(lean))):
            self.assertEqual(visit(row(e, other), at(e, dict(kept, passed=[a, e]))), lean)
        with patch.object(verification, "REPORT_BYTES", len(json.dumps(kept))):
            self.assertEqual(visit(row(e, c, d, other), at(e, dict(thin, passed=[a, e]))), kept)
        # An interrupted attempt or another target at that tip is checked as before.
        for prior in (at(e, repaired, False), dict(at(e, dict(repaired, target="origin/trunk")), target="origin/trunk")):
            calls.clear()
            self.assertEqual([visit(row(e, other), prior)["coverage"], calls], [back["coverage"], [(repo, e[0], "origin/main", "turn")]])
        # An unpaid tip keeps its first place in publication order, before a sibling published after it.
        self.assertEqual(visit(row(b, a, b, other), at(a, clean))["coverage"], cover(b, other, failed=b))

        # An interrupted retarget clears credit but keeps the restored target's checkpoint.
        for prior, owed in ((at(d, failing, False), [b, c, d]), (at(other, failing, False), [b, c, d, other]), (at(["f" * 40], failing, False), [b, c, d]),
                            (at(c, None, False), [a, b, c, d]), (at(other, repaired, False), [b, c, d, other]),
                            (dict(at(other, repaired, False), target="origin/trunk"), [b, c, d, a, other])):
            with self.subTest(prior=prior):
                self.assertEqual(visit(row(e, a, b, c, d, e), prior)["coverage"], cover(*owed, failed=prior["report"] and b, incomplete=True))

        self.assertEqual(visit(row(e), dict(at(other, failing, False), target="origin/trunk"))["coverage"], cover(b, other, c, d, failed=b, incomplete=True))
        retargeted = visit(row(e, a, b, c, d, e, target="origin/trunk"), at(b, failing))
        self.assertEqual([*map(retargeted.get, ("target", "coverage", "passed")), calls[-1][2]],
                         ["origin/trunk", cover(b, a, c, d, failed=b, incomplete=True), [e], "origin/trunk"])
        # A whole failure revokes a pass. An inconclusive retry leaves it usable on the next visit.
        retry = visit(row(a, a), at(b, failing), kind="selected")
        self.assertEqual(retry, report(a, "unknown", cover(b, failed=b, incomplete=True), [a], command_sha256=None, seconds=None, **costs))
        self.assertEqual(visit(row(c, a, b, c), at(a, retry))["coverage"], retry["coverage"])
        self.assertEqual(visit(row(a, a), at(b, failing), outcome="fail"), report(a, "fail", cover(b, a, failed=b, incomplete=True), **costs))
        with patch.object(verification, "MAX_PENDING", 3):
            last = visit(row(e, a), at(d, visit(row(d, a), at(c, visit(row(c, a), at(a, clean))))))
            self.assertEqual([last["coverage"], last["passed"]], [cover(b), [a, d, e]])
        with patch.object(verification, "MAX_PENDING", 2):
            # Full debt leaves room for credit, even across a pass outside the published list.
            full = visit(row(c, a, b, c))
            off = visit(row(d, b, c), at(c, full))
            self.assertEqual(visit(row(a, b, c), at(d, off))["coverage"], cover(b, incomplete=True))
            self.assertEqual([*map(visit(row(e, a, b, c, d, e)).get, ("coverage", "passed")), visit(row(d, a, c, d), at(c, report(c, "pass", cover(), [a, c])))["passed"]],
                             [cover(a, b, incomplete=True), [e], [c, d]])
            crowded = report(b, "unknown", cover(a, c, incomplete=True), command_sha256=None, seconds=None)
            self.assertEqual(visit(row(c, b, b), at(b, crowded))["coverage"], cover(a, b, incomplete=True))
            self.assertEqual(visit(row(b, a, b, c, d), at(b, failing))["coverage"], cover(b, c, failed=b, incomplete=True))
            # Trimmed to fit, a failure whose own debt the count bound already cut would be refused next time.
            cut = visit(row(b, c, d, b))
            self.assertEqual(cut, report(b, "fail", cover(c, d, failed=b, incomplete=True), **costs))
            with patch.object(verification, "REPORT_BYTES", len(json.dumps(cut)) - 1):
                self.assertIsNone(visit(row(b, c, d, b)))
        with patch.object(verification, "MAX_PENDING", 1):
            self.assertEqual([visit(row(b, other, target="origin/trunk"), at(b, dict(failing, passed=[])), outcome="pass")["coverage"],
                              visit(row(b, a, b, other), at(a, clean))["coverage"]], [cover(other, failed=b, incomplete=True), cover(b, failed=b, incomplete=True)])

            listed = visit(row(c, c))
            off = visit(row(d, c), at(c, listed))
            self.assertEqual(off["passed"], [c])
            # Retried after a publisher gap, an interrupted tip stays owed, as storage keeps no credit for it.
            self.assertEqual([*map(visit(row(c), at(c, off, False), kind="selected").get, ("coverage", "passed"))], [cover(c, incomplete=True), [d]])
            self.assertEqual(visit(row(e, c, d), at(d, off))["coverage"], cover(incomplete=True))
        with patch.object(verification, "REPORT_BYTES", 100):
            self.assertIsNone(visit(row(a)))

        unknown = report(b, "unknown", cover(b), [a], command_sha256=None, seconds=None)
        for diff in ({"kind": "selected"}, {"commit": a[0]}, {"tree": a[1]}, {"command_sha256": "0" * 64}, {"outcome": "PASS"}):
            with self.subTest(diff=diff):
                self.assertEqual(visit(row(b, a, b), at(a, clean), **diff), dict(unknown, **costs))
        self.assertEqual(visit(row(b, a, b), at(a, clean), []), unknown)
        for diff, kept in (({"peak_mb": 0, "box_cpu_seconds": 0.5}, {"peak_mb": 0, "box_cpu_seconds": 0.5}), ({"peak_mb": -1, "box_cpu_seconds": float("nan")}, {}),
                           ({"peak_mb": True, "box_cpu_seconds": "2"}, {}), ({"peak_mb": float("inf"), "box_cpu_seconds": None}, {})):
            with self.subTest(diff=diff):
                self.assertEqual(visit(row(b, a, b), at(a, clean), **diff), report(b, "fail", cover(b, failed=b), [a], **kept))

        # Whether the worker ran was decided then: a reported rule blob Git no longer reads, or reads only now, refuses nothing.
        spaced, after = put("spaced", "bin/check "), put("after")
        loose = lambda oid: repo / ".git/objects" / oid[:2] / oid[2:]
        stored, hidden = loose(run("rev-parse", f"{spaced[0]}:AGENTS.md")), self.root / "hidden"
        passed, _ = visit(row(spaced, spaced)), stored.rename(hidden)
        self.assertEqual([passed["invoked"], bare := visit(row(spaced, spaced))],
                         [True, report(spaced, "unknown", cover(spaced, incomplete=True), command_sha256=None, seconds=None, invoked=False)])
        self.assertEqual(visit(row(after, spaced, after), at(spaced, passed))["coverage"], cover(incomplete=True))
        hidden.rename(stored)
        self.assertEqual(visit(row(after, spaced, after), at(spaced, bare))["coverage"], cover(spaced, incomplete=True))

        calls.clear()
        good, prior = row(e, a, b, c, d, e), at(b, failing)
        names = ("", None, "main", "origin/", "origin//main", "origin/main ", "origin/main~1")
        bogus = ((self.root / "bogus").write_text("tree 0\n"), run("hash-object", "-t", "commit", "--literally", "-w", str(self.root / "bogus")))[1]
        cases = [(None, prior), *((dict(good, target=bad), prior) for bad in names), *((good, dict(at(c, failing, False), target=bad)) for bad in names),
                 *((good, at(c, dict(failing, target=bad), False)) for bad in names), (dict(good, pending=[moved, *good["pending"]]), prior),
                 (dict(good, pending=None), prior), (dict(good, pending=[a, b[:1]]), prior), (dict(good, pending=[a, [b, b[1]]]), prior),
                 (dict(good, pending=[["f" * 40, b[1]], *good["pending"]]), at(b, dict(failing, passed=[a, ["f" * 40, a[1]]]))),
                 (good, at(a, dict(clean, passed=[]))), (row(a, target="origin/trunk"), at(b, dict(failing, passed=[[a[0], c[1]]]))),
                 (dict(good, pending=[[c[0], a[1]], *good["pending"]]), prior), (row(e, [b[0], a[1]], e, target="origin/trunk"), prior),
                 (row(e, e), at(a, dict(clean, tree=b[1], passed=[[a[0], b[1]]]))), (dict(good, pending=[[a[1], b[1]], *good["pending"]]), prior),
                 (dict(good, pending=[[bogus, a[1]], *good["pending"]]), prior),
                 (row(e, target="origin/trunk"), at([wide := "1" * 64], report([wide, "2" * 64], "pass", cover(), [[wide, "2" * 64]]))),
                 (dict(good, tip="f" * 40), prior), (good, []), (good, {}), (good, dict(prior, slot=1)),
                 (good, dict(at(c, failing, False), tip="HEAD")), (row(e, ["f" * 40, a[1]], ["f" * 40, b[1]]), prior),
                 (good, dict(prior, completed=1)), (good, dict(at(c, failing, False), tip="1" * 64)), (good, at(c, failing)), (good, at(b, None)),
                 (row(b, a, [c[0], a[1]]), prior), (row(b, ["f" * 40, c[1]]), prior),
                 (row(b, c), at(b, dict(failing, command_sha256="1" * 64)))]
        for name in (*names, "origin/HEAD", "origin/acme\ud800"):
            cases.append((row(b, a, b, target=name), dict(prior, target=name, report=dict(failing, target=name))))
        for bad in (dict(failing, v=2), dict(failing, v=True), dict(failing, command_sha256=hashlib.sha256(b'["bin/check --only"]').hexdigest()),
                    dict(failing, argv=["bin/check"]), dict(failing, invoked=1), report(b, "fail", cover(b, failed=b), invoked=False),
                    dict(failing, invoked=False, outcome="unknown", command_sha256=None, seconds=None), dict(failing, seconds=None), dict(failing, command_sha256=None),
                    dict(failing, outcome="pass"), dict(failing, coverage=cover(b)), dict(failing, coverage=None), dict(failing, tree=a[1]), dict(failing, peak_mb=-1),
                    dict(failing, passed=None), dict(failing, passed=[b]), dict(failing, passed=[a, a]), dict(failing, passed=[moved]),
                    dict(failing, coverage=cover(moved, b, failed=b)), dict(failing, coverage=cover(b, failed=moved)), dict(failing, coverage=cover(a, b, failed=b)),
                    dict(failing, passed=[["1" * 64, "2" * 64]])):
            cases.append((good, at(b, bad)))
        for bad_row, bad_prior in cases:
            with self.subTest(row=bad_row, prior=bad_prior):
                self.assertIsNone(visit(bad_row, bad_prior))

        # An absent commit can return after recorded(), even the checkpoint omitted from the walk.
        with patch.object(verification_history, "recorded", return_value={}):
            self.assertIsNone(visit(row(e), at(b, dict(failing, passed=[[c[0], a[1]]]))))
        checkpoint = loose(a[0])
        checkpoint.rename(hidden)
        def restore(*args, read=verification_history.recorded):
            known = read(*args)
            hidden.rename(checkpoint)
            return known
        with patch.object(verification_history, "recorded", restore):
            self.assertIsNone(visit(row(e), at(a, dict(clean, tree=b[1], passed=[[a[0], b[1]]]))))
        for remaining in ([b, c], [a, c], [a, b]):
            with patch.object(verification_history, "recorded", return_value=dict(remaining)):
                self.assertIsNone(visit(row(c), at(a, clean)))
        tree, settled = loose(c[1]), at(c, report(c, "pass", cover(), [a, c]))
        tree.rename(hidden)
        self.assertEqual([visit(row(e), prior), visit(row(c, a, d), settled), visit(row(c, a, c), settled)],
                         [None, None, settled["report"]])
        hidden.rename(tree)
        self.assertEqual([visit(row(c, a, d), settled)["coverage"], calls], [cover(d, incomplete=True), []])

        run("checkout", "-q", a[0])
        rewritten = put("rewritten")
        self.assertEqual(visit(row(rewritten, a, b, c, d, e), prior)["coverage"], cover(b, c, d, e, failed=b, incomplete=True))
        kept = copy.deepcopy([good, prior])
        with self.assertRaises(gitcall.Stopped):
            verification_service.visit(repo, good, prior, "turn", check=lambda *_: (_ for _ in ()).throw(gitcall.Stopped("x")))
        self.assertEqual([good, prior], kept)

    def test_inferred_suite_changes_pin_observer_and_repeat_digest(self):
        fx, repo = self.fx, self.fx["repo"]
        run = lambda *args: git(repo, *args, env=gitcall.STAMP)
        pair = lambda oid: [oid, run("rev-parse", f"{oid}^{{tree}}")]
        digest = verification_service._digest
        run("checkout", "-q", fx["tip"])
        (repo / "AGENTS.md").write_text("---\nusers: none\nhealth: none\n---\n")
        (repo / "test.sh").write_text("#!/bin/sh\ntest -f AGENTS.md\n")
        run("add", "."); run("commit", "-qm", "sh")
        first = pair(run("rev-parse", "HEAD"))
        (repo / "test.sh").write_text("#!/bin/bash\ntest -f AGENTS.md\n")
        run("add", "test.sh"); run("commit", "-qm", "bash")
        second = pair(run("rev-parse", "HEAD"))
        rules = run("rev-parse", f"{first[0]}:AGENTS.md")
        self.assertEqual(verification_service._binding(repo, first[0]), (first[1], rules, digest("sh test.sh")))
        self.assertEqual(verification_service._binding(repo, second[0]), (second[1], rules, digest("bash test.sh")))
        # Changing the inferred command with the same AGENTS.md blob invalidates the earlier digest.
        reply = lambda c, cmd: {"kind": "whole", "commit": c[0], "tree": c[1], "rules": rules,
                                "command_sha256": digest(cmd), "seconds": 1, "outcome": "pass"}
        obs, _ = verification_service.observe(repo, first[0], second[0], None, lambda *_: reply(second, "sh test.sh"))
        self.assertEqual(obs["outcome"], "unknown")
        obs, _ = verification_service.observe(repo, first[0], second[0], None, lambda *_: reply(second, "bash test.sh"))
        self.assertEqual((obs["outcome"], obs["command_sha256"]), ("pass", digest("bash test.sh")))
        # Same-tip rewind (_matches) accepts matching inferred digest and refuses a stale/wrong one.
        row = lambda tip, *pending: {"target": "origin/main", "tip": tip[0], "noticed": 1, "incomplete": True, "pending": [*pending]}
        prior = lambda tip, cmd: {"target": "origin/main", "tip": tip[0], "completed": True, "report": {
            "v": 1, "target": "origin/main", "commit": tip[0], "tree": tip[1], "command_sha256": digest(cmd),
            "seconds": 1, "outcome": "pass", "coverage": {"unanswered": [], "failed": None, "incomplete": False},
            "invoked": True, "passed": [tip]}}
        calls = []
        matched = verification_service.visit(repo, row(first, second), prior(first, "sh test.sh"), "turn",
                                             check=lambda *a: calls.append(a))
        self.assertEqual((calls, matched["command_sha256"], matched["coverage"]["unanswered"]),
                         ([], digest("sh test.sh"), [second]))
        self.assertIsNone(verification_service.visit(repo, row(first, second), prior(first, "bash test.sh"), "turn",
                                                     check=lambda *a: calls.append(a)))
        # Signal interruption during candidate discovery in _matches still defers.
        real_run = subprocess.run
        def kill_candidates(cmd, *a, **kw):
            if cmd[:3] == ["git", "ls-tree", "-z"] and "--" not in cmd:
                return subprocess.CompletedProcess(cmd, -9, b"", b"")
            return real_run(cmd, *a, **kw)
        with patch.object(subprocess, "run", kill_candidates), self.assertRaises(verification.Deferred):
            verification_service.visit(repo, row(first, second), prior(first, "sh test.sh"), "turn",
                                       check=lambda *a: calls.append(a))
        # Split-evidence comparisons remain restricted to split-capable commands.
        self.assertIsNone(verification_service.integrated(repo, first[0], second[0], "line", second[1], "seal"))

if __name__ == "__main__":
    unittest.main()
