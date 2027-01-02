"""Find one whole-suite command from regular files in a single tree.

Only this module knows the candidate paths and what qualifies. The reader supplies
their bytes. Discovery runs no project code and returns only fixed commands.
"""

import ast
import configparser
import getopt
import json
import posixpath
import re
import shlex
import symtable
import tomllib
import warnings
from urllib.parse import quote

# Node reports even an empty file as a passing test (sometimes with a relative name).
# Only carry a leaf pass up through completed, unskipped parents to the final plan.
_NODE_REPORTER = """\
import {resolve} from 'node:path';
import {tap} from 'node:test/reporters';

export default async function* (source) {
    const root = {count: 0};
    const stack = [root];
    function accept({type, data: d}) {
        if (typeof type !== 'string' || !type.startsWith('test:') || !d || typeof d !== 'object') return false;
        const validTodo = d.todo === true || typeof d.todo === 'string';
        if (type === 'test:complete') return validTodo || d.details?.passed !== false;
        if (type === 'test:summary') return d.success === true;
        const current = stack.at(-1);
        if (type === 'test:start') {
            if (current.planned || d.nesting !== stack.length - 1) return false;
            stack.push({name: d.name, file: d.file, count: 0});
        } else if (type === 'test:plan') {
            if (current.planned || d.nesting !== stack.length - 1 || d.count !== current.count) return false;
            current.planned = true;
        } else if (type === 'test:pass' || type === 'test:fail') {
            stack.pop();
            const parent = stack.at(-1);
            if (!parent || d.nesting !== stack.length - 1 ||
                d.name !== current.name || d.file !== current.file || (current.count && !current.planned) ||
                !Number.isFinite(d.details?.duration_ms) || d.details.duration_ms < 0) return false;
            // File results use the file index. Only the plan counts all results, including failed TODOs.
            parent.count++;
            if (d.todo !== undefined) return validTodo;
            if (type === 'test:fail' || d.details.error) return false;
            if (d.skip === undefined) {
                parent.passed ||= current.passed || (!current.planned && d.file && d.name &&
                    resolve(d.name) !== resolve(d.file) && [undefined, 'test'].includes(d.details.type));
            }
        }
        return true;
    }

    let valid = true;
    async function* evidence() {
        for await (const event of source) {
            valid &&= accept(event);
            yield event;
        }
    }
    let success = false;
    try {
        yield* tap(evidence());
        success = valid && stack.length === 1 && root.planned && root.passed;
        if (valid && !root.passed) yield 'No passing test\\n';
    } finally {
        if (!success) process.exitCode ||= 1;
    }
}
"""
_NODE_REPORTER_ARG = "--test-reporter=data:text/javascript," + quote(_NODE_REPORTER)
NODE_TEST = shlex.join(["npm", "test", "--", _NODE_REPORTER_ARG])
_DIRECT_NODE_TEST = shlex.join(["node", "--test", _NODE_REPORTER_ARG])

# Require a completion token from the child so os._exit(0) or exec cannot certify an unfinished run.
# Only the child goes on past this text. The pipe closes on exec, and the parent reads only what
# is there once the child ends, so a descendant still holding the pipe delays nothing.
def _observed(runner, killed="1"):
    return f"""r, w = os.pipe()
token = os.urandom(16)
pid = os.fork()
if pid:
    os.close(w)
    _, status = os.waitpid(pid, 0)
    os.set_blocking(r, False)
    try:
        done = os.read(r, 32)
    except BlockingIOError:
        done = b""
    os.close(r)
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status):
        sys.exit(os.WEXITSTATUS(status) if os.WIFEXITED(status) else {killed})
    if done != token:
        sys.exit("{runner} stopped before it finished")
    sys.exit(0)
os.close(r)
"""


# Load the installed runner before exposing the checkout and PYTHONPATH to test imports.
# A project can rewrite what pytest.main returns, so the plugin keeps what pytest itself saw:
# reports count as in pytest's own Session, and pytest_sessionfinish gets the original status.
# A project hook can exit before a hook of ours runs; the plugin manager's monitor still hears it.
# The shell sees only a status's low byte, so 256, a raw os.system() failure, would read as 0.
# A host's PYTEST_ADDOPTS can silently deselect tests. Keep only the value ak marked as the
# project's own (gitcall.addopts_digest): a marker left from another value vouches for nothing.
# Ctrl-C reaches the whole group: the observer leaves it to pytest. A signal death keeps the status
# a shell gives it, as 137 is how the gate knows a memory kill. A forked test can run on to the end
# of this script too, so only the observed process writes the token.
CONFIGURED_PYTEST = ("""python3 -B -E -P -c $'import hashlib, os, signal, sys

interrupt = signal.signal(signal.SIGINT, signal.SIG_IGN)
""" + _observed("pytest", killed="128 + os.WTERMSIG(status)") + """signal.signal(signal.SIGINT, interrupt)
observed = os.getpid()

options = os.environ.pop("PYTEST_ADDOPTS", "")
if hashlib.sha256(os.fsencode(options)).hexdigest() == os.getenv("AK_PROJECT_PYTEST_ADDOPTS_SHA256"):
    os.environ["PYTEST_ADDOPTS"] = options

class Results:
    passed = failed = stopped = False
    status = 0

    def pytest_runtest_logreport(self, report):
        if not hasattr(report, "wasxfail"):
            self.passed |= report.when == "call" and report.passed
            self.failed |= report.failed

    pytest_collectreport = pytest_runtest_logreport

    def pytest_keyboard_interrupt(self, excinfo):
        self.stopped = True

    def pytest_configure(self, config):
        config.pluginmanager.add_hookcall_monitoring(lambda *_: None, self.watch)

    def watch(self, outcome, hook, impls, kwargs):
        if hook == "pytest_internalerror":
            self.stopped = True
        elif hook == "pytest_sessionfinish":
            self.status = kwargs["exitstatus"]
            self.stopped |= outcome.excinfo is not None

results = Results()
try:
    import pytest
    del sys.argv[0]
    sys.path[:0] = [os.getcwd(), *map(os.path.abspath, os.getenv("PYTHONPATH", "").split(os.pathsep))]
    status = pytest.main(plugins=[results])
except SystemExit as exc:
    status = exc.code
    results.stopped = True
status = (status or results.status
          or results.stopped and "pytest stopped before it finished"
          or results.failed and "pytest reported a failure"
          or not results.passed and "pytest reported no passing test calls")
if isinstance(status, int):
    status = status & 255 or bool(status)
if not status and os.getpid() == observed:
    os.write(w, token)
sys.exit(status)' pytest -p no:cacheprovider""").replace("\n", r"\n")

# Without local settings pytest searches parent directories, where even a home
# pytest.ini can deselect failing tests. Keep discovery inside the checkout.
PYTEST = ("PYTEST_PLUGINS= PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 " + CONFIGURED_PYTEST
          + " -c /dev/null --rootdir=. --confcutdir=.")

# The first whole run may have neither report path. A caller owns its reports,
# so refuse old ones before the runner can overwrite them or claim them as fresh.
DRIVER = "tests/run.py"
CONFTEST = "tests/conftest.py"
PYTEST_DRIVER = "python3 -I -c 'exec(" + json.dumps("""import os, stat, subprocess, sys, tempfile

def reported(path):
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        sys.exit(f"Not a regular report file: {path}")
    with open(path, encoding="utf-8", errors="surrogateescape") as report:
        return any(line.strip() for line in report)

with tempfile.TemporaryDirectory() as folder:
    ran = os.environ.setdefault("AK_RAN", os.path.join(folder, "ran"))
    failed = os.environ.setdefault("AK_FAILED", os.path.join(folder, "failed"))
    for path in (ran, failed):
        if os.path.lexists(path):
            sys.exit(f"Report already exists: {path}")
    code = subprocess.run([sys.executable, "-B", sys.argv[1]]).returncode
    if code:
        sys.exit(code if code > 0 else 128 - code)
    if not reported(ran):
        sys.exit("No tests named in AK_RAN")
    if reported(failed):
        sys.exit("Failures reported in AK_FAILED")
""") + ")' " + DRIVER

