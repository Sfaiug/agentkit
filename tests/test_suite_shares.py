"""Suite pieces share the safety guard, cover other checks/files once and isolate writes.

Executed suites are tiny stand-ins in temporary checkouts, using the real entry, setup
and tmux guard. No landing suite, live process, login or state is touched.
"""

import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
import every_file
import suite_shares as suite

SMOKE = (REPO / "tests/smoke.sh").read_text()
BLOCKS = suite.smoke_blocks(SMOKE)


class SuiteShares(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-shares-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tests").mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AK_", "AGENTKIT_"))}
        self.env.update(HOME=str(self.root),
                        AK_HOST_READINGS='{"cpus": 2, "load": 0, "cpu_pressure": 12, "free_mb": 4096}',
                        AK_CGROUP_FILE=str(self.root / "no-cgroup"))

    def test_piece_is_one_based_and_unset_or_one_of_one_means_all(self):
        for value, wanted in (("", (1, 1)), ("1/1", (1, 1)), ("2/3", (2, 3))):
            self.assertEqual(suite.shard(value), wanted)
        for value in ("1", "0/3", "4/3", "1/0", "-1/3", "01/3", "1/x", "1/3\n"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "AK_SHARD"):
                suite.shard(value)
        started = 'echo "$SMOKE_BLOCK" >>"${AK_SMOKE_STARTED:-/dev/null}"\n'
        self.assertEqual(suite.smoke_source(SMOKE, REPO, (1, 1)), "".join(
            ":\n" if name in suite.LIVE_CHECKS
            else f"SMOKE_BLOCK='tests/smoke.sh#{name}'\n{started}{body}" if name
            else f"SMOKE_BLOCK=\n{started}{body}" for name, body in BLOCKS))

    def test_every_real_block_has_exactly_one_owner_and_keeps_its_body(self):
        names = [name for name, _ in BLOCKS if name is not None]
        self.assertEqual(len(names), len(set(names)), "duplicate smoke check header")
        for total in (1, 2, 3, 7, len(names) + 1):
            seen = []
            for live in (False, True):
                owners = suite.smoke_owners(BLOCKS, REPO, total, live)
                for number in range(1, total + 1):
                    chosen = suite.smoke_source(SMOKE, REPO, (number, total), live)
                    for name, body in BLOCKS:
                        if name is None or owners.get(name) == number:
                            self.assertIn(body, chosen)
                            if name is not None:
                                seen.append(name)
                        else:
                            self.assertNotIn(body, chosen)
            self.assertCountEqual(seen, names)

    def test_dependent_checks_and_background_launches_stay_together(self):
        for total in (2, 3, 7):
            for live, offline in ((False, False), (True, False), (False, True)):
                owners = suite.smoke_owners(BLOCKS, REPO, total, live, offline)
                for group in suite.DEPENDENCIES:
                    self.assertEqual(len({owners.get(name) for name in group}), 1, group)
                for number in range(1, total + 1):
                    chosen = suite.smoke_source(SMOKE, REPO, (number, total), live, offline)
                    proc = subprocess.run(["bash", "-n"], input=chosen,
                                          capture_output=True, text=True, timeout=30)
                    self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_a_listed_block_runs_with_those_it_depends_on_whatever_the_share(self):
        listing = self.root / "only"
        listing.write_text("tests/smoke.sh#7b\n")
        with patch.dict(os.environ, {"AK_ONLY": str(listing)}):
            for number in (1, 2, 3):
                chosen = suite.smoke_source(SMOKE, REPO, (number, 3))
                self.assertEqual(re.findall(r"^SMOKE_BLOCK='(.+)'$", chosen, re.MULTILINE),
                                 ["tests/smoke.sh#7", "tests/smoke.sh#7b"])

    def test_tmux_guard_stops_every_piece_before_an_unsafe_check(self):
        guard = next(body for _, body in BLOCKS if body.startswith("# --- 0:"))
        stub = suite.SETUP + '''
WORK="$HOME/work"
export TMUX_TMPDIR="$WORK/tmux"
export AGENTKIT_TMUX_SOCKET=agentkit-test
ok() { :; }
no() { :; }
finish() { :; }
tmux() { echo reached-tmux; }
''' + guard
        for name in ("acme", "fix_api", "widget"):
            stub += f"# --- {name}: fixture\ntmux -L agentkit-test kill-session -t acme\n"
        for number in (1, 2, 3):
            self.assertIn(guard, suite.smoke_source(SMOKE, REPO, (number, 3)))
        for damage in ("", "smoke.sh", "live.sh", "e2e-fresh.sh",
                       "TMUX_TMPDIR", "AGENTKIT_TMUX_SOCKET"):
            source = stub
            if damage == "smoke.sh":
                source = source.replace("tmux -L agentkit-test kill-session", "tmux kill-session")
            elif damage in ("TMUX_TMPDIR", "AGENTKIT_TMUX_SOCKET"):
                source = source.replace(f"\nexport {damage}=", f"\n{damage}=")
            (self.root / "tests/smoke.sh").write_text(source)
            for filename in ("live.sh", "e2e-fresh.sh"):
                (self.root / "tests" / filename).write_text(
                    "tmux kill-server\n" if damage == filename else "")
            for number in (1, 2, 3):
                with self.subTest(damage=damage, number=number):
                    chosen = suite.smoke_source(source, self.root, (number, 3))
                    proc = subprocess.run(["bash"], input=chosen,
                                          env=dict(self.env, REPO=str(self.root)),
                                          capture_output=True, text=True, timeout=30)
                    self.assertEqual(proc.returncode, 1 if damage else 0,
                                     proc.stdout + proc.stderr)
                    if damage:
                        self.assertIn("nothing else in this file may run", proc.stdout)
                        self.assertNotIn("reached-tmux", proc.stdout)
                    else:
                        self.assertIn("reached-tmux", proc.stdout)

    def test_heavy_work_is_spread_and_selection_is_stable(self):
        costs = {str(n): n for n in range(1, 50)}
        owners = suite.shares(costs, 3)
        loads = [sum(cost for name, cost in costs.items() if owners[name] == piece)
                 for piece in (1, 2, 3)]
        self.assertLessEqual(max(loads) - min(loads), 1)
        self.assertEqual(owners, suite.shares(dict(reversed(list(costs.items()))), 3))
        self.assertEqual(suite.shares({}, 3), {})
        self.assertEqual(suite.shares({"acme": 1}, 1000000000), {"acme": 1})

    def test_early_names_fill_the_first_pieces_by_their_part_of_the_work(self):
        def early_pieces(costs, total, early):
            owners = suite.shares(costs, total, early=early)
            self.assertEqual(owners, suite.shares(dict(reversed(costs.items())), total,
                                                  early=(*reversed(early), "absent", *early)))
            self.assertEqual(owners.keys(), costs.keys())
            first = {owners[name] for name in early}
            self.assertEqual(first, set(range(1, len(first) + 1)))
            self.assertEqual({owners[name] for name in costs.keys() - set(early)},
                             set(range(len(first) + 1, min(total, len(costs)) + 1)))
            return len(first)

        even = {f"e{n:02d}": 1 for n in range(100)}
        for costs, total, early, wanted in (
                ({"slow": 60, "a": 30, "b": 30, "big": 1, "new": 0.5}, 4, ("big", "new"), 2),
                (even, 20, tuple(even)[:4], 1),                     # four percent of the work
                (even, 20, tuple(even)[:52], 11),                   # by work: 20 * 52 / 100
                ({"long": 9, "x": 1, "y": 1, "z": 1}, 3, ("x", "y", "z"), 2),   # the rest fit in 1
                # The rest, 1.2, fill exactly two pieces of 0.6; added as floats they need a third.
                ({"a": 0.3, "b": 0.1, "c": 0.2, "d": 0.4, "e": 0.6}, 4, ("a", "b"), 2),
                ({"a": 5, "b": 1, "c": 0}, 10**9, ("c",), 1),       # no more than its files
                ({"a": 5, "b": 1, "c": 0}, 10**9, ("a", "b"), 2)):
            with self.subTest(total=total, early=early):
                self.assertEqual(early_pieces(costs, total, early), wanted)

    def test_early_names_change_nothing_where_they_cannot_divide_the_pieces(self):
        costs = {"a": 3, "b": 2, "c": 1}
        for costs, total, early in (
                (costs, 2, ()), (costs, 2, ("A", "a.py")), (costs, 2, tuple(costs)),
                (costs, 1, ("c",)), ({}, 3, ("c",)), (dict.fromkeys(costs, 0), 2, ("c",)),
                *(({**costs, "a": bad}, 2, ("c",))
                  for bad in (float("inf"), float("nan"), -1))):
            with self.subTest(costs=costs, total=total, early=early):
                self.assertEqual(suite.shares(costs, total, early=early),
                                 suite.shares(costs, total))

    def test_retry_clock_does_not_reserve_a_piece_for_backoff(self):
        # The retry fakes advance a clock, so their old 360s wait is no longer work.
        retry = [(name, body) for name, body in BLOCKS if name in ("retry_start", "9")]
        others = [(name, ":\n" * 100) for name in ("acme", "fix_api", "widget")]
        owners = suite.smoke_owners(retry + others, self.root, 3)
        self.assertEqual(owners["retry_start"], owners["9"])
        self.assertIn(owners["9"], {owners[name] for name, _ in others})

    def test_smoke_entry_runs_only_its_piece_with_private_setup(self):
        # Exercise the real entry and sandbox setup, replacing all expensive checks.
        setup_end = SMOKE.index('export PATH="$REPO/bin:$PATH"')
        stub = SMOKE[:setup_end] + '''
printf 'sandbox: %s|%s|%s\n' "$HOME" "$TMPDIR" "$PYTHONPYCACHEPREFIX"
mark() { printf 'ran: %s\n' "$1"; }
'''
        for name in ("retry_start", "9", "7", "7b", "16", "33", "20", "20e", "35",
                     "acme", "fix_api", "widget"):
            stub += f"# --- {name}: fixture\n"
            if name == "7":
                stub += 'printf fixture >"$HOME/install-fixture"\n'
            elif name == "7b":
                stub += '[ -f "$HOME/install-fixture" ] || exit 1\n'
            stub += f"mark {name}\n"
        stub += "# --- shared result\n"
        script = self.root / "tests/smoke.sh"
        script.write_text(stub)
        (self.root / "tests/suite_shares.py").write_text(
            (REPO / "tests/suite_shares.py").read_text())
        procs = [subprocess.Popen(["bash", str(script)], env=dict(self.env, AK_SHARD=f"{k}/3"),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for k in (1, 2, 3)]
        seen, homes = [], []
        for proc in procs:
            out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, out + err)
            sandbox = next(line for line in out.splitlines() if line.startswith("sandbox: "))
            home, temp, cache = sandbox.removeprefix("sandbox: ").split("|")
            homes.append(home)
            # The boxes a piece's checks start see its HOME in the checkout, not in /tmp, which
            # is each box's own; tmux follows $WORK/tmux to the short temporary directory.
            self.assertEqual(Path(home).parent, self.root)
            self.assertEqual(cache, home + "/pycache")
            socket = Path(temp, f"tmux-{os.getuid()}/agentkit-test")
            self.assertLessEqual(len(os.fsencode(socket)), 103)
            self.assertFalse(Path(home).exists(), "piece left its sandbox behind")
            self.assertFalse(Path(temp).exists(), "piece left its temporary files behind")
            seen.extend(line.removeprefix("ran: ") for line in out.splitlines()
                        if line.startswith("ran: "))
        self.assertEqual(len(set(homes)), 3)
        self.assertCountEqual(seen, [name for name, _ in suite.smoke_blocks(stub)
                                    if name is not None])

    def files(self):
        # HOME, temp and bytecode writes would collide if runners inherited them.
        body = '''import json, os, pathlib, py_compile
name = pathlib.Path(__file__).stem
home = pathlib.Path.home()
(home / "acme-state").write_text(name)
py_compile.compile(__file__, doraise=True)
assert (home / "acme-state").read_text() == name
assert not any(k.startswith(("AK_", "AGENTKIT_")) or k == "GOCACHE" for k in os.environ)
print("fixture: " + json.dumps({"name": name, "home": str(home),
      "temp": os.environ["TMPDIR"], "cache": os.environ["PYTHONPYCACHEPREFIX"]}))
print("TESTS_RUN=1")
'''
        for n in range(12):
            (self.root / "tests" / f"test_acme_{n:02d}.py").write_text(body + "# padding\n" * n)
        (self.root / "tests/test_smoked.py").write_text('raise SystemExit("ran twice")\n')
        (self.root / "tests/smoke.sh").write_text(
            '# --- acme: already covered in a different piece\n'
            'python3 "$REPO/tests/test_smoked.py"\n')

    def run_files(self, value, *early):
        # main uses the real selection and pool, with a recorder that exposes child output.
        code = '''import sys
sys.path.insert(0, sys.argv[1])
import every_file
run = every_file.run_file
def record(*args, **kw):
    result = run(*args, **kw)
    print(result[1], end="", flush=True)
    return result
every_file.run_file = record
sys.exit(every_file.main(every_file.Path(sys.argv[2]), early=tuple(sys.argv[3:])))
'''
        return subprocess.run([sys.executable, "-c", code, str(REPO / "tests"), str(self.root),
                               *early], env=dict(self.env, AK_SHARD=value), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)

    def test_files_cover_the_rest_once_with_clean_separate_sandboxes(self):
        self.files()
        self.env["GOCACHE"] = str(self.root)    # the caller's, handed to no file
        with ThreadPoolExecutor(3) as pool:
            procs = list(pool.map(self.run_files, ("1/3", "2/3", "3/3")))
        found, caches = [], set()
        for proc in procs:
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            rows = [json.loads(line.removeprefix("fixture: "))
                    for line in proc.stdout.splitlines() if line.startswith("fixture: ")]
            # A piece's files share one bytecode cache that no other piece uses.
            self.assertEqual(len({row["cache"] for row in rows}), 1)
            caches.add(rows[0]["cache"])
            found.extend(rows)
        self.assertEqual(len(caches), 3)
        self.assertCountEqual([row["name"] for row in found],
                              [f"test_acme_{n:02d}" for n in range(12)])
        self.assertEqual(len({row["home"] for row in found}), 12)
        for row in found:
            self.assertEqual(row["home"], row["temp"])
            self.assertFalse(row["cache"].startswith(row["home"]))
            self.assertFalse(Path(row["cache"]).exists())
            socket = Path(row["temp"]) / "acme-fixture-12345678" / f"tmux-{os.getuid()}/agentkit-test"
            self.assertLessEqual(len(os.fsencode(socket.resolve())), 103)
            self.assertFalse(Path(row["home"]).exists())
        self.assertFalse((self.root / "tests/__pycache__").exists())
        for value in ("", "1/1"):
            proc = self.run_files(value)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(proc.stdout.count("fixture: "), 12)

    def test_early_files_run_in_the_first_pieces_and_every_file_once(self):
        self.files()
        names = [f"tests/test_acme_{n:02d}.py" for n in range(12)]
        early = (names[7], "tests/test_smoked.py", names[2], names[7])

        def pieces(*early):
            with ThreadPoolExecutor(3) as pool:
                procs = list(pool.map(lambda k: self.run_files(f"{k}/3", *early), (1, 2, 3)))
            for proc in procs:
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            return [re.findall(r"^PASS  (tests/test_\S+)", proc.stdout, re.M) for proc in procs]

        self.assertEqual(pieces(*early), pieces())      # no record: sizes are no seconds
        record = self.root / "times"
        record.write_text(json.dumps({name: n + 1 for n, name in enumerate(names)}))
        self.env["AK_TIMES"] = str(record)
        found = pieces(*early)
        self.assertEqual(found[0], [names[7], names[2]])
        self.assertCountEqual(sum(found, []), names)
        for piece in found:
            self.assertEqual(piece, sorted(piece, reverse=True))    # longest first
        only = self.root / "only"
        only.write_text("\n".join(names[:3]))
        self.env["AK_ONLY"] = str(only)
        self.assertEqual(pieces(*early), [names[2::-1]] * 3)

    def test_invalid_piece_fails_before_starting_checks(self):
        self.files()
        for value in ("0/3", "4/3", "1/0", "acme"):
            proc = self.run_files(value)
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertIn("AK_SHARD", proc.stderr)
            self.assertNotIn("fixture: ", proc.stdout)
        # Only the entry is executed; an invalid shard must fail before sandbox setup.
        script = self.root / "tests/smoke.sh"
        script.write_text(SMOKE[:SMOKE.index(suite.SETUP)] + suite.SETUP + "exit 97\n")
        (self.root / "tests/suite_shares.py").write_text(
            (REPO / "tests/suite_shares.py").read_text())
        proc = subprocess.run(["bash", str(script)], env=dict(self.env, AK_SHARD="4/3"),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("AK_SHARD", proc.stderr)

    def test_a_failing_check_or_file_fails_exactly_its_piece(self):
        script = self.root / "tests/smoke.sh"
        script.write_text(SMOKE[:SMOKE.index(suite.SETUP)] + suite.SETUP +
                          'FAILED=0\n# --- broken: fixture\nFAILED=1\n'
                          '# --- passing: fixture\n:\n'
                          '# --- shared result\nexit "$FAILED"\n')
        (self.root / "tests/suite_shares.py").write_text(
            (REPO / "tests/suite_shares.py").read_text())
        codes = [subprocess.run(["bash", str(script)], env=dict(self.env, AK_SHARD=f"{k}/3"),
                                capture_output=True, timeout=30).returncode for k in (1, 2, 3)]
        self.assertEqual(sorted(codes), [0, 0, 1])
        (self.root / "tests/test_broken.py").write_text('raise SystemExit("acme failure")\n')
        (self.root / "tests/test_passing.py").write_text('print("TESTS_RUN=1")\n')
        procs = [self.run_files(f"{k}/3") for k in (1, 2, 3)]
        self.assertEqual(sorted(proc.returncode for proc in procs), [0, 0, 1])
        failed = next(proc for proc in procs if proc.returncode)
        self.assertIn("FAIL  tests/test_broken.py", failed.stdout)

    def test_import_check_does_not_reach_other_pieces_fixtures(self):
        other = self.root / ".ak-test-other-piece"
        other.mkdir()
        (other / "third_party_acme.py").write_text("invalid Python being written (")
        path = self.root / "tests/test_acme.py"
        path.write_text("import third_party_acme\n")
        errors = every_file.import_errors(self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("import third_party_acme is outside", errors[0])

    def test_python_only_a_newer_interpreter_reads_is_refused(self):
        (self.root / "tests/test_acme.py").write_text("type Acme = int\n")
        [error] = every_file.import_errors(self.root)
        self.assertTrue(error.startswith("tests/test_acme.py: invalid Python 3.11"), error)

    def test_import_check_skips_expression_children(self):
        (self.root / "agentkit").mkdir()
        (self.root / "agentkit/acme_local.py").write_text("VALUE = 1\n")
        source = """\
import os
from pathlib import Path
import acme_local
from agentkit import acme_local as local_mod
from . import acme_rel
from ..acme_pkg import item
import acme_top_first
if opaque_guard(1 + 2):
    heavy = [
        (lambda n: (n + 1) * (n - 2))(x)
        for x in ({"k": (a + b, c(d.e[0:2], flag=not y))} for a, b in pairs)
        if x and (1 < 2 < 3)
    ]
    import acme_in_branch
    def inner():
        from acme_nested_def.sub import helper
try:
    import json
    from . import acme_try_rel
    import acme_in_try
except RuntimeError:
    import acme_in_except
else:
    import acme_in_try_else
finally:
    import acme_in_finally
try:
    pass
except* ValueError:
    import acme_in_except_star
async def runner():
    async with ctx():
        import acme_in_async_with
    async for row in rows:
        import acme_in_async_for
match value:
    case [x] if check(x + 1):
        import acme_in_match_case
class Box:
    def method(self):
        import acme_in_method
from acme_top_last.mod import thing
"""
        (self.root / "tests/test_acme.py").write_text(source)
        (self.root / "tests/test_acme_syntax.py").write_text("def broken(:\n")

        iterated = []
        real_iter = ast.iter_child_nodes

        def record_children(node):
            iterated.append(node)
            return real_iter(node)

        with patch.object(every_file.ast, "iter_child_nodes", side_effect=record_children):
            errors = every_file.import_errors(self.root)

        expected = [
            f"tests/test_acme.py:{line}: import {name} "
            "is outside the standard library and repository"
            for line, name in (
                (7, "acme_top_first"),
                (42, "acme_top_last.mod"),
                (14, "acme_in_branch"),
                (20, "acme_in_try"),
                (24, "acme_in_try_else"),
                (26, "acme_in_finally"),
                (16, "acme_nested_def.sub"),
                (22, "acme_in_except"),
                (30, "acme_in_except_star"),
                (33, "acme_in_async_with"),
                (35, "acme_in_async_for"),
                (38, "acme_in_match_case"),
                (41, "acme_in_method"),
            )
        ]
        self.assertEqual(errors[:-1], expected)
        self.assertTrue(
            errors[-1].startswith("tests/test_acme_syntax.py: invalid Python 3.11: "),
            errors[-1],
        )

        tree = ast.parse(source, feature_version=(3, 11))
        expr_count = sum(isinstance(node, ast.expr) for node in ast.walk(tree))
        self.assertGreater(expr_count, 40)
        self.assertEqual([node for node in iterated if isinstance(node, ast.expr)], [])
        visited_types = {type(node) for node in iterated}
        for container in (
            ast.Module, ast.If, ast.Try, ast.TryStar, ast.ExceptHandler,
            ast.AsyncFunctionDef, ast.AsyncWith, ast.AsyncFor,
            ast.Match, ast.match_case, ast.ClassDef, ast.FunctionDef,
        ):
            self.assertIn(container, visited_types)


if __name__ == "__main__":
    unittest.main(verbosity=2)
