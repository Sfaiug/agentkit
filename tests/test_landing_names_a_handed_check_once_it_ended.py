"""tests/landing.py names a handed check in AK_RAN only once its process has ended. Offline: stand-ins."""

import os, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
from suite_shares import STATIC_CHECKS

STATIC = f"tests/{STATIC_CHECKS[0]}.py"
HANDED = (STATIC, "tests/gate_contract.py", "tests/smoke.sh")
COPY = ('import os, pathlib, sys; p = pathlib.Path(os.environ["AK_RAN"])\n'
        'pathlib.Path(f"seen-{pathlib.Path(sys.argv[0]).name}").write_text(p.read_text() if p.exists() else "")\n')


class LandingNamesAHandedCheckOnceItEnded(unittest.TestCase):
    def landing(self, static_body=COPY):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix=".ak-test-ran-", dir=REPO)))
        (root / "tests").mkdir()
        bodies = {STATIC_CHECKS[0]: static_body, "gate_contract": COPY}
        for name in (*STATIC_CHECKS, "every_file", "gate_contract"):
            (root / "tests" / f"{name}.py").write_text(bodies.get(name, ""))
        (root / "tests/smoke.sh").write_text('[ -f "$AK_RAN" ] && cp "$AK_RAN" seen-smoke.sh || : >seen-smoke.sh\n')
        (root / "only").write_text("\n".join(HANDED) + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
        env.update(AK_ONLY=str(root / "only"), AK_RAN=str(root / "ran"), AK_FAILED=str(root / "failed"))
        proc = subprocess.run([sys.executable, str(REPO / "tests/landing.py")], cwd=root, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        lines = lambda p: p.read_text().splitlines() if p.exists() else []
        return proc, root, lines(root / "ran"), lines(root / "failed")

    def test_handed_checks_are_named_only_after_ending(self):
        proc, root, ran, _ = self.landing()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for check in HANDED:
            self.assertNotIn(check, (root / f"seen-{Path(check).name}").read_text().splitlines())
        self.assertCountEqual(ran, HANDED)

    def test_failing_static_check_is_named_ran_and_failed(self):
        proc, root, ran, failed = self.landing(COPY + "raise SystemExit(1)\n")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn(STATIC, (root / f"seen-{Path(STATIC).name}").read_text().splitlines())
        self.assertEqual((ran, failed), ([STATIC], [STATIC]))


if __name__ == "__main__":
    unittest.main()