# A different Python or a conftest may be needed just to import a pytest module. Ask that
# pytest about only the files unittest could not load, without changing make or running tests twice.
_COLLECT = """import ast, json, os, sys, unittest
from importlib.machinery import PathFinder

fd, script, pending = sys.argv[1:4]
pending = set(json.loads(pending))
sys.argv[:4] = [script or "pytest"]
if sys.path[0] == "":
    sys.path[0] = os.path.dirname(os.path.realpath(script)) if script else os.getcwd()
import pytest

def binding(alias):
    return alias.asname or alias.name.split(".")[0]

def may_hide_cases(node, observed):
    # A skip leaves no module to inspect. Even a loaded module tells us nothing
    # about bindings in a branch taken only by the other interpreter.
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        origin = getattr(node, "module", None) or ""
        if origin.split(".")[0] == "unittest":
            return True
        if not observed and isinstance(node, ast.ImportFrom):
            if node.level or origin not in ("pytest", "__future__"):
                return True
        return any(alias.name.split(".")[0] in ("*", "unittest") or binding(alias) == "load_tests"
                   for alias in node.names)
    # Local bindings inside a function or class are not module attributes.
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        if not observed and isinstance(node, ast.ClassDef) and (node.bases or node.keywords or node.decorator_list):
            return True
        return node.name == "load_tests"
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
        value = node.value
        if observed:
            return isinstance(value, (ast.IfExp, ast.BoolOp))
        if isinstance(value, ast.Call) and ast.unparse(value.func) in ("pytest.importorskip", "importorskip"):
            return False
        return value is not None and not isinstance(value, ast.Constant)
    if isinstance(node, ast.For) or isinstance(node, ast.With) and any(item.optional_vars for item in node.items):
        return True
    return any(isinstance(child, (ast.Import, ast.ImportFrom)) or may_hide_cases(child, False)
               for child in ast.iter_child_nodes(node))

def type_checking_imports(previous, statement):
    if not (isinstance(previous, ast.ImportFrom) and previous.level == 0 and previous.module == "typing"
            and any(alias.name == "TYPE_CHECKING" and alias.asname is None for alias in previous.names)
            and all(alias.asname != "TYPE_CHECKING" for alias in previous.names)):
        return False
    if not (isinstance(statement, ast.If) and not statement.orelse
            and isinstance(statement.test, ast.Name) and statement.test.id == "TYPE_CHECKING"):
        return False
    return all(isinstance(item, (ast.Import, ast.ImportFrom)) and not may_hide_cases(item, True)
               for item in statement.body)

def optional_module(statement):
    if not (isinstance(statement, ast.Try) and len(statement.body) == len(statement.handlers) == 1
            and not statement.orelse and not statement.finalbody):
        return None
    entry, handler = statement.body[0], statement.handlers[0]
    if not (isinstance(entry, ast.Import) and len(entry.names) == 1 and not may_hide_cases(entry, True)
            and isinstance(handler.type, ast.Name) and handler.type.id in ("ImportError", "ModuleNotFoundError")
            and not handler.name and len(handler.body) == 1):
        return None
    alias = entry.names[0]
    fallback = handler.body[0]
    if isinstance(fallback, ast.Pass) or (
            isinstance(fallback, ast.Assign) and len(fallback.targets) == 1
            and isinstance(fallback.targets[0], ast.Name) and fallback.targets[0].id == binding(alias)
            and isinstance(fallback.value, ast.Constant) and fallback.value.value is None):
        return alias

def optional_cases(tree, optional):
    # A dotted import also publishes its module on the parent package.
    sources = {binding(item) for item in optional}
    system, required, reads = set(), set(), set()
    imports, lookups = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            imports.update(dict.fromkeys(node.names))
        if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                and node.attr != "modules" and not node.attr.startswith("__")):
            reads.add(node.value)
        if isinstance(node, ast.Subscript):
            lookups[node.value] = node, node.slice
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "get" and node.args:
                lookups[node.func.value] = node, node.args[0]
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        prefix = "" if isinstance(node, ast.Import) else "." * node.level + (node.module or "") + "."
        for item in node.names:
            name = binding(item)
            origin = prefix + (item.name if item.asname else name)
            if origin == "sys":
                system.add(name)
            if origin in ("sys.modules", "sys.__dict__") or any(
                    alias.name == origin or alias.name.startswith(origin + ".") for alias in optional):
                sources.add(name)
            elif node in tree.body and not getattr(node, "level", 0):
                required.add(node.module if isinstance(node, ast.ImportFrom) else item.name)
            if node in tree.body:
                imports[name] = origin if imports.get(name, origin) == origin else None

    # Only a plain pytest import identifies a mark on both interpreters. An
    # arbitrary factory may return a different decorator on the unittest Python.
    def imported(expr):
        if isinstance(expr, ast.Name):
            return imports.get(expr.id) or ""
        if isinstance(expr, ast.Attribute):
            return imported(expr.value) + "." + expr.attr
        return ""

    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    helpers = {}
    eager = []
    decorators = set()
    aliases = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if all(isinstance(target, ast.Name) for target in targets):
                aliases.update(dict.fromkeys(targets, node.value))
    pending = [(tree, True)]
    while pending:
        node, top = pending.pop()
        eager.append(node)
        if top and not isinstance(node, ast.alias):
            # A match capture binds a name without an ast.Name store.
            for name in (getattr(node, "name", None), getattr(node, "rest", None)):
                if name:
                    imports[name] = None
        if isinstance(node, functions + (ast.ClassDef,)):
            helpers.setdefault(node.name, []).append(node)
            decorators.update(node.decorator_list)
            top = False
        if top and isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            if node.id in imports or node not in aliases:
                imports[node.id] = None
        # Class bodies run now. Only the defaults, annotations and decorators
        # of a function run before it is called.
        pending.extend((child, top) for child in ast.iter_child_nodes(node)
                       if not (isinstance(node, functions) and isinstance(child, ast.stmt)))
    namespaces = ("pytest", "pytest.mark")
    for target, value in aliases.items():
        imports[target.id] = imported(value) if target.id not in imports else None
        if imports[target.id] in namespaces:
            reads.add(value)

    # Only module bindings can be followed by name. Class attributes can
    # instead be consumed by a decorator or metaclass through its namespace.
    containers = (ast.List, ast.Tuple, ast.Dict, ast.Set)
    factories = ("pytest.mark.parametrize", "pytest.fixture", "pytest.mark.skipif")

    def literal_data(node):
        return isinstance(node, containers) or (
            isinstance(node, ast.Compare) and all(isinstance(op, (ast.Is, ast.IsNot)) for op in node.ops))

    # Even a known cache entry can lead back to sys.modules or pytest.
    # Treat a plain binding like other data and follow any subsequent use.
    cache = {value: owner.value for owner, (value, key) in lookups.items()
             if isinstance(owner, ast.Attribute) and imported(owner) == "sys.modules"
             and isinstance(key, ast.Constant) and key.value in required}
    marks, data = set(), set()
    for target, value in aliases.items():
        func = imported(value.func) if isinstance(value, ast.Call) else ""
        if literal_data(value) or value in cache or func in factories or func == "pytest.param":
            data.add(cache.get(value, value))
            helpers.setdefault(target.id, []).append(value)
            if func in factories:
                marks.add(target.id)

    # Follow only literal data. Other operators can invoke user code even
    # inside a parameter list or skip condition.
    for node in eager:
        if node in decorators and isinstance(node, ast.Name) and node.id in marks and len(helpers[node.id]) == 1:
            data.add(node)
        if isinstance(node, ast.Call):
            func = imported(node.func)
            if ((node in decorators or node in data) and func in factories
                    or node in data and func == "pytest.param"):
                data.update(node.args)
                data.update(node.keywords)
        elif node in data and (literal_data(node) or isinstance(node, ast.keyword)):
            data.update(ast.iter_child_nodes(node))

    # Passing the pytest namespace to arbitrary code can replace a factory,
    # regardless of the spelling of the mutator. Recheck the exempt arguments.
    arguments = {node.id for node in data if isinstance(node, ast.Name)}

    def names(nodes):
        for node in nodes:
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.args
                    and node.func.id in ("globals", "locals", "vars")):
                _, key = lookups.get(node, (None, None))
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    yield from sources
                    continue
                name = key.value
                origin = imports.get(name)
            elif isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
                name = node.id if isinstance(node, ast.Name) else None
                origin = imported(node)
            else:
                continue
            if node not in reads:
                if origin in namespaces:
                    yield from arguments
                if name in system:
                    yield from sources
            if name:
                yield name

    needed = {"__getattr__", "__dir__"}
    needed.update(names(node for node in eager if node not in data))
    while needed:
        name = needed.pop()
        if name in sources:
            return True
        for helper in helpers.pop(name, ()):
            needed.update(names(ast.walk(helper)))
    return False

def pytest_only(path, module):
    if module is not None:
        if os.path.abspath(module.__file__) != path or getattr(module, "load_tests", None) is not None:
            return False
        for name in dir(module):
            value = getattr(module, name)
            if isinstance(value, type) and issubclass(value, unittest.TestCase):
                return False
    with open(path, "rb") as source:
        tree = ast.parse(source.read())
    # A loaded class shows only the base this interpreter chose, and a class made in a
    # function or another class can still become a module attribute.
    bases = [base for node in ast.walk(tree) if isinstance(node, ast.ClassDef) for base in node.bases]
    if any(isinstance(part, (ast.IfExp, ast.BoolOp)) for base in bases for part in ast.walk(base)):
        return False
    optional = set()
    # typing.TYPE_CHECKING is False at runtime unless shadowed or mutated, so an adjacent
    # import-only guard runs in neither interpreter.
    shadowed = None
    previous = None
    for statement in tree.body:
        if module is not None and type_checking_imports(previous, statement):
            if shadowed is None:
                paths = [os.path.dirname(path), os.path.join(os.getcwd(), "tests"), os.getcwd(),
                         *(os.path.abspath(entry) for entry in os.getenv("PYTHONPATH", "").split(os.pathsep) if entry)]
                spec = PathFinder.find_spec("typing", paths)
                mutated = any(isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING"
                              and not isinstance(node.ctx, ast.Load)
                              for node in ast.walk(tree))
                shadowed = (mutated
                            or getattr(module, "TYPE_CHECKING", None) is not False
                            or getattr(sys.modules.get("typing"), "TYPE_CHECKING", None) is not False
                            or spec is not None and spec.loader is not None)
            if shadowed:
                return False
        elif may_hide_cases(statement, module is not None):
            alias = optional_module(statement) if module is not None else None
            if not alias:
                return False
            optional.add(alias)
        previous = statement
    return not optional or not optional_cases(tree, optional)

class Observation:
    stopped = finished = False
    modules = {}

    @pytest.hookimpl(hookwrapper=True)
    def pytest_make_collect_report(self, collector):
        report = (yield).get_result()
        if isinstance(collector, pytest.Module) and report.skipped:
            self.modules[str(collector.path)] = None

    def pytest_keyboard_interrupt(self, excinfo):
        self.stopped = True

    @pytest.hookimpl(hookwrapper=True)
    def pytest_sessionfinish(self, session, exitstatus):
        # pytest.exit can request status zero during collection or teardown.
        outcome = yield
        self.finished = not (exitstatus or self.stopped or outcome.excinfo or session.testsfailed)
        for item in session.items:
            module = item.getparent(pytest.Module)
            if module is not None and str(module.path) in pending:
                self.modules[str(module.path)] = module.obj

seen = Observation()
if pytest.main(plugins=[seen]) or not seen.finished:
    sys.exit("pytest collection failed")
with os.fdopen(int(fd), "w") as out:
    json.dump({path: "skipped" if module is None else "collected"
               for path, module in seen.modules.items()
               if path in pending and pytest_only(path, module)}, out)
"""

