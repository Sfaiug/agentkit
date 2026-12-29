"""`ak standby ALIAS` copies ak's two folders of checkouts on the home, wt and work, whole and at
the same path, within one pass of each change: every file in them, what git ignores too, and each
checkout's `.git` file, which names its repository; of a clone, its files but not its `.git`
folder.  A checkout gone from the home goes from the copy, a `.git` folder here in it too.  A link
here at a checkout's folder goes, replaced by the home's checkout or removed with none, and what
it points at stays as it was.  For ak itself only a takeover gives git the checkouts whose commits
are here, each index made anew.  Black-box, through tests/fixtures/twohomes.py.
"""

from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import boxable
from fixtures.twohomes import Machines
from test_key_standby_becomes_home import own_install
from test_key_standby_watches_its_homes_lease import now

AK = ".agentkit/agentkit.git"
RUN = ".agentkit/wt/20261116-1000-fix-ak"
SESSION = ".agentkit/work/acme-seat"
REPO = "code/acme-api"      # on the home, where git keeps its checkouts' data
CHECKOUTS = (".agentkit/wt/", ".agentkit/work/")
WT, WORK = ".agentkit/wt/20261116-0900-fix-api/", ".agentkit/work/20261116-0930-add-docs/"
CLONE = ".agentkit/wt/acme-seat/"       # a seat's clone, its git data in itself
OLD = ".agentkit/wt/20261020-0900-old-fix/"     # this machine's own, a clone the home lacks
OWN = "personal/acme-own/"      # this machine's own repository, outside ak's folder and ~/code


