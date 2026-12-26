"""tests/landing.py names a handed check in AK_RAN only once its process has ended. Offline: stand-ins."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO / "tests"))
from suite_shares import STATIC_CHECKS
STATIC, CONTRACT = f"tests/{STATIC_CHECKS[0]}.py", "tests/gate_contract.py"
HANDED = (STATIC, CONTRACT, "tests/smoke.sh")
COPY = 'import os, pathlib, sys; p = pathlib.Path(os.environ["AK_RAN"]); pathlib.Path(f"seen-{pathlib.Path(sys.argv[0]).name}").write_text(p.read_text() if p.exists() else "")\n'

class LandingNamesAHandedCheckOnceItEnded(unittest.TestCase):
    def landing(self, bodies=None, only=HANDED, stdout=subprocess.PIPE, smoke=""):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix=".ak-test-ran-", dir=REPO)))
        (root / "tests").mkdir()
        for name in (*STATIC_CHECKS, "every_file", "gate_contract", *(bodies or {})):
            (root / "tests" / f"{name}.py").write_text(({STATIC_CHECKS[0]: COPY, "gate_contract": COPY} | (bodies or {})).get(name, ""))
        (root / "tests/smoke.sh").write_text('[ -f "$AK_RAN" ] && cp "$AK_RAN" seen-smoke.sh || : >seen-smoke.sh\n' + smoke)
        (root / "only").write_text("\n".join(only) + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))} | dict(AK_ONLY="only", AK_RAN="ran", AK_FAILED="failed", AK_NOT_THERE="gone")
        proc = subprocess.run([sys.executable, str(REPO / "tests/landing.py")], cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.PIPE, text=True, timeout=60)
        lines = lambda p: p.read_text().splitlines() if p.exists() else []
        ran, self.gone = lines(root / "ran"), lines(root / "gone")
        return proc, {c: (root / f"seen-{Path(c).name}").read_text().splitlines() for c in ran}, ran, lines(root / "failed")

    def test_handed_checks_are_named_only_after_ending(self):
        proc, seen, ran, _ = self.landing()
        self.assertEqual((proc.returncode, sorted(ran), {c: c in seen[c] for c in HANDED}), (0, sorted(HANDED), {c: False for c in HANDED}), (proc.stdout or "") + proc.stderr)
        proc, seen, ran, failed = self.landing({STATIC_CHECKS[0]: COPY + "raise SystemExit(1)\n"})
        self.assertEqual((proc.returncode, ran, failed, STATIC in seen[STATIC]), (1, [STATIC], [STATIC], False))
        r, w = os.pipe(); os.close(r)
        with os.fdopen(w, "wb") as closed:
            proc, seen, ran, failed = self.landing({"every_file": 'print("p")\n', "gate_contract": COPY + "raise SystemExit(7)\n"}, [CONTRACT], closed)
            # 8 Dec 2026: landing.py died on the closed output with the red contract named as run and not as failed.
            self.assertEqual((bool(proc.returncode), ran, failed, CONTRACT in seen[CONTRACT]), (True, [CONTRACT], [CONTRACT], False), proc.stderr)
            proc, _, ran, failed = self.landing({"every_file": 'print("p")\n'}, [HANDED[2]], closed, "exit 3\n")
        self.assertEqual((bool(proc.returncode), ran, failed), (True, [HANDED[2]], [HANDED[2]]), proc.stderr)

    def test_a_listed_file_that_is_none_of_the_suite_s_is_named_as_not_there(self):
        # A change made a helper of tests/test_cart.py: its rounds were red for good, as the suite
        # said neither that it ran nor that it has no such test.
        helper, lost = "tests/fixtures/cart.py", "tests/test_gone.py"
        own = [*HANDED, "tests/every_file.py", "tests/smoke.sh#31a", "tests/test_issue_#42.py"]
        there = {"test_issue_#42": ""}
        proc, _, ran, _ = self.landing(there, [helper, *own, lost])
        self.assertEqual((proc.returncode, sorted(self.gone)), (0, [helper, lost]), proc.stderr)
        self.assertFalse(set(ran) & {helper, lost})
        self.landing(there, own)
        self.assertEqual(self.gone, [])

if __name__ == "__main__": unittest.main()