_MIXED_LOADER = """import json, shutil, subprocess, tempfile

def collect(command, pending):
    script = ""
    if command[0] == "pytest":
        script = shutil.which("pytest")
        with open(script, "rb") as entry:
            line = entry.readline()
        python, args = os.fsdecode(line[2:]).split(), command[1:]
        if not line.startswith(b"#!/") or not os.path.basename(python[0]).startswith("python"):
            raise RuntimeError("pytest needs an absolute Python shebang for collection")
    else:
        index = command.index("-m")
        python, args = command[:index], command[index + 2:]
    with tempfile.TemporaryFile() as out:
        fd = out.fileno()
        status = subprocess.run([*python, "-c", observer, str(fd), script, json.dumps(list(pending)),
                                 "--collect-only", *args], pass_fds=(fd,)).returncode
        if status or not out.tell():
            raise RuntimeError("pytest collection did not finish successfully: " + " ".join(command))
        out.seek(0)
        return json.load(out)

class MixedLoader(unittest.TestLoader):
    def _get_module_from_name(self, name):
        try:
            return super()._get_module_from_name(name)
        except (ImportError, SyntaxError):
            self.failed_import = name
            raise
        except BaseException as exc:
            pytest = sys.modules.get("pytest")
            if pytest and isinstance(exc, pytest.skip.Exception) and exc.allow_module_level:
                raise unittest.SkipTest(str(exc)) from exc
            raise

    def _find_test_path(self, full_path, pattern):
        self.failed_import = None
        cases, recurse = super()._find_test_path(full_path, pattern)
        if self.failed_import and full_path == os.path.join(tests, *self.failed_import.split(".")) + ".py":
            # Keep the loader failure intact until pytest accounts for this exact file.
            self.pending[full_path] = cases
            return None, False
        return cases, recurse

    def suite(self, *args, **kwargs):
        self.pending = {}
        suite = self.discover(*args, **kwargs)
        for command in pytests:
            if not self.pending:
                break
            for path, outcome in collect(command, self.pending).items():
                print("pytest", outcome, path, "(unavailable to unittest)", flush=True)
                del self.pending[path]
        for failure in self.pending.values():
            suite.addTests(failure)
        return suite

"""