def checkouts(machine):
    """Each file and folder in `machine`'s wt and work, with each file's bytes, but a `.git`
    folder and what it holds."""
    return {path: data for path, data in machine.tree().items()
            if path.startswith(CHECKOUTS) and "/.git/" not in path
            and not (path.endswith("/.git") and data is None)}


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class APassCopiesCheckouts(unittest.TestCase):
    def setUp(self):
        machines = Machines("acme-mini", "acme-vm")
        self.addCleanup(machines.close)
        self.home, self.here = home, here = machines
        here.client_of(home)
        home.write(f"{REPO}/main.py", "print('acme')\n")
        home.write(f"{REPO}/.gitignore", "*.log\n")
        self.git(home, "init", "-q", REPO)
        self.git(home, "-C", REPO, "add", ".")
        self.git(home, "-C", REPO, "commit", "-qm", "start")
        there = home.env["HOME"]
        self.git(home, "-C", REPO, "worktree", "add", "-q", "-b", "ak/fix-api", f"{there}/{WT}")
        self.git(home, "-C", REPO, "worktree", "add", "-q", "--detach", f"{there}/{WORK}")
        self.git(home, "clone", "-q", REPO, f"{there}/{CLONE}")
        for checkout in (WT, WORK, CLONE):
            home.write(f"{checkout}build.log", f"the home's {checkout}build.log")
            self.git(home, "-C", checkout, "check-ignore", "-q", "build.log")
        self.git(here, "init", "-q", OLD)
        here.write(f"{OLD}main.py", "this machine's")

    def git(self, machine, *args):
        done = machine.run("git", *args)
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def standby(self):
        done = self.here.ak("standby", self.home.name)
        self.assertEqual(done.code, 0, done.out + done.err)
        return self.here.tree()

    def test_each_checkout_crosses_whole_within_one_pass_of_each_change_but_a_git_folder(self):
        home, here = self.home, self.here
        copy = self.standby()
        self.assertEqual(checkouts(here), checkouts(home))
        for path in (f"{WT}.git", f"{WORK}.git", f"{WT}build.log", f"{CLONE}build.log",
                     f"{CLONE}main.py"):
            self.assertTrue(copy[path], path)
        self.assertTrue((home.path / CLONE / ".git/HEAD").is_file())
        self.assertNotIn(f"{CLONE}.git", copy)
        for checkout in (WT, WORK, CLONE):
            home.write(f"{checkout}main.py", "print('changed')\n")
            home.write(f"{checkout}docs/notes.md", "made")
            home.write(f"{checkout}late.log", "made")
            (home.path / checkout / "build.log").unlink()
        self.standby()
        self.assertEqual(checkouts(here), checkouts(home))

    def adopt(self, machine):
        """The installed clone as ak's first run leaves it, still on main."""
        dot = machine.install.path / ".git"
        dot.rename(machine.path / AK)
        dot.symlink_to(Path(machine.env["HOME"], AK))

    def ak_checkouts(self):
        self.adopt(self.home)
        self.assertEqual(self.home.ak("lease").code, 0)
        self.here.env["AK_NOW"] = now(1)
        return self.home.env["HOME"]

    def working_repository(self, path=AK):
        self.git(self.here, "-C", path, "fetch", "origin", "main")
        self.git(self.here, "-C", path, "repack", "-a", "-d")

    def take_lease(self):
        self.here.env["AK_NOW"] = now(21)
        self.standby()     # swaps the lease and copies once more
        self.working_repository()
        own_install(self.here)
        self.here.env["AK_NOW"] = now(24)

    def take_over(self):
        self.take_lease()
        self.standby()
        self.assertFalse((self.here.path / ".agentkit/state/server").exists())
        self.working_repository()

    def test_a_standby_still_on_its_first_install_takes_the_run_and_keeps_its_own_main(self):
        home, here = self.home, self.here
        root = self.ak_checkouts()
        shutil.copy(installer.INSTALL, here.install.seed / "install.sh")
        first = here.install.advance()     # installed later than the home
        here.install.git("fetch", "-q", "origin")
        here.install.git("merge", "-q", "--ff-only", first)
        here.install.git("worktree", "add", "-q", "-b", "other", f"{root}/src/other")
        self.git(here, "-C", "src/other", "commit", "-qm", "only here", "--allow-empty")
        mine = here.install.git("rev-parse", "other")
        here.install.git("branch", "mine", mine)
        here.install.git("branch", "local-only", mine)
        home.install.git("branch", "mine")     # same name, another commit
        home.install.git("worktree", "add", "-q", "-b", "other", f"{root}/.agentkit/work/other")
        home.install.git("checkout", "-q", "--detach")
        home.install.git("worktree", "add", "-q", f"{root}/src/main", "main")
        self.git(home, "-C", AK, "worktree", "add", "-q", "-b", "ak/fix", f"{root}/{RUN}")
        self.git(home, "-C", RUN, "commit", "-qm", "the home's fix", "--allow-empty")

        def kept():
            self.assertEqual(here.install.head(), first)
            self.assertEqual(here.install.git("status", "--porcelain", "-b"), "## main...origin/main")
            self.assertEqual(here.install.git("rev-parse", "local-only"), mine)
            self.assertEqual(here.install.git("worktree", "list", "--porcelain").count("src/other"), 1)
            self.assertEqual(self.git(here, "-C", "src/other", "rev-parse", "HEAD").strip(), mine)

        self.assertFalse((here.path / AK).exists())
        self.standby()
        kept()
        self.assertEqual(here.install.git("rev-parse", "mine"), mine)
        self.take_over()
        kept()
        self.assertEqual(here.install.git("rev-parse", "mine"), home.install.head())
        self.assertEqual(self.git(here, "-C", RUN, "log", "-1", "--format=%s"), "the home's fix\n")

    def test_a_takeover_rebuilds_an_old_index_at_the_homes_commit_and_keeps_every_edit(self):
        home, here = self.home, self.here
        for machine in (home, here):     # git records the real path through HOME
            (machine.root / "link").symlink_to("home")
            machine.env["HOME"] = str(machine.at / "link")
        root = self.ak_checkouts()
        self.adopt(here)
        self.git(here, "-C", AK, "worktree", "add", "-q", "-b", "ak/fix", f"{root}/{RUN}")
        self.git(here, "-C", RUN, "commit", "-qm", "only here", "--allow-empty")
        replaced = here.install.git("rev-parse", "ak/fix")
        here.write(f"{RUN}/old", "this machine's")
        self.git(here, "-C", RUN, "add", "old")
        index = here.path / AK / "worktrees" / Path(RUN).name / "index"
        before = index.read_bytes()
        self.git(home, "-C", AK, "worktree", "add", "-q", "-b", "ak/fix", f"{root}/{RUN}")
        home.write(f"{RUN}/fix.py", "committed")
        self.git(home, "-C", RUN, "add", "fix.py")
        self.git(home, "-C", RUN, "commit", "-qm", "the home's fix")
        home.write(f"{RUN}/notes", "edited")
        home.write(f"{RUN}/draft", "only staged")
        self.git(home, "-C", RUN, "add", "draft")
        self.git(home, "-C", AK, "worktree", "add", "-q", "--detach", f"{root}/{SESSION}")
        self.git(home, "-C", SESSION, "commit", "-qm", "on no branch", "--allow-empty")
        self.standby()
        saved = here.path / ".agentkit/tmp/standby/agentkit.git/worktrees" / Path(RUN).name
        self.assertEqual({p.name for p in saved.iterdir()}, {"HEAD", "commondir", "gitdir"})
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(here.install.git("rev-parse", "ak/fix"), replaced)
        self.take_over()
        self.assertFalse((here.path / AK / "worktrees" / Path(SESSION).name).exists())
        self.assertEqual(here.install.git("rev-parse", f"refs/replaced/{replaced}"), replaced)
        self.assertEqual(self.git(here, "-C", RUN, "branch", "--show-current"), "ak/fix\n")
        self.assertEqual(self.git(here, "-C", RUN, "log", "-1", "--format=%H"),
                         self.git(home, "-C", RUN, "log", "-1", "--format=%H"))
        self.assertEqual(self.git(here, "-C", RUN, "status", "--porcelain"), " M notes\n?? draft\n")
        for name in ("notes", "draft"):
            self.assertEqual((here.path / RUN / name).read_bytes(),
                             (home.path / RUN / name).read_bytes())
        self.git(here, "-C", RUN, "add", "-A")
        self.git(here, "-C", RUN, "commit", "-qm", "goes on")
        self.working_repository(RUN)

    def test_after_a_cut_between_branches_and_records_the_next_pass_replaces_both_old_records(self):
        home, here = self.home, self.here
        root = self.ak_checkouts()
        self.adopt(here)
        old = f"scratch/{Path(RUN).name}"     # same record name, different path
        here.install.git("worktree", "add", "-q", "--detach", f"{root}/{old}")
        self.git(here, "-C", old, "commit", "-qm", "only here", "--allow-empty")
        detached = self.git(here, "-C", old, "rev-parse", "HEAD").strip()
        here.install.git("worktree", "add", "-q", "-b", "ak/fix", f"{root}/scratch/look")
        shutil.rmtree(here.path / "scratch")     # both records remain, neither checkout does
        here.install.git("worktree", "add", "-q", "-b", "old-seat", f"{root}/{SESSION}")
        for path, branch in ((RUN, "ak/fix"), (SESSION, "seat")):
            home.install.git("worktree", "add", "-q", "-b", branch, f"{root}/{path}")
            self.git(home, "-C", path, "commit", "-qm", branch, "--allow-empty")
        home.write(f"{SESSION}/notes", "edited")
        home.install.git("branch", "from-me", "ak/fix")
        here.install.git("branch", "busy")
        home.install.git("branch", "busy/sub")     # git refuses just this one
        self.standby()
        self.take_lease()
        stop = here.fake("git", '#!/bin/sh\n'
                                'case " $* " in *" read-tree "*) kill -9 "$PPID"; exit 1;; esac\n'
                                'command -p git "$@"\n')
        self.assertNotEqual(here.ak("standby", home.name).code, 0)
        stop.unlink()
        for branch in ("ak/fix", "seat", "from-me"):
            ref = f"refs/heads/{branch}"
            self.assertEqual(here.install.git("rev-parse", ref), home.install.git("rev-parse", ref))
        self.assertEqual(self.git(here, "-C", SESSION, "branch", "--show-current"), "old-seat\n")
        self.standby()
        self.assertFalse((here.path / ".agentkit/state/server").exists())
        self.assertEqual(here.install.git("rev-parse", f"refs/replaced/{detached}"), detached)
        for path in (RUN, SESSION):
            for args in (("status", "--porcelain", "-b"), ("rev-parse", "HEAD")):
                self.assertEqual(self.git(here, "-C", path, *args), self.git(home, "-C", path, *args))
        self.working_repository()

    def test_a_detached_commit_on_no_branch_never_breaks_a_fetch_or_repack(self):
        home, here = self.home, self.here
        root = self.ak_checkouts()
        self.adopt(here)
        version = ".agentkit/versions/0123456789ab.acme"
        for machine in (home, here):
            self.git(machine, "-C", AK, "worktree", "add", "-q", f"{root}/{version}{machine.name}")
        self.git(here, "-C", AK, "config", "gc.auto", "0")
        here.run("sh", "-c", f"cd {AK} && for n in $(seq 51); do echo $n | git hash-object -w --stdin | "
                             "git pack-objects -q objects/pack/pack; done")
        self.git(home, "-C", AK, "worktree", "add", "-q", "--detach", f"{root}/{RUN}")
        self.git(home, "-C", RUN, "commit", "-qm", "on no branch", "--allow-empty")
        self.git(home, "-C", AK, "worktree", "add", "-q", "--detach", f"{root}/{SESSION}")
        self.standby()
        saved = here.path / ".agentkit/tmp/standby/agentkit.git/worktrees"
        self.assertEqual({p.name for p in saved.iterdir()}, {Path(RUN).name, Path(SESSION).name})
        self.assertFalse((here.path / AK / "worktrees" / Path(SESSION).name).exists())
        self.assertLess(len(list((here.path / AK / "objects/pack").glob("*.pack"))), 5)
        self.working_repository()
        self.git(home, "-C", AK, "worktree", "remove", f"{root}/{RUN}")
        self.take_over()
        self.assertFalse((saved / Path(RUN).name).exists())
        self.git(here, "-C", version + here.name, "rev-parse", "--verify", "HEAD")
        self.git(here, "-C", SESSION, "commit", "-qm", "goes on", "--allow-empty")
        listed = self.git(here, "-C", AK, "worktree", "list")
        self.assertNotIn(RUN, listed)
        self.assertIn(version + here.name, listed)
        self.assertNotIn(version + home.name, listed)

    def test_a_failed_fetch_is_reported_apart_from_following_the_home(self):
        self.ak_checkouts()
        self.home.fake("git-upload-pack", "#!/bin/sh\nexit 1\n")
        self.standby()
        shown = self.here.ak("standby")
        self.assertEqual(shown.code, 0, shown.err)
        self.assertIn(f"{self.home.name}'s branches of ak itself did not cross", shown.out)
        self.assertNotIn("ak here does not follow", shown.out)

    def test_a_checkout_gone_from_the_home_goes_from_the_copy(self):
        home, here = self.home, self.here
        self.standby()
        self.git(home, "-C", REPO, "worktree", "remove", "--force", f"{home.env['HOME']}/{WORK}")
        shutil.rmtree(home.path / CLONE)
        self.standby()
        self.assertEqual(checkouts(here), checkouts(home))
        gone = tuple(checkout.rstrip("/") for checkout in (WORK, CLONE, OLD))
        self.assertEqual([path for path in here.tree() if path.startswith(gone)], [])

    def test_a_link_here_at_a_checkouts_folder_goes_and_what_it_points_at_stays(self):
        home, here = self.home, self.here
        self.git(here, "init", "-q", OWN)
        here.write(f"{OWN}main.py", "this machine's own")
        own = f"{here.env['HOME']}/{OWN}"     # as the machine names it
        # at a checkout the home has, and at one it lacks
        for checkout in (WT, ".agentkit/work/20261020-0900-old-docs/"):
            link = here.path / checkout.rstrip("/")
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(own)
        before = {path: data for path, data in here.tree().items() if path.startswith(OWN)}
        self.standby()
        self.assertEqual({path: data for path, data in here.tree().items()
                          if path.startswith(OWN)}, before)
        self.assertEqual(checkouts(here), checkouts(home))


if __name__ == "__main__":
    unittest.main()
