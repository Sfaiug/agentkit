"""Plan checks share their scratch only with their own children."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, plan


@unittest.skipUnless(__name__ == "__main__", "run the file itself: it gives itself a /tmp of its own")
class PrivateTemp(unittest.TestCase):
    def setUp(self):
        self.tree = Path("/tmp") / self._testMethodName / "main"
        self.tree.mkdir(parents=True)

    def test_literal_names_aliases_and_temp_variables_are_scratch(self):
        for root in (Path("/tmp"), Path("/var/tmp"), self.tree.parent):
            (root / "sentinel").touch()
        (self.tree / "alias").symlink_to("/var/tmp")
        env = dict.fromkeys(("TMPDIR", "TMP", "TEMP"), str(self.tree.parent))
        env["OTHER"] = "/tmp/sentinel"
        env["PWD"] = Path("/var/tmp/logical")
        env["PWD"].symlink_to(self.tree)
        check = '''
            if false; then PATH=/tmp; fi
            [[ $PWD = /var/tmp/logical && $OTHER = /tmp/sentinel && ! -e $OTHER &&
               ! -e alias/sentinel && ! -e ../sentinel ]] &&
            for dir in /tmp /var/tmp "$TMPDIR" "$TMP" "$TEMP"; do
                [[ $dir = /tmp || $dir = /var/tmp ]] && echo mine > "$dir/file" || exit 1
            done &&
            bash -c '[[ $(<alias/file) = mine && $(<"$TMPDIR/file") = mine ]] && echo child > "$TEMP/file"' &&
            [[ $(<"$TEMP/file") = child ]]
        '''
        self.assertFalse(plan.fails(self.tree, check, env))
        for root in (Path("/tmp"), Path("/var/tmp")):
            self.assertFalse((root / "file").exists())

    def test_concurrent_checks_write_the_same_name(self):
        check = '''
            echo "$ID" > /tmp/output && echo "$ID" > /var/tmp/output && touch "$ID" &&
            timeout 10 bash -c 'until [[ -e one && -e two ]]; do sleep .01; done' &&
            [[ $(</tmp/output) = "$ID" && $(</var/tmp/output) = "$ID" ]]
        '''
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda i: plan.fails(self.tree, check, {"ID": i}), ("one", "two")))
        self.assertEqual(results, [False, False])

    def test_linked_checkout_borrowed_objects_modules_and_agent(self):
        source = Path("/var/tmp") / os.fsdecode(b"source \xff")
        repo = Path("/tmp/repo")
        repository(source)
        git("clone", "-q", "--shared", source, repo)
        self.assertFalse(plan.fails(repo, "git cat-file -e HEAD:file", {}))
        git("-C", repo, "worktree", "add", "-q", "--detach", self.tree)
        Path("/tmp/metadata").symlink_to(repo / ".git")
        (self.tree / ".git").write_text("gitdir: /tmp/metadata/worktrees/main\n")
        modules = repo / "node_modules"
        (modules / ".bin").mkdir(parents=True)
        (modules / ".bin/acme").symlink_to("/bin/true")
        (self.tree.parent / "node_modules").symlink_to(modules)
        agent = Path("/var/tmp/agent")
        agent.mkdir()
        (agent / "sibling").touch()
        sock = self.enterContext(socket.socket(socket.AF_UNIX))
        sock.bind(str(agent / "socket"))
        sock.listen()
        check = '''
            [[ ! -e "$SOURCE/file" && ! -e /tmp/repo/file && ! -e /var/tmp/agent/sibling ]] &&
            git cat-file -e HEAD:file && echo changed >file && git add file && git diff --quiet &&
            acme && python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).connect(sys.argv[1])' \
                "$SSH_AUTH_SOCK"
        '''
        env = {"SOURCE": source, "SSH_AUTH_SOCK": agent / "socket"}
        self.assertFalse(plan.fails(self.tree, check, env))
        for bad in (b'"unterminated\n', b"/tmp\n"):
            (repo / ".git/objects/info/alternates").write_bytes(bad)
            with self.subTest(alternate=bad), self.assertRaises(config.Error):
                plan.fails(self.tree, "false", {})

    def test_visible_and_missing_alternates_stay_with_git(self):
        repo = Path("/opt/main")
        repository(repo)
        git("clone", "-q", "--shared", repo, "/opt/shared")
        nested = Path("/opt/nested")
        git("clone", "-q", "--shared", "/opt/shared", nested)
        self.assertFalse(plan.fails(nested, "git cat-file -e HEAD", {}))
        (nested / ".git/objects/info/alternates").write_bytes(b'"/opt/main/.git/objects"\n')
        self.assertFalse(plan.fails(nested, "git cat-file -e HEAD", {}))
        Path("/opt/locked").mkdir(mode=0)
        (repo / ".git/objects/info/alternates").write_text("/opt/gone\n/opt/locked/store\n")
        self.assertFalse(plan.fails(repo, "git cat-file -e HEAD", {}))

    def test_stale_setup_paths_hide_nothing(self):
        Path("/opt/loop").symlink_to("loop")
        Path("/tmp/private").mkdir(mode=0)
        env = {"PATH": f"/tmp/gone:/opt/loop:/tmp/private/bin:{os.defpath}",
               "SSH_AUTH_SOCK": "/tmp/private/agent", "BASH_ENV": "/var/tmp/gone"}
        self.assertFalse(plan.fails(self.tree, "true", env))

    def test_ssh_starts_where_root_s_files_show_another_owner(self):
        self.assertFalse(plan.fails(self.tree, "ssh -G -F /etc/ssh/ssh_config host.example", {}))

    def test_no_fallback_to_a_different_tool_or_empty_index(self):
        external = Path("/tmp/tools")
        for directory, status in ((self.tree, 0), (external, 7), (Path("/opt/seven"), 7)):
            directory.mkdir(exist_ok=True)
            tool = directory / "validator"
            tool.write_text(f"#!/bin/sh\nexit {status}\n")
            tool.chmod(0o755)
        (self.tree / "tools").symlink_to(external)
        Path("/tmp/current").symlink_to("/opt/seven")
        Path("/opt/tools").symlink_to("/tmp/current")
        for directory in (external, "tools", "/opt/tools"):
            with self.subTest(path=directory), self.assertRaises(config.Error):
                plan.fails(self.tree, "validator", {"PATH": f"{directory}:.:{os.defpath}"})
        git("init", "-q", self.tree)
        git("-C", self.tree, "add", "validator")
        index = (self.tree / ".git/index").rename(external / "index")
        with self.subTest("index"), self.assertRaises(config.Error):
            plan.fails(self.tree, "git ls-files --error-unmatch validator", {"GIT_INDEX_FILE": index})
        for name, value in (("BASH_ENV", external / "validator"), ("GIT_CONFIG_GLOBAL", index),
                            ("GIT_OBJECT_DIRECTORY", external),
                            ("GIT_ALTERNATE_OBJECT_DIRECTORIES", f'"{external}"')):
            with self.subTest(name=name), self.assertRaises(config.Error):
                plan.fails(self.tree, "touch ran", {name: value})
        self.assertFalse((self.tree / "ran").exists())
        local = index.rename(self.tree / "index")
        self.assertFalse(plan.fails(self.tree, "validator && git ls-files --error-unmatch validator",
                                    {"GIT_INDEX_FILE": local, "PATH": f"{self.tree}:{os.defpath}"}))


def repository(source):
    git("init", "-q", source)
    (source / "file").write_text("base")
    git("-C", source, "add", "file")
    git("-C", source, "-c", "user.name=Acme", "-c", "user.email=a@example.test",
        "commit", "-qm", "base")


def git(*args):
    subprocess.run(["git", *args], check=True, env={"PATH": os.defpath})


if __name__ == "__main__":
    if sys.argv[1:] != ["--boxed"]:
        os.execlp("bwrap", "bwrap", "--dev-bind", "/", "/", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp",
                  "--tmpfs", "/opt", "--ro-bind", REPO, "/mnt", "--chdir", "/mnt/tests", "--",
                  sys.executable, Path(__file__).name, "--boxed")
    unittest.main(argv=sys.argv[:1])