# A Makefile can name a Python older than 3.11, which has no -P: drop the checkout from the path here.
# Only a test function defined in the discovered test root counts as its pass, not one imported or inherited
# from elsewhere (for root discovery, a test_*.py module in each required directory, not an imported helper).
# A coroutine or generator that a test returns never ran, which unittest itself counts as a success. It fails
# the run by itself too, because @expectedFailure would swallow the error.
# Project code can create a link after the walk. A cached import only stats its source,
# so check that path as well as every file opened under the discovered root.
# An argument, removed before project code can read it, says the pinned tests/ is no package, whatever
# __init__.py the checkout has gained.
def _unittest(start, pytests=(), also=()):
    root = start == "."
    target = "os.getcwd()" if root else f'os.path.join(os.getcwd(), "{start}")'
    if also:
        groups = ", ".join(["tests", *(f"os.path.join(tests, {json.dumps(path)})" for path in also)])
        passed_attr = "passed = frozenset()"
        passed = (
            'file = os.path.normpath(getattr(module, "__file__", None) or "")\n'
            '        if os.path.basename(file).startswith("test_") and file.endswith(".py"):\n'
            '            self.passed |= {os.path.dirname(file)}'
        )
        require_pass = "" if pytests else f'''if not {{{groups}}} <= result.passed:
    sys.exit("unittest reported no passing test calls")
'''
    else:
        passed_attr = "passed = False"
        passed = (
            'file = os.path.normpath(getattr(module, "__file__", None) or "")\n'
            '        self.passed |= (os.path.dirname(file) == tests\n'
            '                        and os.path.basename(file).startswith("test_") and file.endswith(".py"))'
            if root else
            'self.passed |= (getattr(module, "__file__", None) or "").startswith(tests + os.sep)'
        )
        require_pass = "" if pytests else '''if not result.passed:
    sys.exit("unittest reported no passing test calls")
'''
    skip_git = '\n    if path == tests and ".git" in dirs:\n        dirs.remove(".git")' if root else ""
    top = "None" if root else '"." if not sys.argv[1:] and os.path.isfile("tests/__init__.py") else None'
    mixed = f"pytests = {json.dumps(pytests)}\nobserver = {json.dumps(_COLLECT)}\n{_MIXED_LOADER}" if pytests else ""
    discover = "MixedLoader().suite" if pytests else "unittest.defaultTestLoader.discover"
    script = f"""import sys
del sys.path[0]
import functools, inspect, os, unittest, warnings
from importlib.machinery import SourceFileLoader

tests = {target}

{_observed("unittest")}
unrun = []
def reject_unrun(value):
    if inspect.isawaitable(value) or inspect.isgenerator(value) or inspect.isasyncgen(value):
        unrun.append(value)
        if inspect.iscoroutine(value):
            value.close()
        raise TypeError("unittest test method returned unexecuted " + type(value).__name__)

def check_return(method, value, stacklevel):
    reject_unrun(value)
    if value is not None and sys.version_info >= (3, 11):
        # Match unittest's warning filters, accounting for this extra frame.
        warnings.warn(f"It is deprecated to return a value that is not None from a test case ({{method}})",
                      DeprecationWarning, stacklevel=stacklevel + 1)

def checked_async_call(self, method):
    check_return(method, self._callMaybeAsync(method), 4)

unittest.TestCase._callTestMethod = lambda self, method: check_return(method, method(), 3)
unittest.FunctionTestCase.runTest = lambda self: reject_unrun(self._testFunc())

class Results(unittest.TextTestResult):
    {passed_attr}

    stopped = False

    def stop(self):
        self.stopped = True
        super().stop()

    def startTest(self, test):
        super().startTest(test)
        async_case = sys.modules.get("unittest.async_case")
        if async_case and async_case.IsolatedAsyncioTestCase._callTestMethod is not checked_async_call:
            async_case.IsolatedAsyncioTestCase._callTestMethod = checked_async_call

    def addSuccess(self, test):
        super().addSuccess(test)
        ran = getattr(test, "_testFunc", None) or getattr(test, getattr(test, "_testMethodName", ""), None)
        while isinstance(ran, functools.partial):
            ran = ran.func
        module = sys.modules.get(getattr(ran, "__module__", None))
        {passed}

def refuse_link(path):
    path = os.path.abspath(os.fsdecode(path))
    if path.startswith(tests + os.sep) and os.path.realpath(path) != path:
        raise RuntimeError("{start}/ contains a link: " + path)

def check_open(event, args):
    if event == "open" and not isinstance(args[0], int):
        refuse_link(args[0])

path_stats = SourceFileLoader.path_stats
def checked_stats(self, path):
    refuse_link(path)
    return path_stats(self, path)

if not os.path.isdir(tests) or os.path.islink(tests):
    sys.exit("missing {start} directory, or it is a link")
for path, dirs, files in os.walk(tests):{skip_git}
    for name in dirs + files:
        if os.path.islink(os.path.join(path, name)):
            sys.exit("{start}/ contains a link: " + os.path.join(path, name))
sys.addaudithook(check_open)
SourceFileLoader.path_stats = checked_stats
{mixed}sys.path[:0] = [os.getcwd(), *map(os.path.abspath, os.getenv("PYTHONPATH", "").split(os.pathsep))]
top = {top}
del sys.argv[1:]
try:
    # Like unittest.main, choose the filter before discovery and apply it between imports and setUp.
    warning_filter = None if sys.warnoptions else "default"
    suite = {discover}("{start}", top_level_dir=top)
    result = unittest.TextTestRunner(verbosity=2, resultclass=Results, warnings=warning_filter).run(suite)
except SystemExit:
    sys.exit(1)
{require_pass}if result.stopped or result.shouldStop:
    sys.exit("unittest stopped before it finished")
if unrun or not result.wasSuccessful():
    sys.exit(1)
os.write(w, token)
os.close(w)
sys.exit(0)
"""
    return shlex.join(["python3", "-B", "-E", "-c", "exec(" + json.dumps(script) + ")"])


UNITTEST = _unittest("tests")
ROOT_UNITTEST = _unittest(".")
ROOT_TESTS_UNITTEST = _unittest(".", also=("tests",))

# Go can exit 0 without running tests or when TestMain drops a failure. Require a passing
# leaf in a passing package. Internal and external tests can run under the same name at once.
GO_TEST = "python3 -I -X utf8 -c 'exec(" + json.dumps(r"""import json, os, re, subprocess, sys

for flag in os.environ.get("GOFLAGS", "").split():
    if not re.fullmatch(r"-p=[0-9]+", flag):
        sys.exit("GOFLAGS can leave out tests: unset it or keep only -p=N")
running, seen, leaves = {}, set(), set()

def name(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError
    return value

def observe(event):
    action = event["Action"]
    # Compiler diagnostics can precede any test package and can belong to a dependency.
    if action == "build-output" and "Output" in event and "Test" not in event:
        name(event["ImportPath"])
        return
    package = name(event["Package"])
    test = name(event["Test"]) if "Test" in event else None
    if action == "start":
        if test or package in seen:
            raise ValueError
        seen.add(package)
        running[package] = {}
        return
    active = running[package]
    if action == "run":
        if not test:
            raise ValueError
        # A subtest name may itself contain slashes. Only an active ancestor is a parent.
        if "/" in test:
            parent = test
            while "/" in parent:
                parent = parent.rsplit("/", 1)[0]
                if parent in active:
                    active[parent][-1] = False
                    break
            else:
                raise ValueError
        active.setdefault(test, []).append(True)
        return
    if test and test not in active:
        raise ValueError
    if action == "output" and "Output" in event or test and action in ("pause", "cont", "attr"):
        return
    if action not in ("pass", "skip"):
        raise ValueError
    if test:
        if active[test].pop() and action == "pass":
            leaves.add(package)
        if not active[test]:
            del active[test]
    elif active:
        raise ValueError
    else:
        if action == "skip":
            leaves.discard(package)
        del running[package]

bad = False
with subprocess.Popen(["go", "test", "-count=1", "-json", "./..."], stdout=subprocess.PIPE,
                      env={**os.environ, "GOWORK": "off", "GOENV": "off"}) as go:
    for row in go.stdout:
        output = ""
        try:
            event = json.loads(row)
            output = event.get("Output", "")
            if not isinstance(output, str):
                raise ValueError
            observe(event)
        except (AttributeError, KeyError, TypeError, ValueError):
            bad = True
            if not output or not isinstance(output, str):
                output = row.decode(errors="replace")
        print(output, end="", flush=True)
sys.exit(go.returncode or (bad or running or not leaves) and "go test reported no complete passing result")
""") + ")'"

