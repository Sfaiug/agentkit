"""agorsy-sync.service fetches origin before site/sync.sh publishes, so a release carries fresh origin/main and origin/live."""
import configparser, pathlib, unittest

UNIT = pathlib.Path(__file__).resolve().parents[1] / "site" / "agorsy-sync.service"


class AgorsySyncFetch(unittest.TestCase):
    def test_fetch_origin_runs_before_publish(self):
        cp = configparser.ConfigParser(interpolation=None)
        cp.read_string(UNIT.read_text(encoding="utf-8"))
        svc = cp["Service"]
        # git refuses a repository another user than the unit's owns unless safe.directory names it.
        self.assertEqual(svc["ExecStartPre"], "/usr/bin/git -c safe.directory=/opt/agentkit -C /opt/agentkit fetch origin main live")
        self.assertRegex(svc["TimeoutStartSec"], r"^[1-9]")
        self.assertLess(list(svc).index("execstartpre"), list(svc).index("execstart"))


if __name__ == "__main__":
    unittest.main()
