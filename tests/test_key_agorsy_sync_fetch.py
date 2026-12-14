"""agorsy-sync.service fetches origin before site/sync.sh publishes, so a release carries fresh origin/main and origin/live."""
import configparser, pathlib, unittest

UNIT = pathlib.Path(__file__).resolve().parents[1] / "site" / "agorsy-sync.service"


class AgorsySyncFetch(unittest.TestCase):
    def test_fetch_origin_runs_before_publish(self):
        cp = configparser.ConfigParser(interpolation=None)
        cp.read_string(UNIT.read_text(encoding="utf-8"))
        svc = cp["Service"]
        # git refuses a repository another user than the unit's owns unless safe.directory names it.
        self.assertEqual(svc["ExecStartPre"], "/usr/bin/git -c safe.directory=/opt/agentkit -C /opt/agentkit fetch --prune origin")
        self.assertRegex(svc["TimeoutStartSec"], r"^[1-9]")
        env = dict(kv.split("=", 1) for kv in svc["Environment"].split())
        self.assertEqual({(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(int(env["GIT_CONFIG_COUNT"]))},
                         {("remote.origin.fetch", f"+refs/heads/{b}:refs/remotes/origin/{b}") for b in ("main", "live")})
        self.assertLess(list(svc).index("execstartpre"), list(svc).index("execstart"))


if __name__ == "__main__":
    unittest.main()