_PYTEST_INI = (("pytest.ini", "pytest"), (".pytest.ini", "pytest"),
               ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest"))
_TASK_SETTING = re.compile(r"\b(tox|nox|testenv|scripts|tasks)\b", re.I)

# Even a print can run tests through command substitution. Only discount
# whole lines of known successes with literal arguments; a printf format can
# also fail, so it takes only %s and plain escapes. To the shell only a space
# or tab is blank: "true\r" is an unknown command, and so is "true#".
_SHELL_LITERAL = r"""(?:[\w.,:!+/-]+|'[^']*'|"(?:[^"$`\\]|\\.)*")"""
_SHELL_FORMAT = (r"""(?!['"]?-)(?:[\w.,:!+/-]+|%s|'(?:[^'%\\]|%[s%]|\\[nrt])*'"""
                 r"""|"(?:[^"$`%\\]|%[s%]|\\[nrt])*")""")
_SHELL_NOOP = (r"(?:true|:|exit[ \t]+0|set[ \t]+-(?:eu?|ue?)"
               rf"|(?:echo|printf[ \t]+{_SHELL_FORMAT})(?:[ \t]+{_SHELL_LITERAL})*)")
_SHELL_PLACEHOLDER = re.compile(
    rf"(?:[ \t]*{_SHELL_NOOP}(?:[ \t]*(?:;|&&)[ \t]*{_SHELL_NOOP})*(?:[ \t]*;)?)?[ \t]*(?:(?<![^; \t])#.*)?")

# Only a whole Makefile this small is understood; anything else, even a stray backslash, is not.
# Runner options are listed because one like --help or --collect-only passes without testing.
_MAKE_WORD = r"[\w./:,][\w./:,-]*"
_MAKE_ARGS = rf"(?: +(?:-[vqxsfbtp]+|-race|-count=1|{_MAKE_WORD}))*"
_MAKE_RUNNER = r"(?:pytest|python(?:3(?:\.\d+)?)? +(?:-B +)?-m +(?:pytest|unittest)|(?:go|cargo) +test)"
_MAKE_CHECK = rf"\t@?(?:{_MAKE_RUNNER}{_MAKE_ARGS}|test +(?:! +)?-[defrsx] +{_MAKE_WORD}) *\n"
_MAKE_ECHO = rf"\t@?echo(?: +{_MAKE_WORD})*(?: +> *{_MAKE_WORD})? *\n"
_MAKE_OTHER = r"(?: *(?:#[^\\\r\0\n]*)?\n|\.PHONY: *test *\n)*"
_MAKEFILE = re.compile(rf"{_MAKE_OTHER}test: *\n(?:{_MAKE_ECHO})*{_MAKE_CHECK}"
                       rf"(?:{_MAKE_ECHO}|{_MAKE_CHECK})*{_MAKE_OTHER}", re.ASCII)
_MAKE_PYTHON_TEST = re.compile(r"^\t@?(?:(python\S*) +(?:-B +)?-m +)?(pytest|unittest)(.*)", re.M)
# The host's make settings can skip recipes or ignore failures. -B runs them despite a file named test.
MAKE_TEST = "env -u MAKEFLAGS -u GNUMAKEFLAGS -u MFLAGS -u MAKEFILES make -f Makefile -B test"


def discover(read, fallback=None, *, mode=None):
    shell = ("scripts/test.sh", "test.sh", "tests/run.sh", "tests/test.sh",
             "run_tests.sh", "scripts/run_tests.sh", "scripts/run_local_tests.sh")
    files = read("package.json", *shell, *(path for path, _ in _PYTEST_INI), "pyproject.toml")
    commands = []
    # Even a symlink can configure npm. Git readers give a path's mode, empty if absent, without reading it.
    mode = mode or (lambda path: "100644" if path in read(path) else "")
    for path in shell:
        first, _, body = files.get(path, b"").decode(errors="replace").partition("\n")
        match = re.fullmatch(r"#!\s*(?:/(?:usr/)?bin/|/usr/bin/env\s+)(bash|sh)\s*", first)
        if match and "\0" not in body and not all(map(_SHELL_PLACEHOLDER.fullmatch, body.split("\n"))):
            commands.append(f"{match[1]} {path}")
    if "package.json" in files:
        commands = _with_npm_test(commands, files["package.json"], mode)
    # The native Node runner cannot collect Python tests. Other scripts may already run both.
    if commands == [NODE_TEST] and (python := _python_suite(files, fallback and (lambda: fallback(native=True)))):
        return f"{NODE_TEST} && {python}"
    if commands:
        return commands[0] if len(commands) == 1 else None
    return _python_suite(files, lambda: _make_test(read, mode) or (fallback and fallback()))


def _make_test(read, mode):
    text = read("Makefile").get("Makefile", b"").decode(errors="replace")
    # Plain make prefers the first two over Makefile; the others hold test commands of their own.
    if not _MAKEFILE.fullmatch(text + "\n") or any(map(mode, ("GNUmakefile", "makefile", "tox.ini", "noxfile.py"))):
        return None
    starts, pytests = [], []
    for match in _MAKE_PYTHON_TEST.finditer(text):
        python, runner, args = match.groups()
        if runner == "unittest":
            starts.append((python, _discovery_start(args.split())))
        elif not _pytest_root_files(args.split()):
            pytests.append(match[0].lstrip("\t@").split())
    owed = dict.fromkeys(python for python, start in starts if start == "." and (python, "tests") not in starts)
    # Discovery from the root walks past a tests/ that is not a package. Whether it enters a link depends
    # on what is behind it, so a linked tests or __init__.py is owed too, and UNITTEST refuses it.
    if not owed or mode("tests")[:3] in ("", "100") or mode("tests/__init__.py").startswith("100"):
        return MAKE_TEST
    command = _unittest("tests", pytests) if pytests else UNITTEST
    return " && ".join([MAKE_TEST, *(command.replace("python3", python, 1) + " no-package" for python in owed)])


def _pytest_root_files(args):
    # Only skip flags that take no value. In "pytest -p plugin.py" there is no test target.
    targets = [arg for arg in args if not re.fullmatch(r"-[vqxs]+", arg)]
    return bool(targets) and all(re.fullmatch(r"(?:\./)*[\w.,-]+\.py(?:::[\w.,-]+)*", target) for target in targets)


def _discovery_start(args):
    """Where these unittest arguments discover its default test*.py, None if they select other tests."""
    if args and args[0].lower() == "discover":
        args = args[1:]
    elif any(not arg.startswith("-") for arg in args):
        return None
    found, names = {"-s": "."}, ["-s", "-p", "-t"]
    try:
        while args:  # Options and plain words set the same three values, and the last one counts.
            options, args = getopt.getopt(args, "vqfbs:p:t:")
            found.update(options)
            if args:
                found[names.pop(0)], *args = args
    except (getopt.GetoptError, IndexError):
        return None  # unittest refuses these itself.
    return None if "-p" in found else posixpath.normpath(found["-s"])


def _python_suite(files, fallback=None):
    if any(path in files and _ini_section(files[path], section) for path, section in _PYTEST_INI):
        return CONFIGURED_PYTEST
    raw = files.get("pyproject.toml", b"")
    if b"\0" in raw:
        return None
    try:
        data = tomllib.loads(raw.decode())
        tool = data.get("tool", {})
        if not isinstance(tool, dict):
            return None
        pytest = tool.get("pytest")
        if isinstance(pytest, dict) and isinstance(pytest.get("ini_options", {}), dict):
            return CONFIGURED_PYTEST
        project = data.get("project", {})
        if not fallback or not isinstance(project, dict) or _task_settings(tool):
            return None
    except (ValueError, RecursionError):
        return None
    for group in ("scripts", "gui-scripts"):
        entries = project.get(group, {})
        if not isinstance(entries, dict) or any(map(_OTHER_SUITE.search, entries)):
            return None
    for line in _commands(files.get("setup.cfg", b"").decode(errors="replace")):
        parts = line.split("=")
        if _TASK_SETTING.search(parts[0]) or any(_OTHER_SUITE.search(name.strip()) for name in parts[:-1]):
            return None
    return fallback()


def _task_settings(node):
    # Tool environments can nest tasks or scripts.
    if isinstance(node, dict):
        return any(_TASK_SETTING.fullmatch(key) or _task_settings(value) for key, value in node.items())
    return isinstance(node, list) and any(map(_task_settings, node))


_OTHER_SUITE = re.compile(r"(?:^|[./_-])(?i:test|spec|pytest|conftest|runtest|e2e|noxfile|runner|suite|dodo|tasks"
                          r"|(?:check|verify|run)(?:\b|_))|(?:Tests?|Specs?)\.")
_KEPT = (".gitignore", ".gitattributes", ".keep", ".gitkeep")
_PROJECT_FILES = {".python-version", "LICENSE", "pyproject.toml", "setup.cfg"}
_PROJECT_SUFFIXES = (".py", ".pyi", ".lock", ".md", ".rst", ".txt", ".html", ".jinja", ".jinja2", ".css",
                     ".svg", ".png", ".jpg", ".jpeg", ".ico", ".csv")
_DRIVER_ASSETS = (".service", ".timer", ".sh", ".version", ".toml", ".json")
_CONFTEST_ASSETS = (".service", ".timer", ".sh", ".version", ".env.example", ".conf", ".plist",
                    ".ttf", ".otf", ".woff", ".woff2")
_DEPLOY_FILES = ("Dockerfile", ".dockerignore", "docker-compose.yml", "docker-compose.yaml",
                 "compose.yml", "compose.yaml")
# `./...` passes over testdata, vendor and names that start with a dot or an underscore.
_GO_SOURCE = re.compile(r"(?!(?:testdata|vendor)/)(?:[^\W_][\w.-]*/)?[^\W_][\w.-]*\.go", re.ASCII)
# Go's internal/syslist includes retired targets. A final GOARCH also covers GOOS_GOARCH.
_GO_PLATFORM = re.compile(
    r"_(?:aix|android|darwin|dragonfly|freebsd|hurd|illumos|ios|js|linux|nacl|netbsd|openbsd|plan9|solaris|wasip1"
    r"|windows|zos|386|amd64|amd64p32|arm|armbe|arm64|arm64be|loong64|mips|mipsle|mips64|mips64le|mips64p32"
    r"|mips64p32le|ppc|ppc64|ppc64le|riscv|riscv64|s390|s390x|sparc|sparc64|wasm)(?:_test)?$")
# A build tag line or go.mod's ignore leaves tests out, and whether they belong is a guess.
_GO_BUILD_TAG = re.compile(rb"^(?:\xef\xbb\xbf)?[^\S\n]*//(?:go:build|[^\S\n]*\+build)\b", re.M)
_GO_TEST_FUNCTION = re.compile(rb"^func[ \t]+Test(?!Main\b|[a-z])\w*[ \t]*\(", re.M)
_PYTHON_TEST = re.compile(r"(?:tests/)?(?:test_\w+|\w+_test)\.py", re.ASCII)
_JS_SUFFIXES = (".js", ".cjs", ".mjs")
_JS_NAME = r"[^\W_][\w-]*"
# Node collects every module in test/, but only these names in the root and tests/.
_JS_TEST = re.compile(rf"(?:(?:tests?/)?(?:test|test-{_JS_NAME}|{_JS_NAME}[._-]test)|test/{_JS_NAME})\.[cm]?js",
                      re.ASCII)
_JS_RUNNER = r"(?:jest|vitest|mocha|ava|jasmine|cypress|playwright|bun|deno|tape)\b"
_JS_CONFIG = re.compile(rf"\b(?:{_JS_RUNNER}|karma\b|gruntfile\b|gulpfile\b)|\.(?:conf|config|cy)\.|rc\.[cm]?js$", re.I)
_JS_OTHER_IMPORT = re.compile(rf"""\b(?:from|require|import)(?:\s*\()?\s*['"]@?{_JS_RUNNER}""")


def is_python_test(path):
    return bool(_PYTHON_TEST.fullmatch(path))


def is_native_node(path):
    """Whether a project's plain `node --test` script already accounts for this file."""
    return path in ("package.json", "package-lock.json") or path.endswith(_JS_SUFFIXES)


def unittest_paths(paths, *, driver=None, conftest=None):
    """The files `flat_suite` reads to name the suite, none where another could hide."""
    if "go.mod" in paths:
        return _go_paths(paths)
    if driver is None:
        driver = DRIVER in paths
    if conftest is None:
        conftest = not driver and CONFTEST in paths
    if not conftest and any(path.endswith(_JS_SUFFIXES) for path in paths):
        return _js_paths(paths)
    modules = []
    for path in paths:
        name = posixpath.basename(path)
        if name in (*_KEPT, "py.typed"):
            continue
        if driver and name in ("pyproject.toml", "setup.cfg", "package.json", "package-lock.json",
                               "Cargo.toml", "tox.toml", "deno.json"):
            return None
        if conftest and path == "setup.cfg":
            return None
        if (is_python_test(path) or driver and path in (DRIVER, CONFTEST)
                or conftest and path in (CONFTEST, "pyproject.toml")):
            if (driver or conftest) and path != "pyproject.toml" and not path.startswith("tests/"):
                return None
            modules.append(path)
            continue
        if driver and path.endswith(_DRIVER_ASSETS):
            path = path.removeprefix("tests/")
        elif conftest and not path.startswith("tests/") and (
                path.endswith(_CONFTEST_ASSETS) or name in _DEPLOY_FILES
                or path.endswith(_JS_SUFFIXES) and not _JS_CONFIG.search(path)):
            pass
        elif path.startswith("tests/"):
            path = path.removeprefix("tests/")
            if path == "__main__.py" or not re.fullmatch(r"\w+\.py", path, re.ASCII):
                return None
        # A build file or another language can define tests without any test-shaped paths.
        elif path not in _PROJECT_FILES and not path.endswith(_PROJECT_SUFFIXES):
            return None
        if _OTHER_SUITE.search(path):
            return None
    if modules and "tests/__init__.py" in paths:
        modules.append("tests/__init__.py")
    elif len(set(map(posixpath.basename, modules))) < len(modules):
        return None  # Outside a package, pytest cannot import two modules with one name.
    return modules


def _go_paths(paths):
    sources = ["go.mod"]
    for path in paths:
        name = path.rpartition("/")[2]
        if path.count("/") > 1:
            return None
        if path in ("go.mod", "go.sum") or name in (*_KEPT, "LICENSE") or name.endswith((".md", ".rst")):
            continue
        if not _GO_SOURCE.fullmatch(path) or _GO_PLATFORM.search(name.partition(".")[0]):
            return None
        if not name.endswith("_test.go") and (_OTHER_SUITE.search(path) or "magefile" in path.lower()):
            return None
        sources.append(path)
    return sources if any(path.endswith("_test.go") for path in sources) else []


def _js_paths(paths):
    tests, sources = [], []
    for path in paths:
        if posixpath.basename(path) in _KEPT or path == "LICENSE":
            continue
        if _JS_TEST.fullmatch(path):
            tests.append(path)
            continue
        if _OTHER_SUITE.search(path) or re.search(rf"\b{_JS_RUNNER}", path, re.I):
            return None
        if path.endswith((".md", ".rst")):
            continue
        if not re.fullmatch(rf"(?:(?:src|lib)/)?{_JS_NAME}\.[cm]?js", path, re.ASCII):
            return None
        sources.append(path)
    # History checks folders separately. A source-only folder must not veto the whole tree.
    return tests + sources if tests else []


# Stay in a prefix of plain declarations. Searching later lines also finds imports
# inside comments, template strings and functions that need never run.
_JS_SPACE = re.compile(r"""(?:\s+|//[^\r\n\u2028\u2029]*|/\*.*?\*/|'use strict';|"use strict";)*""", re.S)
_JS_BINDING = r"(?:\w+|\{\s*\w+(?:\s*,\s*\w+)*(?:\s*,)?\s*\})"
_JS_MODULE = r"""('[./\w:-]+'|"[./\w:-]+")"""
_JS_DECL = re.compile(rf"(?:import\s+({_JS_BINDING})\s+from\s*{_JS_MODULE}"
                      rf"|const\s+({_JS_BINDING})\s*=\s*require\s*\(\s*{_JS_MODULE}\s*\))"
                      r"[ \t]*(?:;|$|[\r\n])", re.ASCII)


def _uses_node_test(path, text):
    start = 0
    while match := _JS_DECL.match(text, _JS_SPACE.match(text, start).end()):
        imported, esm, required, cjs = match.groups()
        if esm and path.endswith(".cjs") or cjs and path.endswith(".mjs"):
            return False
        if (esm or cjs)[1:-1] == "node:test":
            return re.search(r"\b(?:test|it|describe)\b", imported or required)
        start = match.end()


def _js_suite(sources):
    tests = {path for path in sources if _JS_TEST.fullmatch(path)}
    if not tests or len(tests) == len(sources):
        return None
    for path, raw in sources.items():
        text = raw.decode("utf-8-sig")
        if "\0" in text or not text.strip() or _JS_OTHER_IMPORT.search(text):
            return None
        if path in tests:
            if not _uses_node_test(path, text):
                return None
        elif "node:test" in text or re.search(r"(?<![\w.])(?:describe|it|test)\s*\(", text):
            return None  # The runner would miss this file.
    return _DIRECT_NODE_TEST


def _inert(node):
    return isinstance(node, ast.Pass) or (
        isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str))


