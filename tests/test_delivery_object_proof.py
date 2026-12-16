"""Local Git object and parent-chain proof for candidate merge evidence."""

import hashlib, json, os, shlex, shutil, subprocess, sys, unittest, zlib
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import gitcall, local_objects


def git(repo, *args, env=None):
    clean = dict.fromkeys(k for k in os.environ if k.startswith("GIT_") and k != "GIT_DEFAULT_HASH")
    clean.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
    return gitcall.git(repo, *args, env=clean | (env or {}))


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
        if subprocess.run(["git", "init", "-q", f"--object-format={algorithm}", str(repo)],
                          capture_output=True).returncode:
            return None

        def commit(rel):
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{rel}\n")
            git(repo, "add", rel)
            git(repo, "commit", "-qm", rel, env=gitcall.STAMP)
            return git(repo, "rev-parse", "HEAD")

        base = commit("dir/base.py")
        git(repo, "checkout", "-qb", "side")
        side = commit("dir/side.py")
        git(repo, "checkout", "-q", "-")
        main1 = commit("dir/main.py")
        git(repo, "merge", "--no-ff", "-qm", "merge", "side", env=gitcall.STAMP)
        merged, tip = git(repo, "rev-parse", "HEAD"), commit("dir/tip.py")
        git(repo, "checkout", "-qb", "unrelated", base)
        other = commit("dir/other.py")
        git(repo, "tag", "-am", "t", "tip-tag", tip, env=gitcall.STAMP)
        rev = lambda spec: git(repo, "rev-parse", spec)
        return dict(repo=repo, base=base, side=side, main1=main1, merged=merged, tip=tip, other=other,
                    tag=rev("tip-tag"), tree=rev(f"{side}^{{tree}}"), subdir=rev(f"{side}:dir"),
                    blob=rev(f"{side}:dir/side.py"))

    def run_with_shim(self, body, fn):
        shim = self.root / "git"
        shim.write_text(body)
        shim.chmod(0o755)
        with patch.dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}"):
            return fn()

    def test_valid_ancestors_non_first_parent_unrelated_ids_and_algorithms(self):
        for algorithm, fx in (("sha1", self.fx), ("sha256", self.build_repo("repo-sha256", "sha256"))):
            if fx is None:
                continue
            repo, tip, side, main1 = fx["repo"], fx["tip"], fx["side"], fx["main1"]
            w = len(tip)
            absent, wrong_w = "f" * w, "a" * (64 if w == 40 else 40)
            with local_objects.reader(repo, algorithm) as (read, _):
                claims = {
                    tip: {fx["blob"]}, side: {fx["tree"], fx["subdir"], fx["blob"]}, main1: set(),
                    fx["other"]: {absent}, absent: {fx["blob"]}, fx["tag"]: {fx["blob"]}, fx["tree"]: set(),
                    "0" * w: set(), side.upper(): set(), side[:-1]: set(), wrong_w: set(),
                    fx["base"]: {"short"}, fx["merged"]: fx["blob"],
                }
                self.assertEqual(local_objects.proven(read, tip, claims), {tip, side, main1})
                self.assertEqual(local_objects.proven(read, tip, {side: {fx["blob"]}}), {side})
                for bad in (None, "", "0" * w, tip.upper(), tip[:-1], wrong_w, fx["tag"], fx["tree"], fx["blob"], absent):
                    self.assertEqual(local_objects.proven(read, bad, {side: set()}), set())
                for bad_claims in ({}, None):
                    self.assertEqual(local_objects.proven(read, tip, bad_claims), set())
                if algorithm == "sha256":
                    self.assertEqual(local_objects.proven(read, tip[:40], {tip[:40]: set()}), set())

    def test_corrupt_objects_missing_author_duplicate_tree_and_warnings_decline(self):
        repo, tip, side, blob = (self.fx[k] for k in ("repo", "tip", "side", "blob"))
        self.assertEqual(prove(repo, tip, {side: {"a" * 40}}), set())
        raw_b = bytes.fromhex(blob)
        for bad_tree in (b"100644 f\0" + raw_b + b"100644 f\0" + raw_b, b"100664 f\0" + raw_b):
            self.assertEqual(prove(repo, tip, {side: {write_loose(repo, "tree", bad_tree)}}), set())
        c_raw = lambda parent, author, ts: (
            f"tree {self.fx['tree']}\nparent {parent}\n{author}committer a <a@b> {ts} +0000\n\nm\n").encode()
        no_author = write_loose(repo, "commit", c_raw(side, "", 1000000001))
        tip_bad = write_loose(repo, "commit", c_raw(no_author, "author a <a@b> 1000000002 +0000\n", 1000000002))
        self.assertEqual(prove(repo, tip_bad, {side: {blob}}), set())
        wrong_id = hashlib.sha1(b"blob 3\0foo").hexdigest()
        write_loose(repo, "blob", b"bar", force=wrong_id)
        self.assertEqual(prove(repo, tip, {side: {wrong_id}}), set())
        write_loose(repo, "commit", c_raw(self.fx["other"], "author a <a@b> 1000000003 +0000\n", 1000000003),
                    force=self.fx["merged"])
        self.assertEqual(prove(repo, tip, {self.fx["other"]: set()}), set())
        # Repairing a damaged commit before pack-objects still cannot admit the forged parent edge.
        tip_path = repo / ".git/objects" / tip[:2] / tip[2:]
        restored = tip_path.with_suffix(".restored")
        restored.write_bytes(tip_path.read_bytes())
        write_loose(repo, "commit", c_raw(self.fx["other"], "author a <a@b> 1000000004 +0000\n", 1000000004),
                    force=tip)
        real_run = subprocess.run

        def restore_before_pack(argv, *args, **kwargs):
            if "pack-objects" in argv and restored.exists():
                restored.replace(tip_path)
            return real_run(argv, *args, **kwargs)

        with patch.object(subprocess, "run", restore_before_pack):
            self.assertEqual(prove(repo, tip, {self.fx["other"]: set()}), set())

    def test_isolation_process_count_and_no_lazy_fetch(self):
        repo, tip, side, other, blob = (self.fx[k] for k in ("repo", "tip", "side", "other", "blob"))
        git(repo, "config", "uploadpack.allowFilter", "true")
        partial = self.root / "partial"
        git(self.root, "clone", "-q", "--no-checkout", "--filter=blob:none", repo.as_uri(), str(partial))
        (repo / ".git/info/grafts").write_text(f"{tip} {other}\n")
        git(repo, "replace", "--graft", tip, other, env=gitcall.STAMP)
        with patch.dict(os.environ, GIT_GRAFT_FILE=str(repo / ".git/info/grafts")):
            self.assertEqual(prove(repo, tip, {other: set(), side: {blob}}), {side})
        trace = self.root / "trace"
        body = (f"#!/bin/sh\nunset GIT_NO_LAZY_FETCH\nexport GIT_TRACE2_EVENT={shlex.quote(str(trace))}\n"
                f'exec {shlex.quote(shutil.which("git"))} "$@"\n')
        snap = lambda: {p: p.read_bytes() for p in (partial / ".git/objects").rglob("*") if p.is_file()}
        before = snap()
        self.assertEqual(self.run_with_shim(body, lambda: prove(partial, tip, {side: {blob}})), set())
        self.assertEqual(snap(), before)
        trace.write_text("")
        claims = {self.fx[k]: set() for k in ("tip", "merged", "main1", "side", "base")}
        self.assertEqual(self.run_with_shim(body, lambda: prove(partial, tip, claims)), set(claims))
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        self.assertEqual([e["name"] for e in events if e["event"] == "cmd_name"],
                         ["rev-list", "pack-objects", "index-pack", "rev-list"])
        self.assertFalse(any("fetch" in e["argv"] for e in events if e["event"] == "child_start"))
        git(repo, "commit-graph", "write", "--reachable")
        (repo / ".git/objects" / tip[:2] / tip[2:]).unlink()
        self.assertEqual(prove(repo, tip, {side: {blob}}), set())

    def test_early_stop_short_output_warnings_and_unsupported_git(self):
        repo, tip, side, base, blob = (self.fx[k] for k in ("repo", "tip", "side", "base", "blob"))
        real_git, drained = shutil.which("git"), self.root / "drained"
        py_shim = lambda cond, code: (f"#!{sys.executable}\nimport os, signal, sys\nif {cond}:\n{code}\n"
                                      f"os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])\n")
        walk_cond = "'rev-list' in sys.argv and '--stdin' not in sys.argv"
        flood = (f"    w = sys.stdout.buffer.write\n"
                 f"    w(b'{tip} {self.fx['merged']}\\n{self.fx['merged']} {self.fx['main1']} {side}\\n"
                 f"{side} {base}\\n'); sys.stdout.buffer.flush()\n"
                 f"    for _ in range(200): w(b'{base} {base}\\n' * 1000)\n"
                 f"    open({str(drained)!r}, 'w').write('all'); raise SystemExit(0)")
        self.assertEqual(self.run_with_shim(py_shim(walk_cond, flood),
                                            lambda: prove(repo, tip, {side: {blob}})), {side})
        self.assertFalse(drained.exists())
        # Premature signal death before read and newline-aligned short output never claim success.
        real_popen = subprocess.Popen
        for case, claims in (("SIGTERM", {self.fx["merged"]: set()}), ("SIGPIPE", {self.fx["merged"]: set()}),
                             ("short", {self.fx["merged"]: set(), base: set()})):
            with self.subTest(case=case):
                lines = f"{tip} {self.fx['merged']}\n{self.fx['merged']} {self.fx['main1']} {side}\n"
                die = (f"    sig = signal.{case}; signal.signal(sig, signal.SIG_DFL); os.kill(os.getpid(), sig)"
                       if case != "short" else "    raise SystemExit(0)")
                code = f"    sys.stdout.write({lines!r}); sys.stdout.flush()\n{die}"

                def exited_first(argv, *args, **kwargs):
                    proc = real_popen(argv, *args, **kwargs)
                    if "rev-list" in argv:
                        proc.wait(timeout=10)
                    return proc

                with patch.object(subprocess, "Popen", exited_first):
                    self.assertEqual(self.run_with_shim(py_shim(walk_cond, code),
                                                        lambda: prove(repo, tip, claims)), set())
        for cond, out, err, rc in (
            (walk_cond, f"{tip} {side}", "", 0),
            (walk_cond, f"{tip} {side}\n{side}\n", "warning: old\n", 0),
            ("'pack-objects' in sys.argv", "", "", 0),
            ("'pack-objects' in sys.argv", "1" * 40 + "\n", "", 0),
            ("'pack-objects' in sys.argv", "", "unknown option\n", 129),
            ("'index-pack' in sys.argv", "", "warning: fsck\n", 0),
            ("'index-pack' in sys.argv", "unexpected\n", "", 0),
            ("'index-pack' in sys.argv", "", "unknown option\n", 129),
            ("'--stdin' in sys.argv", "", "warning: recheck\n", 0),
        ):
            with self.subTest(cond=cond, out=out, err=err, rc=rc):
                code = f"    sys.stdout.write({out!r}); sys.stderr.write({err!r}); raise SystemExit({rc})"
                self.assertEqual(self.run_with_shim(py_shim(cond, code),
                                                    lambda: prove(repo, tip, {side: {blob}})), set())


if __name__ == "__main__":
    unittest.main()
