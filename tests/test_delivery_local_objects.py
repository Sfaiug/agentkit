"""Costly-file evidence can borrow objects, never fetch them."""

from contextlib import ExitStack, contextmanager
import hashlib, itertools, json
import os
from pathlib import Path
import shlex, shutil, stat, subprocess, tempfile, tracemalloc, unittest
from types import SimpleNamespace
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import (config, delivery_latency, gate, gitcall, landing_history, record, suite_entry,
                      verification_checkout as vc, verification_coverage, verification_delta,
                      verification_history as vh, verification_inputs,
                      verification_patterns, verification_result, verification_service as vs, verification_worker as vw,
                      worker)
from agentkit.suite_maintenance import expensive


def git(repo, *args, env=None):
    # A caller's URL rewrites must never take a fixture clone off this machine.
    clean = dict.fromkeys(k for k in os.environ if k.startswith("GIT_") and k != "GIT_DEFAULT_HASH")
    clean.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
    return gitcall.git(repo, *args, env=clean | (env or {}))


class LocalObjects(Sandbox):
    def setUp(self):
        super().setUp()
        self.source = self.root / "source"
        git(self.root, "init", "-q", str(self.source))
        (self.source / "dir").mkdir()
        (self.source / "dir/test").touch()
        (self.source / "[case]").write_bytes(b"case")
        git(self.source, "add", ".")
        git(self.source, "commit", "-qm", "base", env=gitcall.STAMP)
        self.tree = git(self.source, "rev-parse", "HEAD^{tree}")
        self.row = ("[case]", git(self.source, "rev-parse", "HEAD:[case]"), 2)
        self.report = {"[case]": 2}, {}, 2, 1

    def test_linked_checkout_borrows_through_the_common_stores_alternate(self):
        shared = self.root / "shared:store"
        linked = self.root / os.fsdecode("linked\u00a0".encode())
        git(self.root, "clone", "-q", "--shared", str(self.source), str(shared))
        git(shared, "worktree", "add", "-q", "--detach", str(linked))
        alias = self.root / "alias"
        alias.symlink_to(linked)
        self.assertEqual(expensive(alias, self.tree, self.report), [self.row])
        head, = (shared / ".git/worktrees").glob("*/HEAD")
        head.unlink()
        self.assertIsNone(expensive(alias, self.tree, self.report))

    def test_trailing_space_in_a_git_pointer_names_a_different_store(self):
        other = self.root / "other"
        store = self.source / ".git "
        git(self.root, "init", "-q", "--separate-git-dir", str(store), str(other))
        (other / "[case]").touch()
        git(other, "add", ".")
        tree = git(other, "write-tree")
        row = ("[case]", git(other, "rev-parse", f"{tree}:[case]"), 2)
        self.assertIsNone(expensive(other, self.tree, self.report))
        self.assertEqual(expensive(other, tree, self.report), [row])
        (self.source / ".git/commondir").write_bytes(os.fsencode(store) + b"\n")
        self.assertEqual(expensive(self.source, tree, self.report), [row])

    def test_git_pointers_traverse_each_directory_before_dot_dot(self):
        other = self.root / "other"
        git(self.root, "init", "-q", str(other))
        (other / "link").symlink_to(self.source / "dir")
        for checkout, name, prefix in ((self.root, ".git", b"gitdir: "), (other, ".git/commondir", b"")):
            for path, expected in ((other / "link/../.git", [self.row]),
                                   (self.source / "missing/../.git", None),
                                   (self.source / "[case]/../.git", None)):
                with self.subTest(pointer=name, path=path):
                    (checkout / name).write_bytes(prefix + os.fsencode(path) + b"\n")
                    self.assertEqual(expensive(checkout, self.tree, self.report), expected)

    def test_checkout_needs_its_head_even_when_the_objects_remain(self):
        git(self.source, "read-tree", "--empty")
        empty = git(self.source, "write-tree")

        def evidence():
            return [expensive(self.source, tree, self.report) for tree in (self.tree, empty)]

        head = self.source / ".git/HEAD"
        head.unlink()
        self.assertEqual(evidence(), [None, None])
        head.symlink_to("refs/heads/unborn")
        self.assertEqual(evidence(), [[self.row], []])
        head.unlink()
        head.touch()
        self.assertEqual(evidence(), [None, None])

    def test_inherited_repository_and_config_cannot_supply_or_hide_evidence(self):
        empty = self.root / "empty"
        git(self.root, "init", "-q", str(empty))
        for checkout, other, expected in ((empty, self.source, None), (self.source, empty, [self.row])):
            directory = str(other / ".git")
            objects = str(other / ".git/objects")
            for override in (dict(GIT_DIR=directory, GIT_COMMON_DIR=directory, GIT_WORK_TREE=str(other)),
                             dict(GIT_OBJECT_DIRECTORY=objects),
                             dict(GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)):
                with self.subTest(override=override), patch.dict(os.environ, override):
                    self.assertEqual(expensive(checkout, self.tree, self.report), expected)

        bad = self.root / ".gitconfig"
        bad.write_text('[url "https://example.invalid/"]\n insteadOf = file:///\n')
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(bad), GIT_ALLOW_PROTOCOL="file"):
            partial = self.partial(1)
        bad.write_text("[invalid\n")
        with patch.dict(os.environ, GIT_CONFIG_SYSTEM=str(bad), GIT_CONFIG_GLOBAL=str(bad),
                        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.abbrev", GIT_CONFIG_VALUE_0="bad",
                        GIT_CONFIG_PARAMETERS="invalid", GIT_LITERAL_PATHSPECS="1"):
            self.assertEqual(expensive(self.source, self.tree, self.report), [self.row])
            report = {"dir": 3, "[case]": 2}, {}, 5, 1
            self.assertEqual(expensive(partial, self.tree, report), [self.row])

    def test_missing_or_ambiguous_store_cannot_borrow_from_another_checkout(self):
        # Splitting this checkout's store at the newline would expose the source's objects.
        ambiguous = self.source / ".git/objects\nextra"
        git(self.root, "init", "-q", str(ambiguous))
        for checkout in (None, "", self.source / "dir", self.source / "missing", ambiguous):
            self.assertIsNone(expensive(checkout, self.tree, self.report))
        (self.source / ".git/objects").rename(self.root / "gone")
        self.assertIsNone(expensive(self.source, self.tree, self.report))
        (self.source / ".git/objects").symlink_to(self.root / "gone")
        self.assertEqual(expensive(self.source, self.tree, self.report), [self.row])

    def partial(self, depth):
        repo = self.root / f"partial-{depth}"
        git(self.source, "config", "uploadpack.allowFilter", "true")
        git(self.root, "clone", "-q", "--no-checkout", f"--filter=tree:{depth}",
            self.source.as_uri(), str(repo))
        return repo

    def test_missing_objects_never_launch_fetch_even_on_old_git(self):
        trace = self.root / "trace"
        shim = self.root / "git"
        shim.write_text("#!/bin/sh\nunset GIT_NO_LAZY_FETCH\n"
                        f"export GIT_TRACE2_EVENT={shlex.quote(str(trace))}\n"
                        f'exec {shlex.quote(shutil.which("git"))} "$@"\n')
        shim.chmod(0o755)
        empty, root_only = self.partial(0), self.partial(1)
        for repo, name, expected in ((empty, "dir", None), (root_only, "dir", [self.row]),
                                     (root_only, "dir/test", None)):
            with self.subTest(repo=repo.name, name=name):
                objects = repo / ".git/objects"

                def snapshot():
                    return {p: p.read_bytes() for p in objects.rglob("*") if p.is_file()}

                before = snapshot()
                trace.write_text("")
                with patch.dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}"):
                    result = expensive(repo, self.tree, ({name: 3, "[case]": 2}, {}, 5, 1))
                events = list(map(json.loads, trace.read_text().splitlines()))
                commands = [e["name"] for e in events if e["event"] == "cmd_name"]
                self.assertIn("diff-tree", commands)
                children = [e["argv"] for e in events if e["event"] == "child_start"]
                self.assertFalse(any("fetch" in args for args in children), children)
                self.assertEqual(snapshot(), before)
                self.assertEqual(result, expected)
                if name == "dir/test":
                    self.assertIn("ls-tree", commands)

    def test_verification_checkout_supports_both_formats_and_strict_inputs(self):
        sha256 = self.root / "sha256"
        git(self.root, "init", "-q", "--object-format=sha256", "--separate-git-dir", str(self.root / "sha256.git"), str(sha256))
        (sha256 / "[case]").write_bytes(b"case"); git(sha256, "add", "."); git(sha256, "commit", "-qm", "base", env=gitcall.STAMP)
        for alg, repo in (("sha1", self.source), ("sha256", sha256)):
            oid = git(repo, "rev-parse", "HEAD")
            (repo / "[case]").write_bytes(b"later"); git(repo, "commit", "-qam", "later", env=gitcall.STAMP)
            git(repo, "tag", "-am", "t", "ann", oid, env=gitcall.STAMP)
            before_cfg = git(repo, "config", "--local", "--list")
            with vc.opened(repo, oid, "origin/release/v1") as wd:
                self.assertTrue(wd and wd.resolve().is_relative_to(config.TMP.resolve()) and (wd / ".git").is_dir() and not (wd / ".git/hooks").exists())
                self.assertEqual(((wd / "[case]").read_bytes(), git(wd, "rev-parse", "--show-object-format"),
                                  git(wd, "symbolic-ref", "refs/remotes/origin/HEAD"), git(wd, "rev-parse", "HEAD", "origin/HEAD", "refs/remotes/origin/release/v1").splitlines(),
                                  git(wd, "remote"), git(wd, "for-each-ref", "refs/heads"), git(wd, "status", "--porcelain"), gitcall.repository_ids(wd, strict=True)),
                                 (b"case", alg, "refs/remotes/origin/release/v1", [oid] * 3, "", "", "", gitcall.repository_ids(repo, strict=True)))
            self.assertEqual((wd.exists(), git(repo, "config", "--local", "--list"), (repo / "[case]").read_bytes()), (False, before_cfg, b"later"))
            for bad in (git(repo, "rev-parse", "ann"), git(repo, "rev-parse", f"{oid}^{{tree}}"),
                        git(repo, "rev-parse", f"{oid}:[case]"), oid.upper(), oid[:-1], "0" * len(oid), "a" * (64 if alg == "sha1" else 40)):
                with vc.opened(repo, bad, "origin/release") as wd:
                    self.assertIsNone(wd)
        (self.root / "sha256.git/objects/info/alternates").write_text(f"{(self.source / '.git/objects').resolve()}\n")
        head1 = git(self.source, "rev-parse", "HEAD")
        for args in ((sha256, head1, "origin/release"),
                     *((self.source, head1, t) for t in (None, "", "main", "upstream/main", "refs/remotes/origin/main", "origin/",
                       "origin/HEAD", "origin/HEAD/sub", "origin/-bad", "origin/a..b", "origin/a.lock")),
                     *((r, head1, "origin/release") for r in (None, "", self.source / "dir", self.source / "missing"))):
            with vc.opened(*args) as wd:
                self.assertIsNone(wd)
        linked, alias, chain = self.root / "linked", self.root / "alias", self.source
        for i in range(6):
            git(self.root, "clone", "-q", "--shared", str(chain), str(nxt := self.root / f"sh-{i}")); chain = nxt
        (chain / "[case]").write_bytes(b"rel"); git(chain, "rm", "-q", "dir/test"); git(chain, "commit", "-qam", "rel", env=gitcall.STAMP); rel = git(chain, "rev-parse", "HEAD")
        git(chain, "checkout", "-q", "--detach", head1)
        with vc.opened(chain, rel, "origin/release") as wd:
            self.assertTrue(wd and (wd / "[case]").read_bytes() == b"rel" and gitcall.repository_ids(wd, strict=True) == gitcall.repository_ids(chain, strict=True))
        git(self.source, "worktree", "add", "-q", "--detach", str(linked)); alias.symlink_to(linked)
        git(self.source, "config", "ak.repository", "a" * 12); git(self.source, "config", "ak.suiteRepository", "b" * 12)
        with vc.opened(alias, head1, "origin/main") as wd:
            self.assertEqual(gitcall.repository_ids(wd, strict=True), ("a" * 12, "b" * 12))
        (self.source / ".git/worktrees/linked/HEAD").unlink()
        (self.source / "eol.txt").write_bytes(b"line\r\n"); git(self.source, "add", "eol.txt"); git(self.source, "commit", "-qm", "crlf", env=gitcall.STAMP)
        (self.source / ".gitattributes").write_text("*.txt text eol=lf\n"); git(self.source, "add", ".gitattributes"); git(self.source, "commit", "-qm", "attrs", env=gitcall.STAMP)
        for repo, cid in ((alias, head1), (self.source, git(self.source, "rev-parse", "HEAD"))):
            with vc.opened(repo, cid, "origin/release") as wd:
                self.assertEqual((wd, list(config.TMP.iterdir())), (None, []))

    def test_verification_checkout_ignores_ambient_settings_and_hooks(self):
        oid = git(self.source, "rev-parse", "HEAD")
        (self.source / "[case]").write_bytes(b"later"); git(self.source, "commit", "-qam", "later", env=gitcall.STAMP)
        git(self.source, "replace", oid, git(self.source, "rev-parse", "HEAD"))
        expected, hook_hit, hooks, tpl = gitcall.repository_ids(self.source, strict=True)[0], self.root / "hook-hit", self.root / "hooks", self.root / "tpl"
        for d in (hooks, tpl / "hooks", self.source / ".git/hooks"):
            d.mkdir(parents=True, exist_ok=True)
            (h := d / "post-checkout").write_text(f"#!/bin/sh\necho ran > {shlex.quote(str(hook_hit))}\n"); h.chmod(0o755)
        seen_log, shim, other, bad, xdg = self.root / "seen", self.root / "git", self.root / "other", self.root / ".gitconfig", self.root / "xdg"
        shim.write_text(f'#!/bin/sh\nprintf "%s|%s\\n" "$TMPDIR" "$GIT_ATTR_NOSYSTEM" >> {shlex.quote(str(seen_log))}\n'
                        f'exec {shlex.quote(shutil.which("git"))} "$@"\n'); shim.chmod(0o755)
        git(self.root, "init", "-q", str(other)); (xdg / "git").mkdir(parents=True)
        for text in (f"[core]\n\thooksPath = {hooks}\n", "[invalid\n"):
            bad.write_text(text); (xdg / "git/config").write_text(text); seen_log.write_text("")
            env = dict(PATH=f"{self.root}:{os.environ['PATH']}", XDG_CONFIG_HOME=str(xdg), TMPDIR=str(self.source),
                       TEMP=str(self.source), TMP=str(self.source), GIT_ATTR_NOSYSTEM="0", GIT_DIR=str(other / ".git"),
                       GIT_COMMON_DIR=str(other / ".git"), GIT_WORK_TREE=str(other), GIT_OBJECT_DIRECTORY=str(other / ".git/objects"),
                       GIT_ALTERNATE_OBJECT_DIRECTORIES=str(other / ".git/objects"), GIT_CONFIG_GLOBAL=str(bad),
                       GIT_CONFIG_SYSTEM=str(bad), GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.abbrev",
                       GIT_CONFIG_VALUE_0="bad", GIT_CONFIG_PARAMETERS="invalid", GIT_LITERAL_PATHSPECS="1",
                       GIT_DEFAULT_HASH="sha256", GIT_TEMPLATE_DIR=str(tpl))
            with patch.dict(os.environ, env), patch.object(tempfile, "tempdir", None), vc.opened(self.source, oid, "origin/release") as wd:
                rows = [line.split("|") for line in seen_log.read_text().splitlines()]
                self.assertTrue(wd and tempfile.tempdir is None and (wd / "[case]").read_bytes() == b"case")
                self.assertEqual(git(wd, "config", "--local", "--get", "ak.repository"), expected)
            self.assertTrue(rows and all(Path(p).resolve().is_relative_to(config.TMP.resolve()) and a == "1" for p, a in rows))
        self.assertFalse(hook_hit.exists())

    def test_verification_checkout_declines_unavailable_objects_and_cleans_up(self):
        oid, trace, shim, truncated = git(self.source, "rev-parse", "HEAD"), self.root / "trace", self.root / "git", self.root / "truncated"
        shim.write_text(f"#!/bin/sh\nunset GIT_NO_LAZY_FETCH\nexport GIT_TRACE2_EVENT={shlex.quote(str(trace))}\n"
                        f'exec {shlex.quote(shutil.which("git"))} "$@"\n'); shim.chmod(0o755)
        git(self.root, "clone", "-q", str(self.source), str(truncated))
        for k, v in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin"), ("remote.origin.promisor", "true")):
            git(truncated, "config", k, v)
        (head_obj := truncated / ".git/objects" / oid[:2] / oid[2:]).unlink(); head_obj.write_bytes(b"truncated")
        for partial in (self.partial(0), self.partial(1), truncated):
            snap = lambda d=partial / ".git/objects": {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
            before = snap(); trace.write_text("")
            with patch.dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}"), vc.opened(partial, oid, "origin/release") as wd:
                self.assertEqual((wd, list(config.TMP.iterdir())), (None, []))
            self.assertFalse(any("fetch" in e["argv"] for e in map(json.loads, trace.read_text().splitlines()) if e["event"] == "child_start"))
            self.assertEqual(snap(), before)
        missing_tmp, ambiguous = self.root / "no-tmp", self.source / ".git/objects\nextra"
        with patch.object(config, "TMP", missing_tmp), vc.opened(self.source, oid, "origin/release") as wd:
            self.assertTrue(wd is None and not missing_tmp.exists())
        git(self.root, "init", "-q", str(ambiguous)); (ambiguous / "a").write_text("own"); git(ambiguous, "add", "."); git(ambiguous, "commit", "-qm", "own", env=gitcall.STAMP)
        with vc.opened(ambiguous, oid, "origin/release") as no_wd, vc.opened(ambiguous, git(ambiguous, "rev-parse", "HEAD"), "origin/release") as own_wd:
            self.assertTrue(no_wd is None and own_wd and (own_wd / "a").read_text() == "own")
        for exc_type in (RuntimeError, ValueError, record.StopRequested, gitcall.Stopped):
            with self.assertRaises(exc_type), vc.opened(self.source, oid, "origin/release") as wd:
                node = wd
                for _ in range(1100 if exc_type is ValueError else 1):
                    (node := node / "d").mkdir()
                node.chmod(0o500); raise exc_type("boom")
            self.assertEqual(list(config.TMP.iterdir()), [])
        real = gitcall.run_capped
        stop = lambda cmd, *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 1)) if "checkout" in cmd else real(cmd, *a, **kw)
        with patch.object(gitcall, "run_capped", stop), self.assertRaises(gitcall.Stopped), vc.opened(self.source, oid, "origin/release"):
            pass
        self.assertEqual(list(config.TMP.iterdir()), [])

    def test_packing_view_holds_only_pinned_objects_and_rules(self):
        rules = self.source / "AGENTS.md"

        def version(raw):
            rules.unlink(missing_ok=True)
            rules.symlink_to(raw) if isinstance(raw, str) else rules.write_bytes(raw)
            git(self.source, "add", "."); git(self.source, "commit", "-qm", "rule", "--allow-empty", env=gitcall.STAMP)
            return git(self.source, "rev-parse", "HEAD")

        raw, target = b"---\r\ntests: check\r\n---\r\n", "origin/release/v1"
        # A conversion only a checkout makes: the rules stay the commit's exact bytes.
        (self.source / ".gitattributes").write_text("AGENTS.md ident\n")
        raw += b"$Id$\r\n"
        bare, base, tip = git(self.source, "rev-parse", "HEAD"), version(raw), version(raw)
        same_tests, linked = version(raw + b"policy\n"), version("[case]")
        rules.unlink(); rules.write_bytes(b"dirty")
        before = git(self.source, "show-ref"), git(self.source, "status", "--porcelain")
        for commit, start in ((tip, base), (tip, tip)):
            with vc.packing(self.source, commit, target, start) as wd:
                self.assertEqual({p.name: p.is_file() and p.read_bytes() for p in wd.iterdir()}, {".git": False, "AGENTS.md": raw})
                self.assertEqual(((wd / ".git/HEAD").read_text(), git(wd, "rev-parse", "origin/HEAD"),
                                  git(wd, "symbolic-ref", "refs/remotes/origin/HEAD"), (wd / ".git/index").exists(),
                                  gitcall.repository_ids(wd, strict=True)),
                                 (f"{commit}\n", start, f"refs/remotes/{target}", False, gitcall.repository_ids(self.source, strict=True)))
            self.assertFalse(wd.exists())
        for commit, start in ((tip, same_tests), (same_tests, tip), (tip, linked), (linked, tip), (linked, linked), (bare, bare),
                              (tip, bare), (tip, None), (tip, "HEAD"), (tip, "f" * 40), (tip, git(self.source, "rev-parse", f"{tip}^{{tree}}"))):
            with self.subTest(commit=commit, base=start), vc.packing(self.source, commit, target, start) as wd:
                self.assertEqual((wd, list(config.TMP.iterdir())), (None, []))
        self.assertEqual((git(self.source, "show-ref"), git(self.source, "status", "--porcelain")), before)
        for where, name in ((vc, "_git"), (vc.verification_history, "subject")):
            with patch.object(where, name, side_effect=gitcall.Stopped("stop")), self.assertRaises(gitcall.Stopped), \
                    vc.packing(self.source, tip, target, base):
                pass
        with self.assertRaisesRegex(ValueError, "boom"), vc.packing(self.source, tip, target, base):
            raise ValueError("boom")
        # The source checkout replaced while its rules are read is refused.
        real = vc.verification_history.subject

        def replacing(checkout, oid):
            git(self.source, "checkout", "-qf", "--detach", base if oid == tip else tip)
            return real(checkout, oid)
        with patch.object(vc.verification_history, "subject", replacing), vc.packing(self.source, tip, target, base) as wd:
            self.assertIsNone(wd)
        self.assertEqual(list(config.TMP.iterdir()), [])

    def test_a_plain_suite_runs_without_a_share_even_when_the_caller_has_one(self):
        env = {**gate.suite_env(), "AK_HEAVY_TURN": "1", "AK_SHARD": "2/3"}
        # A script may leave a failing test to a different share whenever the variable is set.
        (self.source / "test.sh").write_text('#!/bin/sh\n[ -n "${AK_SHARD+x}" ] || test -f ok\n')
        for line in ("tests: sh test.sh\n", ""):
            (self.source / "AGENTS.md").write_text(f"---\n{line}users: none\n---\n")
            for want in ("fail", "pass"):
                flag = self.source / "ok"
                if want == "pass":
                    flag.touch()
                else:
                    flag.unlink(missing_ok=True)
                git(self.source, "add", "-A")
                git(self.source, "commit", "-qm", "plain suite", env=gitcall.STAMP)
                head = git(self.source, "rev-parse", "HEAD")
                self.assertEqual(vw.check(self.source, head, "origin/main", env)["outcome"], want)
        self.assertEqual(env["AK_SHARD"], "2/3")

    def _rule(self, command):
        (self.source / "AGENTS.md").write_text(f"---\ntests: {command}\n---\n")
        git(self.source, "add", "AGENTS.md"); git(self.source, "commit", "-qm", "rule", env=gitcall.STAMP)
        return git(self.source, "rev-parse", "HEAD")

    def test_verification_worker_runs_the_pinned_rule_once_offline_in_a_private_checkout(self):
        version = self._rule
        (start := self.root / "start").write_text("exit 3\n")
        inherited = {**gate.suite_env(), "AK_HEAVY_TURN": "1", "AK_SHARD": "2/3", "AK_ONLY": str(start),
                     "AK_TIMES": str(start), "AK_RAN": str(start), "BASH_ENV": str(start), "ENV": str(start),
                     "CDPATH": "/", "GIT_DIR": str(self.source / ".git"), "GIT_ALLOW_PROTOCOL": ""}
        # The real checkout is never written, the share is the whole suite under a held turn, Git
        # clones only locally, and the network holds only loopback.
        boxed = (f"touch {shlex.quote(str(self.source))}/x; test -z \"$AK_ONLY$AK_TIMES$AK_RAN$CDPATH$GIT_DIR\" && test"
                 ' "$AK_SHARD $AK_HEAVY_TURN $GIT_OPTIONAL_LOCKS $GIT_ALLOW_PROTOCOL" = "1/1 1 0 file" && git clone -q "file://$PWD" c'
                 " && test \"$(sed 1,2d /proc/net/dev | cut -d: -f1 | tr -d ' ')\" = lo")
        # Tests the suite lists with Git: none passes, and none is listed where Git fails quietly.
        listed = "git ls-tree -rz --name-only {} -- dir | xargs -0 -r -n 1 grep -qx expected"
        (self.source / "HEAD").touch(); git(self.source, "add", "HEAD")    # a file named as a revision
        slow, long = version("sleep 30"), version("true #" + "x" * 40 * os.sysconf("SC_PAGE_SIZE"))
        (fixture := self.root / "fixture").write_bytes(b"x" * (1 << 20))    # past any pipe's buffer
        # A reader stopping Git short (SIGPIPE) may have left tests unlisted: a named failure stands.
        cut = f"git cat-file blob {git(self.source, 'hash-object', '-w', str(fixture))} | head -c 1 >/dev/null"
        cases = [(self.source, version(command), want) for command, want in (
            (boxed, "pass"), ('echo t >"$AK_FAILED"; exit 1', "fail"), ('echo t >"$AK_FAILED"', "unknown"),
            ('echo t >"$AK_FLAKY"', "unknown"), ('echo t >"$AK_NOT_THERE"', "unknown"),
            (f"exit {gate.SUITE_BUSY}", "unknown"), ("chmod +x dir/test", "unknown"),
            (listed.format("HEAD~99"), "unknown"), ('printf { >>"$GIT_TRACE2_EVENT"', "unknown"),
            ('coproc git cat-file --batch-check; echo HEAD >&"${COPROC[1]}"; read -r <&"${COPROC[0]}"; kill -9 $!',
             "unknown"),    # a Git process killed after it answered, before its end
            (f'{cut}; echo t >"$AK_FAILED"; exit 1', "fail"), (cut, "unknown"), (f"{cut}; exit 1", "unknown"),
            (listed.format("HEAD"), "fail"), ("exit 1", "fail"))]
        # The box hides a store under /tmp, so Git there lists no test. A failure naming none is no
        # verdict where Git in the box reads no whole history, as in a partial or shallow clone; a
        # named one is, there too.
        transient = tempfile.TemporaryDirectory(dir="/tmp"); self.addCleanup(transient.cleanup)
        moved, shallow, lean = Path(transient.name) / "acme", self.root / "shallow", self.root / "lean"
        git(self.root, "clone", "-q", "--no-local", str(self.source), str(moved))
        named, failing = version('echo t >"$AK_FAILED"; exit 1'), cases[-1][1]
        git(self.source, "config", "uploadpack.allowFilter", "true")
        git(self.root, "clone", "-q", "--filter=blob:none", self.source.as_uri(), str(lean))
        git(lean, "cat-file", "blob", f"{failing}:AGENTS.md")    # fetched now, as the box fetches none
        head = version("test -f dir/test")
        git(self.root, "clone", "-q", "--depth", "2", self.source.as_uri(), str(shallow))
        cases += [(moved, cases[-2][1], "unknown"), (lean, failing, "unknown"), (lean, named, "fail"),
                  (shallow, named, "fail"), (shallow, head, "pass")]
        (self.source / "AGENTS.md").write_text("---\ntests: false\n---\n")
        late = SimpleNamespace(monotonic=itertools.count(0, 10**6).__next__)
        # The rule the checkout borrows breaks once it opened: Git in the box finds it, unreadable.
        rule = self.source / ".git/objects" / (blob := git(self.source, "rev-parse", f"{named}:AGENTS.md"))[:2] / blob[2:]

        def breaking(root, freeze=vw.verification_inputs.freeze):
            guard = freeze(root)
            rule.chmod(0o600); rule.write_bytes(b"broken\n")
            return guard
        with patch.object(worker, "boxed", wraps=worker.boxed) as runs:
            got = [vw.check(repo, oid, "origin/main", inherited)["outcome"] for repo, oid, _ in cases]
            with patch.object(delivery_latency, "TARGETS", (1,)):
                got.append(vw.check(self.source, slow, "origin/main", inherited)["outcome"])
            # A named failure needs no time left; Git's trace must be written, and within its size.
            for name, value, oid in (("time", late, named), ("time", late, failing), ("TRACE", ".git/none/trace", head),
                                     ("TRACE_BYTES", 1, head), ("verification_inputs", SimpleNamespace(freeze=breaking), named)):
                with patch.object(vw, name, value):
                    got.append(vw.check(self.source, oid, "origin/main", inherited)["outcome"])
        self.assertEqual((got, [run.kwargs["stdin"] for run in runs.call_args_list if run.args[0][0] == "bash"]),
                         ([want for *_, want in cases] + ["unknown", "fail"] + ["unknown"] * 4,
                          [subprocess.DEVNULL] * (len(cases) + 6)))
        # No verdict without a rule, a target, bwrap, a command one argument holds or a box its HOME allows.
        base, nowhere = git(self.source, "rev-list", "--max-parents=0", "HEAD", "--"), {**inherited, "PATH": "/nowhere"}
        declined = [vw.check(self.source, oid, target, env) for oid, target, env in (
            (base, "origin/main", inherited), (head, "main", inherited), (head, "origin/main", nowhere),
            (long, "origin/main", inherited))]
        (closed := self.root / ".ssh").mkdir(mode=0); self.addCleanup(closed.chmod, 0o700)
        self.assertEqual(declined + [vw.check(self.source, head, "origin/main", inherited), list(config.TMP.iterdir()),
                                     (self.source / "x").exists(), git(self.source, "status", "--porcelain")],
                         [None] * 5 + [[], False, "M AGENTS.md"])

    def test_whole_limit_pays_for_lookup_checkout_and_both_box_launches(self):
        env = {**gate.suite_env(), "AK_HEAVY_TURN": "1", "AK_SHARD": "2/3"}

        good = self._rule('test -z "$AK_SHARD"')
        bad = self._rule("false")
        named = self._rule('echo dir/test > "$AK_FAILED"; exit 1')
        with patch.object(vh, "subject", side_effect=AssertionError("unexpected lookup")):
            for limit in (True, False, 0, -1, "3", float("nan"), float("inf"), 10**4500, max(delivery_latency.TARGETS) + 1):
                self.assertIsNone(vw.check(self.source, good, "origin/main", env, limit=limit))

        clock = SimpleNamespace(monotonic=lambda: clock.now)

        def charge(call, seconds):
            def timed(*args, **kw):
                clock.now += seconds
                return call(*args, **kw)
            return timed

        def sample(oid, limit, launches):
            clock.now = 100
            with (patch.object(vw, "time", clock), patch.object(vh, "subject", charge(vh.subject, 1)),
                  patch.object(vc, "opened", charge(vc.opened, 2)), patch.object(worker, "boxed", charge(worker.boxed, 3)),
                  patch.object(worker, "limited", wraps=charge(worker.limited, 4)) as ran,
                  patch.object(vw, "_measured", charge(vw._measured, 1))):
                result = vw.check(self.source, oid, "origin/main", env, unsharded=True, limit=limit)
            self.assertEqual([run.args[1] for run in ran.call_args_list], launches)
            self.assertEqual((env["AK_SHARD"], list(config.TMP.iterdir())), ("2/3", []))
            return result

        # Lookup and checkout cost 3, then each box takes 3 to prepare and 4 to run.
        for limit in (1, 3, 6):
            self.assertIsNone(sample(good, limit, []))
        for limit in (10, 11):
            result = sample(good, limit, [limit - 6])
            self.assertFalse(result and result["outcome"] == "pass")
        self.assertEqual(sample(good, 11.5, [5.5])["outcome"], "pass")
        self.assertEqual(sample(named, 10, [4])["outcome"], "fail")
        self.assertIsNone(sample(bad, 13, [7]))
        result = sample(bad, 30, [24, 17])
        self.assertEqual((result["outcome"], result["seconds"]), ("fail", 7))

    def test_selected_reports_count_every_nonblank_name_or_decline_the_file(self):
        fd = os.open(self.source, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        with patch.object(verification_patterns, "MAX_TESTS", 2):
            for name, count in (("ak-ran", 2), ("ak-failed", 256), ("ak-flaky", 256), ("ak-not-there", 256)):
                path = self.source / name
                path.write_bytes(b"test\n" * count + b" \t\n")
                self.assertEqual(vw._names(fd, name), ["test"] * count)
                with path.open("ab") as file:
                    file.write(b"test")
                self.assertIsNone(vw._names(fd, name))

    def test_selected_report_limits_count_raw_bytes_even_across_blank_lines(self):
        fd = os.open(self.source, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        path = self.source / "ak-ran"
        blank = (" " * 5 + "\u2003" * 7).encode()
        with patch.object(landing_history, "_TEST_BYTES", 4):
            path.write_bytes(" α \r\n".encode() + blank + b"\nfoo\r")
            self.assertEqual(vw._names(fd, path.name), [" α ", "foo\r"])
            for line in ("αβ ".encode(), b"abcd\r", blank + b"x", blank + b"\xe2", b" " * 5 + b"\xe2\n"):
                path.write_bytes(b"ok\n" + line)
                self.assertIsNone(vw._names(fd, path.name))
            path.write_bytes(b"ok\r\n" + blank)
            info = path.stat()
            with patch.object(vw, "TRACE_BYTES", info.st_size):
                self.assertEqual(vw._names(fd, path.name), ["ok"])
                with path.open("ab") as file:
                    file.write(b" ")
                with patch.object(os, "fstat", return_value=info):    # grew after stat
                    self.assertIsNone(vw._names(fd, path.name))

    def test_helper_reports_get_the_verdict_of_the_same_local_files(self):
        fd = os.open(self.source, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        only, ran, case = ["a é"], "a é\r\n \t\na é::one\n".encode(), "a é::one".encode()

        def judged(*reports, code=0, killed=False):
            reports += (b"",) * (4 - len(reports))
            for (_, name), raw in zip(vw.REPORTS, reports):
                (self.source / name).write_bytes(raw)
            local = verification_result.selected(only, *(vw._names(fd, name) for _, name in vw.REPORTS), code, killed)
            self.assertEqual(vw.selected_reports(only, reports, code, killed), local)
            return local and local["outcome"]

        self.assertEqual([judged(ran), judged(ran, case, code=1)], ["pass", "fail"])
        for reports, ending in (((case,), {}), ((ran, case), {}), ((ran, b"", case), {}), ((ran, b"", b"", case), {}),
                                ((ran,), dict(code=gate.SUITE_BUSY)), ((ran,), dict(killed=True))):
            self.assertEqual(judged(*reports, **ending), "unknown", (reports, ending))
        for raw in (case + b"\n" + case, b"\xff", b"\0", b" \n\0\n", b"one\rtwo", "one\u2028two".encode(),
                    b"x" * (landing_history._TEST_BYTES + 1), b"\n".join(b"%d" % n for n in range(257))):
            for at in range(4):
                fields = [ran, b"", b"", b""]
                fields[at] += raw
                # Only the ran report may name more than 256 tests; those outside the request are unknown.
                self.assertEqual(judged(*fields, code=1), "unknown" if not at and raw[-3:] == b"256" else None, (at, raw[:20]))
        with patch.object(verification_patterns, "MAX_TESTS", 1):
            self.assertIsNone(judged(ran))

        with patch.object(verification_delta, "LIMIT", len(ran)):
            self.assertEqual(judged(ran), "pass")
            for at in range(4):
                fields = [ran, b"", b"", b""]
                fields[at] = fields[at].ljust(len(ran) + 1, b"\n")
                self.assertIsNone(vw.selected_reports(only, tuple(fields), 0, False), at)
        for reports in (None, (ran,) * 3, (ran,) * 5, (None,) * 4, (ran.decode(), "", "", ""), [ran, b"", b"", b""]):
            self.assertIsNone(vw.selected_reports(only, reports, 0, False), reports)
        for request in (None, [], only * 2, [case.decode()]):
            self.assertIsNone(vw.selected_reports(request, (ran, b"", b"", b""), 0, False), request)

    def test_verification_worker_selected_runs_pinned_selection_with_isolated_guards(self):
        version = self._rule
        sha = lambda text: hashlib.sha256(text.encode()).hexdigest()
        files = ["dir/test", "[case]"]
        (start := self.root / "start").write_text("exit 3\n")
        inherited = {**gate.suite_env(), "AK_HEAVY_TURN": "1", "AK_SHARD": "2/3", "AK_ONLY": str(start),
                     "AK_TIMES": str(start), "AK_RAN": str(start), "AK_FAILED": str(start),
                     "AK_FLAKY": str(start), "AK_NOT_THERE": str(start), "BASH_ENV": str(start),
                     "ENV": str(start), "CDPATH": "/", "GIT_DIR": str(self.source / ".git"),
                     "GIT_ALLOW_PROTOCOL": ""}
        prefix = (f'touch {shlex.quote(str(self.source))}/x 2>/dev/null; '
                  f'test -z "$AK_TIMES$CDPATH$GIT_DIR" && test "$AK_ONLY" != {shlex.quote(str(start))}'
                  f' && test "$AK_RAN" != {shlex.quote(str(start))}'
                  ' && test "$AK_SHARD $AK_HEAVY_TURN $GIT_ALLOW_PROTOCOL" = "1/1 1 file"'
                  ' && test "$(cat "$AK_ONLY")" = "$(printf \'dir/test\\n[case]\\n\')"'
                  " && test \"$(sed 1,2d /proc/net/dev | cut -d: -f1 | tr -d ' ')\" = lo || exit 127; ")
        run_all = prefix + 'cat "$AK_ONLY" > "$AK_RAN"'
        ok = version(run_all)
        bad = version(run_all + '; echo dir/test::case | tee -a "$AK_RAN" > "$AK_FAILED"; exit 1')
        (fixture := self.root / "fixture").write_bytes(b"x" * (1 << 20))
        cut = f"git cat-file blob {git(self.source, 'hash-object', '-w', str(fixture))} | head -c 1 >/dev/null"
        unknowns = [version(cmd) for cmd in (
            prefix + 'echo dir/test > "$AK_RAN"',
            prefix + "true",
            prefix + 'printf "dir/test::case\\n[case]\\n" > "$AK_RAN"',
            run_all + '; echo other/test >> "$AK_RAN"',
            run_all + '; echo other/test >> "$AK_RAN"; echo dir/test > "$AK_FAILED"; exit 1',
            run_all + '; echo dir/test > "$AK_FAILED"',
            run_all + "; exit 1",
            run_all + '; echo dir/test::miss > "$AK_FAILED"; exit 1',
            run_all + '; echo dir/test > "$AK_FLAKY"',
            run_all + '; echo dir/test > "$AK_NOT_THERE"',
            run_all + "; echo x > dir/test",
            run_all + '; echo x > dir/test; echo dir/test > "$AK_FAILED"; exit 1',
            run_all + "; git ls-tree HEAD~99 >/dev/null 2>&1; true",
            run_all + f"; {cut}")]
        slow = version(prefix + "sleep 30")
        flood = version(run_all + '; seq -f "dir/test::%g" 1 257 | tee -a "$AK_RAN" > "$AK_FAILED"; exit 1')
        # CRLF and blank separator lines match gate.check_suite_pieces; non-LF separators,
        # duplicates, bad UTF-8 and symlinks are never split, deduplicated or silently cleared.
        formatted = [
            (version(prefix + 'printf "dir/test\\r\\n[case]\\r\\n" > "$AK_RAN"'), "pass", 2, []),
            (version(prefix + 'printf "dir/test\\n \\f\\n[case]\\n\\302\\240\\r\\n" > "$AK_RAN"; printf "dir/test\\r\\n" > "$AK_FAILED"; exit 1'),
             "fail", 2, [sha("dir/test")])]
        bad_reports = [version(cmd) for cmd in (
            prefix + "python3 -c 'import os; open(os.environ[\"AK_RAN\"],\"wb\").write(\"dir/test\\u2028[case]\\n\".encode())'",
            prefix + "python3 -c 'import os; open(os.environ[\"AK_RAN\"],\"wb\").write(b\"dir/test\\r[case]\\n\")'",
            prefix + "python3 -c 'import os; b=\"dir/test\\u2028[case]\\n\".encode(); open(os.environ[\"AK_RAN\"],\"wb\").write(b); open(os.environ[\"AK_FAILED\"],\"wb\").write(b)'; exit 1",
            prefix + "python3 -c 'import os; open(os.environ[\"AK_RAN\"],\"wb\").write(b\"dir/test\\n[case]::\\xff\\n\")'",
            run_all + '; echo dir/test >> "$AK_RAN"',
            run_all + '; printf "dir/test\\ndir/test\\n" > "$AK_FAILED"; exit 1',
            run_all + '; ln -sf /dev/null "$AK_FAILED"')]
        whole, wrong_var = version("true"), version("FOO_AK_SHARD=1 true")

        passed = vw.selected(self.source, ok, "origin/main", inherited, files)
        self.assertEqual(
            {k: passed[k] for k in ("kind", "outcome", "reported", "asked", "labels", "flaky", "absent",
                                    "commit", "rules", "tree", "command_sha256")},
            {"kind": "selected", "outcome": "pass", "reported": 2, "asked": sorted(map(sha, files)),
             "labels": [], "flaky": [], "absent": [], "commit": ok,
             "rules": git(self.source, "rev-parse", f"{ok}:AGENTS.md"),
             "tree": git(self.source, "rev-parse", f"{ok}^{{tree}}"),
             "command_sha256": sha(json.dumps([run_all], separators=(",", ":")))})
        self.assertTrue(isinstance(passed["seconds"], float) and passed["seconds"] >= 0)
        self.assertTrue({"box_cpu_seconds", "peak_mb"} <= passed.keys())

        failed = vw.selected(self.source, bad, "origin/main", inherited, files)
        self.assertEqual((failed["kind"], failed["outcome"], failed["reported"], failed["labels"]),
                         ("selected", "fail", 3, [sha("dir/test::case")]))
        # Selected results are never accepted as whole observations or paid coverage.
        for oid, reply in ((ok, passed), (bad, failed)):
            obs, cov = vs.observe(self.source, None, oid, None, lambda *_, r=reply: r)
            self.assertEqual((obs["outcome"], obs["unanswered"], cov["unanswered"]),
                             ("unknown", [[oid, reply["tree"]]], [[oid, reply["tree"]]]))

        for oid in unknowns:
            got = vw.selected(self.source, oid, "origin/main", inherited, files)
            self.assertEqual((got["kind"], got["outcome"]), ("selected", "unknown"), oid)
        with patch.object(delivery_latency, "TARGETS", (1,)):
            self.assertEqual(vw.selected(self.source, slow, "origin/main", inherited, files)["outcome"], "unknown")
        for oid, want, reported, labels in formatted:
            got = vw.selected(self.source, oid, "origin/main", inherited, files)
            self.assertEqual((got["kind"], got["outcome"], got["reported"], got["labels"]),
                             ("selected", want, reported, labels), oid)
        for oid in (flood, *bad_reports):
            self.assertIsNone(vw.selected(self.source, oid, "origin/main", inherited, files), oid)

        # Invalid requests and non-split suites are declined before opening a checkout or box.
        bad_only = ([], None, ("dir/test",), ["dir/test", "dir/test"], ["dir/test::case"], ["./dir/test"],
                    ["dir/test\n"], [f"f{i}" for i in range(verification_patterns.MAX_OUTPUT + 1)])
        with patch.object(vc, "opened", wraps=vc.opened) as opened, patch.object(worker, "boxed", wraps=worker.boxed) as runs:
            declined = [vw.selected(self.source, ok, "origin/main", inherited, req) for req in bad_only]
            declined += [vw.selected(self.source, oid, "origin/main", inherited, files) for oid in (whole, wrong_var)]
        self.assertEqual((declined, opened.call_count, runs.call_count), ([None] * (len(bad_only) + 2), 0, 0))
        self.assertEqual(vw.check(self.source, whole, "origin/main", inherited)["kind"], "whole")
        with patch.object(worker, "boxed", side_effect=gitcall.Stopped("stop")), self.assertRaises(gitcall.Stopped):
            vw.selected(self.source, ok, "origin/main", inherited, files)
        self.assertEqual((list(config.TMP.iterdir()), (self.source / "x").exists()), ([], False))

    def test_verification_worker_all_reported_runs_whole_split_suite_against_expected_files(self):
        version = self._rule
        sha = lambda text: hashlib.sha256(text.encode()).hexdigest()
        files = ["dir/test", "[case]"]
        inherited = {**gate.suite_env(), "AK_SHARD": "2/3", "AK_ONLY": "wrong", "AK_TIMES": "wrong"}
        prefix = 'test "$AK_SHARD" = 1/1 && test -z "$AK_ONLY$AK_TIMES" || exit 127; '
        both = prefix + 'printf "dir/test\\n[case]\\n" > "$AK_RAN"'
        ok = version(both)
        bad = version(both + '; echo dir/test::case | tee -a "$AK_RAN" > "$AK_FAILED"; exit 1')
        missing = version(prefix + 'echo dir/test > "$AK_RAN"')
        extra = version(both + '; echo other >> "$AK_RAN"')
        flaky = version(both + '; echo dir/test > "$AK_FLAKY"')
        whole = version("true")

        passed = vw.all_reported(self.source, ok, "origin/main", inherited, files)
        self.assertEqual(
            {k: passed[k] for k in ("kind", "outcome", "reported", "asked", "labels", "flaky", "absent",
                                    "commit", "rules", "tree", "command_sha256")},
            {"kind": "whole", "outcome": "pass", "reported": 2, "asked": sorted(map(sha, files)),
             "labels": [], "flaky": [], "absent": [], "commit": ok,
             "rules": git(self.source, "rev-parse", f"{ok}:AGENTS.md"),
             "tree": git(self.source, "rev-parse", f"{ok}^{{tree}}"),
             "command_sha256": sha(json.dumps([both], separators=(",", ":")))})
        self.assertTrue(isinstance(passed["seconds"], float) and {"box_cpu_seconds", "peak_mb"} <= passed.keys())

        failed = vw.all_reported(self.source, bad, "origin/main", inherited, files)
        self.assertEqual((failed["kind"], failed["outcome"], failed["reported"], failed["labels"]),
                         ("whole", "fail", 3, [sha("dir/test::case")]))
        for oid in (missing, extra, flaky):
            got = vw.all_reported(self.source, oid, "origin/main", inherited, files)
            self.assertEqual((got["kind"], got["outcome"]), ("whole", "unknown"), oid)

        bad_expected = ([], None, ["a", "a"], ["a::x"], ["../b"], ["b"] * (verification_patterns.MAX_OUTPUT + 1))
        with patch.object(vc, "opened", wraps=vc.opened) as opened:
            declined = [vw.all_reported(self.source, ok, "origin/main", inherited, req) for req in bad_expected]
            declined.append(vw.all_reported(self.source, whole, "origin/main", inherited, files))
        self.assertEqual((declined, opened.call_count), ([None] * (len(bad_expected) + 1), 0))
        self.assertEqual((files, inherited["AK_ONLY"], inherited["AK_SHARD"], list(config.TMP.iterdir())),
                         (["dir/test", "[case]"], "wrong", "2/3", []))

    def test_verification_worker_piece_runs_one_pinned_share_on_frozen_times(self):
        version = self._rule
        sha = lambda text: hashlib.sha256(text.encode()).hexdigest()
        times = json.dumps({"dir/tést": 2, "[case]": 3}, ensure_ascii=False) + "\r\n"
        (self.source / "times").write_bytes(times.encode()); git(self.source, "add", "times")
        (start := self.root / "start").write_text("exit 3\n")
        inherited = {**gate.suite_env(), "AK_HEAVY_TURN": "1", "AK_SHARD": "9/9", "GIT_DIR": str(self.source / ".git"),
                     **dict.fromkeys(("AK_ONLY", "AK_TIMES", "AK_RAN", "AK_FAILED", "AK_FLAKY", "AK_NOT_THERE",
                                      "BASH_ENV", "ENV"), str(start))}
        # Replacing the times and restoring them on exit, as a suite refreshing its cache does,
        # changes nothing the share reads.
        own = (f'touch {shlex.quote(str(self.source))}/x 2>/dev/null; test -z "$AK_ONLY$GIT_DIR"'
               ' && test -n "$AK_SHARD" && test "$AK_HEAVY_TURN" = 1 || exit 127; if mv "$AK_TIMES" "$AK_TIMES.old" 2>/dev/null; then'
               ' trap \'mv -f "$AK_TIMES.old" "$AK_TIMES"\' EXIT; fi; (chmod +w "$AK_TIMES"; echo "{}" > "$AK_TIMES") 2>/dev/null; ')
        same = own + 'cmp "$AK_TIMES" times || exit 127; '
        split = version(same + 'case "$AK_SHARD" in '
                        '1/2) printf "[case]\\r\\n \\f\\ndir/test\\r\\n" > "$AK_RAN";; '
                        '2/2) printf "dir/test\\ndir/test::case\\n" > "$AK_RAN"; '
                        'echo dir/test::case > "$AK_FAILED"; exit 1;; *) exit 127;; esac')
        empty = version(own + 'test ! -s "$AK_TIMES" && echo dir/test > "$AK_RAN"')
        one = same + 'test "$AK_SHARD" = 1/2 && echo dir/test > "$AK_RAN"'
        (fixture := self.root / "fixture").write_bytes(b"x" * (1 << 20))
        cut = f"git cat-file blob {git(self.source, 'hash-object', '-w', str(fixture))} | head -c 1 >/dev/null"
        flaky, absent, *unknowns = [version(command) for command in (
            one + '; echo dir/test > "$AK_FLAKY"',
            one + '; echo dir/test > "$AK_NOT_THERE"',
            same + "true",
            one + '; echo dir/test > "$AK_FAILED"',
            one + "; exit 1",
            one + '; printf "dir/test\\nother\\n" > "$AK_FAILED"; exit 1',
            one + f'; echo dir/test > "$AK_FAILED"; exit {gate.SUITE_BUSY}',
            one + '; echo dir/test | tee "$AK_FLAKY" > "$AK_FAILED"; exit 1',
            one + "; echo x > dir/test",
            one + '; echo x > dir/test; echo dir/test > "$AK_FAILED"; exit 1',
            one + "; git ls-tree HEAD~99 >/dev/null 2>&1; true",
            one + '; rm -f "$GIT_TRACE2_EVENT"',
            one + f"; {cut}")]
        bad_reports = [version(command) for command in (
            one + '; echo dir/test >> "$AK_RAN"',
            one + '; echo dir/test | tee -a "$AK_RAN" > "$AK_FAILED"; exit 1',
            one + '; printf "dir/test\\ndir/test\\n" > "$AK_FAILED"; exit 1',
            one + '; printf "a\\342\\200\\250b\\n" >> "$AK_RAN"',
            one + '; printf "a\\rb\\n" >> "$AK_RAN"',
            one + '; printf "a\\000b\\n" >> "$AK_RAN"',
            one + '; printf "a\\377\\n" >> "$AK_RAN"',
            one + '; ln -sf /dev/null "$AK_FAILED"',
            one + '; seq 257 | tee -a "$AK_RAN" > "$AK_FAILED"; exit 1',
            one + f'; seq {verification_patterns.MAX_TESTS} >> "$AK_RAN"')]
        slow, whole, wrong_var = version(one + "; sleep 30"), version("true"), version("FOO_AK_SHARD=1 true")
        (self.source / "times").write_text("different")

        def piece(oid, index=1, total=2, text=times, limit=40):
            return vw.piece(self.source, oid, "origin/main", inherited, index, total, text, limit)

        passed, failed, blank = piece(split), piece(split, 2), piece(empty, text="")
        command = git(self.source, "show", f"{split}:AGENTS.md").splitlines()[1].removeprefix("tests: ")
        used = {key: passed.pop(key) for key in ("seconds", "box_cpu_seconds", "peak_mb")}
        self.assertIsInstance(used["seconds"], float)
        self.assertEqual(passed, {
            "kind": "piece", "share": "1/2", "times_sha256": sha(times), "outcome": "pass",
            "ran": sorted(map(sha, ("dir/test", "[case]"))), "labels": [], "flaky": [], "absent": [],
            "commit": split, "rules": git(self.source, "rev-parse", f"{split}:AGENTS.md"),
            "tree": git(self.source, "rev-parse", f"{split}^{{tree}}"),
            "command_sha256": sha(json.dumps([command], separators=(",", ":")))})
        self.assertEqual([failed[key] for key in ("kind", "share", "outcome", "ran", "labels")],
                         ["piece", "2/2", "fail", sorted(map(sha, ("dir/test", "dir/test::case"))), [sha("dir/test::case")]])
        self.assertEqual((blank["outcome"], blank["times_sha256"]), ("pass", sha("")))
        # A share is never accepted as a whole observation or paid coverage.
        for reply in (passed, failed):
            obs, cov = vs.observe(self.source, None, split, None, lambda *_, r=reply: r)
            self.assertEqual((obs["outcome"], obs["unanswered"], cov["unanswered"]),
                             ("unknown", [[split, reply["tree"]]], [[split, reply["tree"]]]))

        for oid, want in ((flaky, ([sha("dir/test")], [])), (absent, ([], [sha("dir/test")]))):
            got = piece(oid)
            self.assertEqual((got["outcome"], got["flaky"], got["absent"]), ("unknown", *want))
        for oid in unknowns:
            self.assertEqual(piece(oid)["outcome"], "unknown", git(self.source, "show", f"{oid}:AGENTS.md"))
        for oid in bad_reports:
            self.assertIsNone(piece(oid), git(self.source, "show", f"{oid}:AGENTS.md"))

        # A share's own limit can pass the whole and selected budget, which stays; silence and a
        # stop end it as they end those.
        ceiling = 3600 * record.CEILING_HOURS
        with patch.object(delivery_latency, "TARGETS", (1,)), patch.object(worker, "boxed", wraps=worker.boxed) as runs:
            self.assertEqual(piece(split, limit=ceiling)["outcome"], "pass")
            vw.check(self.source, whole, "origin/main", inherited)
            vw.selected(self.source, empty, "origin/main", inherited, ["dir/test"])
        self.assertEqual([run.args[1] for run in runs.call_args_list], [ceiling, 1, 1])
        self.assertEqual(piece(slow, limit=1)["outcome"], "unknown")
        with patch.object(record, "SILENCE_MINUTES", 1 / 60):
            self.assertEqual(piece(slow)["outcome"], "unknown")
        with patch.object(worker, "boxed", side_effect=gitcall.Stopped("stop")), self.assertRaises(gitcall.Stopped):
            piece(split)

        # Invalid requests and non-split suites are declined before opening a checkout or box.
        bad = [dict(index=index) for index in (True, False, 0, -1, 3, 1.0, "1", None)]
        bad += [dict(total=total) for total in (True, 1, 0, 2.0, verification_result.PIECES + 1)]
        bad += [dict(text=text) for text in (None, b"{}", "\ud800", "é" * (verification_delta.LIMIT // 2 + 1))]
        bad += [dict(limit=limit) for limit in (True, 0, -1, float("nan"), float("inf"), 10**400, ceiling + 1, "40", None)]
        with patch.object(vc, "opened", wraps=vc.opened) as opened, patch.object(worker, "boxed", wraps=worker.boxed) as runs:
            declined = [piece(split, **request) for request in bad] + [piece(whole), piece(wrong_var)]
        self.assertEqual((declined, opened.call_count, runs.call_count), ([None] * (len(bad) + 2), 0, 0))
        # Oversized text is declined without a copy of it, which could exhaust a capped worker.
        huge = "x" * (4 * verification_delta.LIMIT)
        tracemalloc.start(); self.addCleanup(tracemalloc.stop)
        self.assertIsNone(piece(split, text=huge))
        self.assertLess(tracemalloc.get_traced_memory()[1], verification_delta.LIMIT)
        self.assertEqual((list(config.TMP.iterdir()), (self.source / "x").exists()), ([], False))

    def test_compare_partition_credits_only_a_split_naming_what_an_unsplit_run_names(self):
        (wrong := self.root / "wrong").write_text("exit 7\n")
        env = {**gate.suite_env(), "AK_HEAVY_TURN": "1", "AK_SHARD": "1/1",
               **dict.fromkeys(("AK_ONLY", "AK_TIMES", "AK_RAN", "AK_FAILED", "BASH_ENV"), str(wrong))}
        held, times = dict(env), '{"test_fee": 2, "test_tax": 1}\r\n'
        (self.source / "times").write_bytes(times.encode())
        both, fee, tax = (f'printf "%s\\n" {names} > "$AK_RAN"' for names in ("test_fee test_tax", "test_fee", "test_tax"))

        def version(whole=both, one=fee, two=tax, then="true"):
            rule = (f'cmp "$AK_TIMES" times && test -z "$AK_ONLY" && test "$AK_HEAVY_TURN" = 1 || exit 127; '
                    f'case "${{AK_SHARD-unset}}" in unset) {whole};; 1/2) {one};; 2/2) {two};; *) exit 127;; esac; {then}')
            (self.source / "AGENTS.md").write_text(f"---\ntests: {rule}\n---\n")
            git(self.source, "add", "AGENTS.md", "times")
            git(self.source, "commit", "-qm", "rule", env=gitcall.STAMP)
            return git(self.source, "rev-parse", "HEAD")

        def compare(oid, total=2, text=times, limit=120, observe=None):
            with patch.object(worker, "boxed", wraps=worker.boxed) as runs:
                result = vw.compare_partition(self.source, oid, "origin/main", env, total, text, limit, observe=observe)
            self.assertEqual((env, list(config.TMP.iterdir())), (held, []))
            self.assertTrue(all(run.kwargs["offline"] for run in runs.call_args_list))
            return result, [run.kwargs["env"].get("AK_SHARD") for run in runs.call_args_list], runs

        observed = []

        def mutate(attempt):
            observed.append(attempt["share"])
            attempt["labels"].append("changed")
            attempt.clear()

        good = version()
        result, shares, runs = compare(good, observe=mutate)
        self.assertEqual(shares, [None, "1/2", "2/2"])
        self.assertEqual(observed, shares)
        self.assertEqual({key: result[key] for key in ("kind", "outcome", "reported", "labels")},
                         {"kind": "split", "outcome": "pass", "reported": 2, "labels": []})
        self.assertEqual(result.keys(), {"kind", "outcome", "reported", "labels", "summed_seconds", "box_cpu_seconds"})
        limits = [run.args[1] for run in runs.call_args_list]
        self.assertTrue(120 > limits[0] > limits[1] > limits[2] > 0, limits)
        self.assertEqual(len({run.kwargs["cwd"] for run in runs.call_args_list}), 3)

        reference = dict(share=None, outcome="pass", reported=2, labels=[])
        first = dict(share="1/2", outcome="pass", reported=1, labels=[])
        failed = [hashlib.sha256(b"test_tax").hexdigest()]
        fail = '; echo test_tax > "$AK_FAILED"; exit 1'
        for change, expected in (
                (dict(whole=both + fail), [dict(share=None, outcome="fail", reported=2, labels=failed)]),
                (dict(two=tax + fail), [reference, first, dict(share="2/2", outcome="fail", reported=1, labels=failed)]),
                (dict(two=fee), [reference, first, dict(share="2/2", outcome="pass", reported=1, labels=[])]),
                (dict(one="true"), [reference, dict(share="1/2", outcome="unknown", reported=0, labels=[])]),
                (dict(whole=f'{both}; echo test_tax >> "$AK_RAN"'),
                 [dict(share=None, outcome="unknown", reported=None, labels=[])])):
            with self.subTest(change):
                trace = []
                result, shares, _ = compare(version(**change), observe=trace.append)
                self.assertEqual((result, shares, trace), (None, [item["share"] for item in expected], expected))

        # Each ends at the first run after which no later one could make the split match.
        for change, boxes in (
                (dict(two="echo test_other > \"$AK_RAN\""), 3), (dict(two="true"), 3), (dict(two=f"{tax}; exit 1"), 3),
                (dict(whole='printf "%s\\n" test_fee test_tax test_price > "$AK_RAN"'), 3),
                (dict(one=both), 2), (dict(one="echo test_other > \"$AK_RAN\""), 2),
                (dict(whole="true"), 1), (dict(whole=fee), 1), (dict(whole=f"{both}; exit 1"), 1),
                (dict(then='echo test_tax > "$AK_FLAKY"'), 1), (dict(then='echo test_tax > "$AK_NOT_THERE"'), 1),
                (dict(then='echo test_tax > "$AK_FAILED"'), 1), (dict(then="echo x > dir/test"), 1)):
            with self.subTest(change):
                result, shares, _ = compare(version(**change))
                self.assertEqual((result, shares), (None, [None, "1/2", "2/2"][:boxes]))

        # The one budget also pays for checkouts, and what ends with it spent is no answer.
        now = [0]
        clock = SimpleNamespace(monotonic=lambda: now[0])
        opened, boxed = vc.opened, worker.boxed

        def slow_checkout(*args):
            now[0] += 10
            return opened(*args)

        def slow_box(*args, **kw):
            answer = boxed(*args, **kw)
            now[0] += 20    # only then, as the box's real watchdog gets what is left
            return answer

        for limit, want in ((91, [81, 51, 21]), (90, [80, 50, 20]), (70, [60, 30]), (10, [])):
            now[0] = 0
            with (self.subTest(limit=limit), patch.object(vw, "time", clock), patch.object(vc, "opened", slow_checkout),
                  patch.object(worker, "boxed", slow_box)):
                result, _, runs = compare(good, limit=limit)
            self.assertEqual(([run.args[1] for run in runs.call_args_list], result is not None), (want, limit == 91))

        # Whichever step spends the budget is the last one started, a run's own or the comparison's.
        steps, spend = [], None

        def step(name, call):
            def timed(*args, **kw):
                steps.append(name)
                answer = call(*args, **kw)
                if name == spend:
                    now[0] = 60
                return step("guard", answer) if name == "freeze" else answer
            return timed

        def stepped():
            now[0] = 0
            steps.clear()
            with ExitStack() as stack:
                stack.enter_context(patch.object(vw, "time", clock))
                for where, name in ((vw, "_times_sha256"), (vh, "subject"), (vc, "opened"), (verification_inputs, "freeze"),
                                    (worker.box, "command"), (worker, "limited"), (vw, "_names"), (vw, "_cut"),
                                    (vw, "_piece"), (verification_coverage, "partition")):
                    stack.enter_context(patch.object(where, name, step(name, getattr(where, name))))
                return compare(good, limit=60)[0], list(steps)

        result, every = stepped()
        self.assertTrue(result)
        self.assertEqual(len(set(every)), 11)
        for spend in dict.fromkeys(every):
            with self.subTest(spend=spend):
                self.assertEqual(stepped(), (None, every[:every.index(spend) + 1]))

        # The box itself gives the second run a variable the first lacked, as it does once Go has a
        # cache, or another value of it.
        command = worker.box.command
        for first in ({}, {"GOCACHE": "/cold"}):
            given = iter((first,))

            @contextmanager
            def warming(*args, **kw):
                with command(*args, **kw) as (cmd, inside, spawn):
                    inside = {key: value for key, value in inside.items() if key != "GOCACHE"}
                    yield cmd, {**inside, **next(given, {"GOCACHE": "/warm"})}, spawn

            with (self.subTest(first=first), patch.object(worker.box, "command", warming),
                  patch.object(worker, "limited", wraps=worker.limited) as launches):
                self.assertEqual(compare(good)[:2], (None, [None, "1/2"]))
                self.assertEqual(launches.call_count, 1)

        bad = [dict(total=total) for total in (True, 1, 2.0, verification_result.PIECES + 1)]
        bad += [dict(text=text) for text in (None, b"{}", "\ud800")]
        bad += [dict(limit=limit) for limit in (True, 0, -1, float("nan"), float("inf"), max(delivery_latency.TARGETS) + 1, None)]
        for request in bad:
            self.assertEqual(compare(good, **request)[:2], (None, []), request)

        def stop_share(*args, **kw):
            if "AK_SHARD" in kw["env"]:
                raise gitcall.Stopped("stop")
            return boxed(*args, **kw)

        trace = []
        with patch.object(worker, "boxed", stop_share), self.assertRaises(gitcall.Stopped):
            compare(good, observe=trace.append)
        self.assertEqual(trace, [reference])

    def test_verification_worker_shows_a_worktree_view_without_creating_a_host_worktree(self):
        private_wt, linked_wt, missing = self.root / "private-wt", self.root / "linked-wt", self.root / "missing"
        private_wt.mkdir(); private_wt.chmod(0o700)
        (other := private_wt / "other").mkdir(); (other / "keep").write_text("old")
        linked_wt.symlink_to(private_wt)
        root = str(private_wt.resolve())

        def version(command):
            (self.source / "AGENTS.md").write_text(f"---\ntests: {command}\n---\n")
            git(self.source, "add", "AGENTS.md"); git(self.source, "commit", "-qm", "view", env=gitcall.STAMP)
            return git(self.source, "rev-parse", "HEAD")

        check_view = (
            f'set -e; : "$AK_SHARD"; test "$(pwd -P)" = "$PWD"; '
            f'test "$(dirname "$PWD")" = {shlex.quote(root)}; '
            'test "$(ls -A "$(dirname "$PWD")")" = "$(basename "$PWD")"; '
            'if touch "$(dirname "$PWD")/nope" 2>/dev/null; then exit 9; fi; '
        )
        ok = version(check_view + 'if test -n "$AK_ONLY"; then cat "$AK_ONLY" > "$AK_RAN"; '
                     'elif test -n "$AK_TIMES"; then test "$(cat "$AK_TIMES")" = "{}" && echo dir/test > "$AK_RAN"; fi')
        unnamed_fail = version(check_view + "exit 1")
        slot = {**gate.suite_env(), "AK_HEAVY_TURN": "1"}
        real = worker.boxed

        for wt in (private_wt, linked_wt):
            seen = []

            def guard(cmd, *args, **kw):
                self.assertEqual((os.listdir(private_wt), (other / "keep").read_text()), (["other"], "old"))
                self.assertTrue(Path(kw["cwd"]).resolve().is_relative_to(config.TMP.resolve()))
                self.assertTrue(kw["offline"] and kw["worktree_view"])
                seen.append(cmd)
                return real(cmd, *args, **kw)

            with self.subTest(wt=wt.name), patch.object(config, "WT", wt), patch.object(worker, "boxed", guard):
                self.assertEqual(vw.check(self.source, ok, "origin/main", slot)["outcome"], "pass")
                self.assertEqual(vw.check(self.source, unnamed_fail, "origin/main", slot)["outcome"], "fail")
                self.assertEqual(vw.selected(self.source, ok, "origin/main", slot, ["dir/test"])["outcome"], "pass")
                self.assertEqual(vw.piece(self.source, ok, "origin/main", slot, 1, 2, "{}", 40)["outcome"], "pass")
            self.assertIn(vw.HISTORY, seen)
            self.assertEqual((os.listdir(private_wt), (other / "keep").read_text(),
                              stat.S_IMODE(private_wt.stat().st_mode), list(config.TMP.iterdir())),
                             (["other"], "old", 0o700, []))

        with patch.object(config, "WT", missing):
            self.assertEqual((vw.check(self.source, ok, "origin/main", slot),
                              vw.selected(self.source, ok, "origin/main", slot, ["dir/test"]),
                              vw.piece(self.source, ok, "origin/main", slot, 1, 2, "{}", 40),
                              missing.exists(), list(config.TMP.iterdir())),
                             (None, None, None, False, []))

        # A missing root on the post-failure Git observation also abstains without fallback.
        def vanish_on_history(cmd, *args, **kw):
            if cmd == vw.HISTORY:
                with patch.object(config, "WT", missing):
                    return real(cmd, *args, **kw)
            return real(cmd, *args, **kw)

        with patch.object(config, "WT", private_wt), patch.object(worker, "boxed", vanish_on_history):
            self.assertIsNone(vw.check(self.source, unnamed_fail, "origin/main", slot))
        self.assertEqual((missing.exists(), os.listdir(private_wt), (other / "keep").read_text(),
                          list(config.TMP.iterdir())), (False, ["other"], "old", []))

    def test_verification_worker_runs_flat_unittest_from_committed_revision(self):
        self._verify_flat_suite("import unittest\nfrom fees import fee\nclass Charge(unittest.TestCase):\n"
                                "    def test_fee(self): self.assertEqual(fee, 4)\n", suite_entry.UNITTEST)

    def test_verification_worker_runs_plain_assertions_from_committed_revision(self):
        if subprocess.run(["python3", "-B", "-E", "-P", "-c", "import pytest"], capture_output=True).returncode:
            return
        (self.root / "pytest.ini").write_text('[pytest]\naddopts = -k "not limit"\n')
        self._verify_flat_suite("from fees import fee\ndef test_limit(): assert fee == 4\n"
                                "def test_type(): assert isinstance(fee, int)\n", suite_entry.PYTEST)

    def _verify_flat_suite(self, source, command):
        repo = self.source
        git(repo, "rm", "-r", "--", "dir", "[case]")
        (repo / "tests").mkdir()
        module = repo / "tests/test_fee.py"
        module.write_text(source)
        heads = []
        for rules in (False, True):
            if rules:
                (repo / "AGENTS.md").write_text("---\nhealth: none\nusers: none\n---\n")
            for fee in (4, 5):
                (repo / "fees.py").write_text(f"fee = {fee}\n")
                git(repo, "add", "."); git(repo, "commit", "-qm", "fee", env=gitcall.STAMP)
                heads.append((git(repo, "rev-parse", "HEAD"), "pass" if fee == 4 else "fail"))
        (repo / "fees.py").write_text("fee = 4\n")
        module.write_text("exit(0)\n")
        slot = {**gate.suite_env(), "AK_HEAVY_TURN": "1"}
        for sha, want in heads:
            answer = vw.check(repo, sha, "origin/main", slot)
            self.assertEqual((answer["outcome"], answer["command_sha256"]), (want, vs._digest(command)))

    def test_unittest_needs_complete_flat_trees_and_bounded_modules_by_path(self):
        repo = self.source
        def store(data, kind="blob"):
            path = self.root / "object"
            path.write_bytes(data)
            return git(repo, "hash-object", "-w", "--literally", "-t", kind, str(path))

        def entry(name, oid, mode="100644"):
            return f"{mode} {name}\0".encode() + bytes.fromhex(oid)

        rules = entry("AGENTS.md", store(b"---\nusers: none\n---\n"))
        source = b"import unittest\nclass Fee(unittest.TestCase):\n    def test_fee(self): pass\n"
        blob = store(source)
        first = entry("test_a.py", blob)
        second = entry("test_b.py", blob, "100755")

        def commit(children, extra=b""):
            tree = store(rules + extra + entry("tests", store(children, "tree"), "40000"), "tree")
            return git(repo, "commit-tree", tree, "-m", "case", env=gitcall.STAMP)

        both = commit(first + second)
        with patch.object(vh, "RULE_BYTES", 2 * len(source)):
            self.assertEqual(vh.subject(repo, both)[2], suite_entry.UNITTEST)
        with patch.object(vh, "RULE_BYTES", 2 * len(source) - 1):
            self.assertIsNone(vh.subject(repo, both))
        helper = entry("helper.py", blob)
        for children, extra in (
                (first + second + first, b""), (first, helper + entry("other.py", blob) + helper),
                (first, entry("Makefile", blob)), (first, entry("src", self.tree, "40000")),
                (first + entry("util", self.tree, "40000"), b""), (first + entry("test_b.py", blob, "120000"), b""),
                (first, entry("lib.py", git(repo, "rev-parse", "HEAD"), "160000")),
                (first + entry("test_b.py", self.tree), b""), (first, entry("fees.py", self.tree)),
                (first + entry("test_b.py", store(b"exit(0)")), b"")):
            with self.subTest(children=children, extra=extra):
                self.assertIsNone(vh.subject(repo, commit(children, extra)))
        (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
        self.assertIsNone(vh.subject(repo, both))

    def _script_commits(self):
        (self.source / "test.sh").write_text('#!/bin/sh\n[ "$(cat result)" = 100 ]\n')
        heads = []
        for price in (100, 99):
            (self.source / "result").write_text(str(price))
            git(self.source, "add", "."); git(self.source, "commit", "-qm", "price", env=gitcall.STAMP)
            heads.append(git(self.source, "rev-parse", "HEAD"))
        (self.source / "result").write_text("100")
        (self.source / "test.sh").write_text("exit 0")
        return heads

    def test_verification_before_the_first_rules_file(self):
        heads = self._script_commits()
        (self.source / "AGENTS.md").write_text("---\ntests: none\n---\n")
        slot = {**gate.suite_env(), "AK_HEAVY_TURN": "1"}
        for sha, want in zip(heads, ("pass", "fail")):
            answer = vw.check(self.source, sha, "origin/main", slot)
            tree = git(self.source, "rev-parse", f"{sha}^{{tree}}")
            self.assertEqual((answer["outcome"], answer["command_sha256"], answer["rules"]),
                             (want, vs._digest("sh test.sh"), f"tree:{tree}"))
            obs, _ = vs.observe(self.source, None, sha, None, lambda *_: answer)
            self.assertEqual(obs["outcome"], want)
            for wrong in (None, tree, git(self.source, "rev-parse", f"{sha}:test.sh"), f"tree:{self.tree}"):
                obs, _ = vs.observe(self.source, None, sha, None, lambda *_: dict(answer, rules=wrong))
                self.assertEqual(obs["outcome"], "unknown")
        self.assertIsNone(vw.selected(self.source, heads[0], "origin/main", slot, ["dir/test"]))
        self.assertEqual((self.source / "test.sh").read_text(), "exit 0")
        # The host can read the entire project, but the offline box hides /tmp.
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            hidden = Path(tmp) / "acme"
            git(self.root, "clone", "-q", "--no-local", str(self.source), str(hidden))
            self.assertEqual(vw.check(hidden, heads[0], "origin/main", slot)["outcome"], "unknown")

    def test_verification_worker_runs_discovered_suite_from_committed_revision(self):
        (self.source / "AGENTS.md").write_text("---\nhealth: none\nusers: none\n---\n")
        heads = self._script_commits()
        slot = {**gate.suite_env(), "AK_HEAVY_TURN": "1"}
        for sha, want in zip(heads, ("pass", "fail")):
            answer = vw.check(self.source, sha, "origin/main", slot)
            self.assertEqual((answer["outcome"], answer["command_sha256"], answer["rules"]),
                             (want, vs._digest("sh test.sh"), git(self.source, "rev-parse", f"{sha}:AGENTS.md")))
        self.assertIsNone(vw.selected(self.source, heads[0], "origin/main", slot, ["dir/test"]))
        self.assertEqual((self.source / "test.sh").read_text(), "exit 0")
        # Partial clones never fetch missing candidate blobs during subject discovery.
        git(self.source, "config", "uploadpack.allowFilter", "true")
        lean = self.root / "lean-infer"
        git(self.root, "clone", "-q", "--no-checkout", "--filter=blob:none", self.source.as_uri(), str(lean))
        git(lean, "cat-file", "blob", f"{heads[0]}:AGENTS.md")
        before = {p: p.read_bytes() for p in (lean / ".git/objects").rglob("*") if p.is_file()}
        self.assertIsNone(vh.subject(lean, heads[0]))
        self.assertEqual({p: p.read_bytes() for p in (lean / ".git/objects").rglob("*") if p.is_file()}, before)


if __name__ == "__main__":
    unittest.main()