def compiles(sources):
    """Whether Python accepts each module. Parsing alone misses a stray await or a repeated argument."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for path, source in sources.items():
                compile(source, path, "exec", dont_inherit=True)
    except (SyntaxError, ValueError, RecursionError):
        return False
    return True


def _pytest_argv(argv):
    match argv:
        case ast.List([ast.Attribute(ast.Name("sys"), "executable"), *args]):
            match args:
                case [ast.Constant("-m"), ast.Constant("pytest"), *_]:
                    return True
                case [ast.Constant("-B"), ast.Constant("-m"), ast.Constant("pytest"), *_]:
                    return True
    return False


def _runs_pytest(statement, previous):
    if not isinstance(statement, (ast.Expr, ast.Return, ast.Assign)):
        return False
    call = statement.value
    if isinstance(call, ast.Attribute) and call.attr == "returncode":
        call = call.value
    match call:
        case ast.Call(ast.Attribute(ast.Name("subprocess"), "run"), [argv]):
            match previous, argv:
                case ast.Assign([ast.Name(name)], value), ast.Name(arg) if name == arg:
                    # A keyword expression could still mutate the saved list before the call.
                    if any(isinstance(n, ast.Name) and n.id == name for k in call.keywords for n in ast.walk(k)):
                        return False
                    argv = value
            return _pytest_argv(argv)
    return False


def _pytest_driver(tree):
    # JoinedStr also holds Constant nodes for the text between substitutions.
    literals = {child.value for node in ast.walk(tree) if not isinstance(node, ast.JoinedStr)
                for child in ast.iter_child_nodes(node) if isinstance(child, ast.Constant)}
    if not {"AK_ONLY", "AK_RAN", "AK_FAILED"} <= literals:
        return None
    # A saved list counts only in the very next statement of this same block.
    for node in ast.walk(tree):
        for _, body in ast.iter_fields(node):
            if isinstance(body, list) and body and isinstance(body[0], ast.stmt):
                previous = None
                for statement in body:
                    if _runs_pytest(statement, previous):
                        return PYTEST_DRIVER
                    previous = statement


def _fixture_decorator(node):
    if isinstance(node, ast.Call):
        node = node.func
    match node:
        case ast.Attribute(ast.Name("pytest"), "fixture"):
            return True
    return False


def _binds_pytest(node):
    pending = [node]
    while pending:
        cur = pending.pop()
        if isinstance(cur, ast.Name) and cur.id == "pytest" and not isinstance(cur.ctx, ast.Load):
            return True
        if (isinstance(cur, ast.Attribute) and isinstance(cur.value, ast.Name)
                and cur.value.id == "pytest" and not isinstance(cur.ctx, ast.Load)):
            return True
        if isinstance(cur, ast.Import):
            if any((a.asname or a.name.split(".")[0]) == "pytest" and not (a.name == "pytest" and a.asname is None)
                   for a in cur.names):
                return True
        if isinstance(cur, ast.ImportFrom):
            if any(a.name == "*" or (a.asname or a.name) == "pytest" for a in cur.names):
                return True
        if isinstance(cur, ast.Global) and "pytest" in cur.names:
            return True
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if cur.name == "pytest":
                return True
            if any(isinstance(n, ast.Global) and "pytest" in n.names for n in ast.walk(cur)):
                return True
            pending.extend(child for child in ast.iter_child_nodes(cur) if not isinstance(child, ast.stmt))
            continue
        if isinstance(cur, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar, ast.MatchMapping)):
            if getattr(cur, "name", None) == "pytest" or getattr(cur, "rest", None) == "pytest":
                return True
        pending.extend(ast.iter_child_nodes(cur))
    return False


def _pytest_conftest(tree):
    imported = False
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name == "pytest" and alias.asname is None:
                    imported = True
                elif (alias.asname or alias.name.split(".")[0]) == "pytest":
                    imported = False
            continue
        if imported and isinstance(stmt, ast.FunctionDef) and not _binds_pytest(stmt):
            if any(_fixture_decorator(dec) for dec in stmt.decorator_list):
                return True
        if _binds_pytest(stmt):
            imported = False
    return False


def _offers_load_tests(path, source):
    # Pytest ignores this hook, so tests only it adds would never run. Unittest discovery looks for it
    # in tests/ itself: a folder below would need an __init__.py, which `unittest_paths` declines.
    if path != "tests/__init__.py" and not re.fullmatch(r"tests/test\w*\.py", path):
        return False
    return any(name.get_name() == "load_tests" and (name.is_assigned() or name.is_imported())
               for name in symtable.symtable(source, path, "exec").get_symbols())


def flat_suite(sources):
    if "go.mod" in sources:
        if re.search(rb"^[ \t]*ignore\b", sources["go.mod"], re.M) or any(map(_GO_BUILD_TAG.search, sources.values())):
            return None
        if any(_GO_TEST_FUNCTION.search(raw) for path, raw in sources.items() if path.endswith("_test.go")):
            return GO_TEST
        return None
    commands = set()
    try:
        if DRIVER in sources:
            if any(map(is_python_test, sources)) and compiles(sources):
                return _pytest_driver(ast.parse(sources[DRIVER]))
            return None
        if CONFTEST in sources:
            if "pyproject.toml" in sources:
                tool = tomllib.loads(sources["pyproject.toml"].decode()).get("tool", {})
                if not isinstance(tool, dict) or "pytest" in tool:
                    return None
            python = {path: source for path, source in sources.items() if path != "pyproject.toml"}
            if any(map(is_python_test, python)) and compiles(python):
                if _pytest_conftest(ast.parse(sources[CONFTEST])):
                    hooked = any(_offers_load_tests(path, source) for path, source in python.items())
                    return f"{PYTEST} && {UNITTEST}" if hooked else PYTEST
            return None
        if any(path.endswith(_JS_SUFFIXES) for path in sources):
            return _js_suite(sources)
        for path, source in sources.items():
            body = ast.parse(source).body
            if path == "tests/__init__.py":
                if not all(map(_inert, body)):
                    return None
            elif _test_cases(body):
                if path.startswith("tests/test_") and path.count("/") == 1:
                    commands.add(UNITTEST)
                elif path.startswith("test_") and "/" not in path:
                    commands.add(ROOT_UNITTEST)
                else:
                    return None  # UNITTEST discovers only test*.py under tests/ or the root.
            elif _test_functions(body):
                commands.add(PYTEST)
            else:
                return None
    except (SyntaxError, ValueError, RecursionError):
        return None
    if commands == {ROOT_UNITTEST, UNITTEST}:
        if "tests/__init__.py" in sources:
            # Root discovery enters a tests/ package directly, so verify both groups in one pass.
            return ROOT_TESTS_UNITTEST
        # Root discovery walks past a non-package tests/, so verify both roots separately.
        return f"{ROOT_UNITTEST} && {UNITTEST}"
    return commands.pop() if len(commands) == 1 else None


_COLLECTION_NAMES = {"*", "load_tests", "pytestmark", "pytest_plugins", "setup_module", "teardown_module",
                     "setup_function", "teardown_function"}


def _test_functions(body):
    names = set()
    for node in body:
        if _inert(node):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for item in node.names:
                for name in (item.name.split(".")[-1], item.asname or item.name.split(".")[0]):
                    if name.startswith(("test", "Test", "__")) or name in _COLLECTION_NAMES:
                        return False
            continue
        if (not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_")
                or node.name in names or node.decorator_list or any(ast.iter_child_nodes(node.args))):
            return False
        # An annotation can rebind a previous test while the module loads.
        if node.returns and not (isinstance(node.returns, ast.Constant) and node.returns.value is None):
            return False
        # A nested assertion may belong to a helper or a branch that never runs.
        if not any(isinstance(stmt, ast.Assert) and not isinstance(
                stmt.test, (ast.Constant, ast.Tuple, ast.List, ast.Set, ast.Dict)) for stmt in node.body):
            return False
        if any(isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) for n in ast.walk(node)):
            return False
        names.add(node.name)
    return bool(names)


def _test_cases(body):
    # Accept only bindings we can account for. A later assignment or even a
    # second definition can silently remove tests before the loader sees them.
    imports, classes = {}, set()
    for node in body:
        if _inert(node):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            prefix = ""
            if isinstance(node, ast.ImportFrom):
                prefix = "." * node.level + (node.module or "") + "."
            for item in node.names:
                name = item.asname or item.name.split(".")[0]
                origin = prefix + (item.name if item.asname else name)
                if (name in classes or name in ("*", "load_tests") or name.startswith(("__", "test"))
                        or name.startswith("Test") and origin != "unittest.TestCase"
                        or origin.startswith("pytest")
                        or name in imports and imports[name] != origin):
                    return False
                imports[name] = origin
        elif isinstance(node, ast.ClassDef):
            if (node.name in imports or node.name in classes or node.name == "load_tests"
                    or node.name.startswith("__") or not _test_case(node, imports)):
                return False
            classes.add(node.name)
        elif not (isinstance(node, ast.If) and not node.orelse
                  and ast.unparse(node.test) == "__name__ == '__main__'"):
            return False
    return bool(classes)


def _test_case(cls, imports):
    if cls.keywords or cls.decorator_list or len(cls.bases) != 1:
        return False
    base = ast.unparse(cls.bases[0])
    if not (base == "unittest.TestCase" and imports.get("unittest") == "unittest"
            or base == "TestCase" and imports.get("TestCase") == "unittest.TestCase"):
        return False
    names = set()
    for node in cls.body:
        if _inert(node):
            continue
        if (not isinstance(node, ast.FunctionDef) or node.name in names or node.name.startswith("__")
                or node.name in ("run", "_callTestMethod")):
            return False
        if node.name.startswith("test") and any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(node)):
            return False  # Calling a generator does not run its assertions.
        if node.decorator_list and not (node.name in ("setUpClass", "tearDownClass")
                                        and list(map(ast.unparse, node.decorator_list)) == ["classmethod"]):
            return False
        names.add(node.name)
    return any(name.startswith("test") for name in names)


class _Ini(configparser.RawConfigParser):
    # Only a comment may follow a section header. Keep option names case-sensitive.
    SECTCRE = re.compile(r"\[(?P<header>[^#;]+)\]\s*(?:[#;].*)?$")
    optionxform = staticmethod(str)


def _ini_section(raw, section):
    # configparser also accepts indented headers, which pytest refuses.
    header = rf"^\[{re.escape(section)}\][ \t]*(?:[#;].*)?\r?$".encode()
    if b"\0" in raw or not re.search(header, raw, re.M):
        return False
    ini = _Ini()
    try:
        ini.read_string(raw.decode())
    except (ValueError, configparser.Error):
        return False
    return ini.has_section(section)


def _commands(text):
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            yield line


def _with_npm_test(shells, raw, mode):
    """These shell commands and the package's test, which replaces the only one if it is that very command."""
    try:
        package = json.loads(raw.decode("utf-8-sig"))
        test = package["scripts"]["test"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return shells
    if not isinstance(test, str) or "\0" in test:
        return shells
    # npm appends arguments to the script. Even a trailing newline can start another command.
    native = test.strip(" \t") == "node --test"
    # npm stays the entry point to a shell runner: a pretest may create what it needs.
    if ((native or shells == [test]) and "workspaces" not in package
            and "config" not in package and not mode(".npmrc")):
        return [NODE_TEST, *shells] if native else ["npm test"]
    # npm init supplies an echo followed by exit 1.
    placeholder = r"(?:(?:echo|printf)\b[^;&|]*(?:(?:&&|;)\s*exit\s+\d+)?|exit\s+\d+|true|false|:);?"
    if any(not re.fullmatch(placeholder, line) for line in _commands(test)):
        return ["npm test", *shells]
    return shells
