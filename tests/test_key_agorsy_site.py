"""site/sync.sh publishes present static files and a dumb-HTTP cloneable bare mirror of main and live."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os, subprocess, tempfile, threading, unittest
from pathlib import Path
SYNC = Path(__file__).resolve().parents[1] / "site" / "sync.sh"
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"GIT_CONFIG_NOSYSTEM": "1"}
class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_): pass
class AgorsySiteSync(unittest.TestCase):
    def test_sync_publishes_static_files_and_cloneable_mirror(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, web, clone = (Path(tmp) / n for n in ("src", "web", "clone"))
            subprocess.run(["git", "init", "-q", "-b", "main", str(src)], env=ENV, check=True)
            (src / "site").mkdir(); (src / "site/index.html").write_text("<h1>ak</h1>\n"); (src / "get.sh").write_text("#!/bin/sh\n")
            for a in (("add", "."), ("-c", "user.name=acme", "-c", "user.email=acme@test", "commit", "-qm", "init"), ("branch", "live")):
                subprocess.run(["git", "-C", str(src), *a], env=ENV, check=True)
            subprocess.run([str(SYNC), str(src), str(web)], env=ENV, check=True)
            self.assertEqual(((web / "index.html").read_text(), (web / "install.ps1").exists()), ("<h1>ak</h1>\n", False))
            with ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(web))) as srv:
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                try: subprocess.run(["git", "clone", "-q", f"http://127.0.0.1:{srv.server_port}/agentkit.git", str(clone)], env=ENV, check=True)
                finally: srv.shutdown()
            refs = subprocess.check_output(["git", "-C", str(clone), "branch", "-r"], env=ENV, text=True)
            self.assertTrue("origin/main" in refs and "origin/live" in refs, refs)
if __name__ == "__main__": unittest.main()
