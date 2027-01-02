"""Indirect test candidates from filename patterns, file names and changed identifiers in Git trees.

`round_tests.chosen` can require one cheap match from `removed_references` or `call_references` on a sharded review.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
import ast, fnmatch, hashlib, math, posixpath, re, subprocess, warnings
from itertools import chain, islice
from operator import itemgetter
from pathlib import PurePosixPath

from . import alike_tests, config, gitcall, local_objects, record, suite_maintenance

MAX_CHANGED, MAX_TESTS, MAX_BYTES = 4_096, 20_000, 64 * 1024 * 1024
MAX_PATTERNS_PER_BLOB, MAX_COMBINATIONS, MAX_OUTPUT = 64, 200_000, 64
MAX_CHANGE_BYTES, MAX_QUERY_TERMS, MAX_HITS = 4 * 1024 * 1024, 50_000, 500_000
MAX_VOCABULARY, MAX_NAME_PATTERNS = 250_000, 4_096
_LOOKUP_BATCH, _LOOKUP_BYTES, _SIZE_BATCH = 500, 64 * 1024, 1_000
_READ_BATCH_OIDS, _READ_BATCH_BYTES = 512, 4 * 1024 * 1024
_NAME = re.compile(rb"\b" + alike_tests.WORD.pattern)
_CALL = re.compile(rb"(" + _NAME.pattern + rb")(?:\.|::)(" + alike_tests.WORD.pattern + rb")[ \t]*\(")
_DOT = re.compile(r"^(?:\./)+")
_QUOTED = re.compile(
    rb"""(['"`])(?=[A-Za-z0-9._/*+@~=, -]{0,255}\.)(?=[A-Za-z0-9._/*+@~=, -]{0,255}\*)"""
    rb"""([A-Za-z0-9._/*+@~=,-][A-Za-z0-9._/*+@~=, -]{0,254}[A-Za-z0-9._/*+@~=,-])(?=\1)"""
)
_NAME_PATTERN = re.compile(r"[^/]*\.[A-Za-z0-9]{2,}")
_MODULE_NAME = re.compile(rb"[A-Za-z0-9_][A-Za-z0-9._-]*")
_FILENAME_TOKEN = re.compile(rb"(?<!\.)\.*[A-Za-z0-9_][A-Za-z0-9._-]*")
_ASCII_WORD = re.compile(rb"[A-Za-z0-9_]+")
_QUOTED_NAME = re.compile(rb"""(['"`])([A-Za-z0-9_][A-Za-z0-9._-]*+)(?=\1)""")
_ASSIGNMENT = re.compile(rb"(?<![.\w-])([A-Za-z_]\w*+)[ \t]*+=[ \t]*+([A-Za-z_]\w*+)(?![.\w])")
_ARGUMENT = re.compile(rb"""(?<![\\\w-])(['"`])([.-]*+\w[\w.-]*+)\1(?![\w-])""")
_COMMA = re.compile(rb"\s*+,\s*+")
_FRAGMENT = re.compile(rb"""(['"`])(?=[A-Za-z ]{5,256}\1)([A-Za-z]++(?: [A-Za-z]++){2,})(?=\1)""")
_TEMPLATE = re.compile(rb"""(?=((['"`])[^'"`\r\n]*+\2))""")
_ONE_VALUE = re.compile(rb"([^{}]*+)\{[A-Za-z_]\w*+\}([^{}]*+)")
_MODULE_LINE = re.compile(
    rb"""^[ \t]*+(?:(?:import|export)[ \t]++([^\r\n]{1,4})|import[*{'"])""", re.MULTILINE)


def _relative(path):
    return (isinstance(path, str) and "\0" not in path
            and all(part not in ("", ".", "..") for part in path.split("/")))


def _chunks(items, weight, max_count, max_weight):
    batch, total = [], 0
    for item in items:
        size = weight(item)
        if batch and (len(batch) >= max_count or total + size > max_weight):
            yield batch
            batch, total = [], 0
        batch.append(item)
        total += size
    if batch:
        yield batch


def _lookup_batches(names):
    selected, groups = set(names), {}
    for name in names:
        depth = sum(str(parent) in selected for parent in PurePosixPath(name).parents)
        groups.setdefault(depth, []).append(name)
    for group in groups.values():
        yield from _chunks(group, lambda name: len(name.encode()), _LOOKUP_BATCH, _LOOKUP_BYTES)


def _lookup(git, empty, tree, paths):
    blobs = {}
    for batch in _lookup_batches(paths):
        found = suite_maintenance._blobs(git, empty, tree, batch)
        if found is None or not found.keys() <= set(batch):
            raise ValueError("unavailable tree entries")
        if not all(local_objects._oid(oid, len(tree)) for oid in found.values()):
            raise ValueError("invalid blob id")
        blobs.update(found)
    return blobs


def _blob_sizes(git, oids):
    sizes, total = {}, 0
    for batch in _chunks(oids, lambda _: 1, _SIZE_BATCH, _SIZE_BATCH):
        res = git("cat-file", "--batch-check", input="".join(f"{o}\n" for o in batch).encode("ascii"))
        lines = res.stdout[:-1].split(b"\n") if res.stdout.endswith(b"\n") else ()
        if res.returncode or res.stderr or len(lines) != len(batch):
            return None
        for oid, raw in zip(batch, lines):
            parts = raw.decode("ascii").split(" ")
            if len(parts) != 3 or parts[0] != oid or parts[1] != "blob" or not parts[2].isdecimal():
                return None
            if (total := total + (size := int(parts[2]))) > MAX_BYTES:
                return None
            sizes[oid] = size
    return sizes


def _empty_tree(tree):
    return (hashlib.sha1 if len(tree) == 40 else hashlib.sha256)(b"tree 0\0")


def _available(checkout, tree, names):
    """Prove every alert file in the integrated tree without reading its contents."""
    digest = _empty_tree(tree)
    try:
        with local_objects.reader(checkout, digest.name) as (git, matches_format):
            if not matches_format():
                return False
            files = _lookup(git, digest.hexdigest(), tree, names)
            return (files.keys() == set(names)
                    and _blob_sizes(git, dict.fromkeys(files.values())) is not None)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except (config.Error, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False


def _read_blobs(git, batch, sizes):
    res = git("cat-file", "--batch", input="".join(f"{o}\n" for o in batch).encode("ascii"))
    if res.returncode or res.stderr:
        return None
    data, pos, found = res.stdout, 0, []
    for oid in batch:
        head = f"{oid} blob {sizes[oid]}\n".encode("ascii")
        end = pos + len(head) + sizes[oid]
        if not data.startswith(head, pos) or data[end:end + 1] != b"\n":
            return None
        found.append((oid, data[pos + len(head):end]))
        pos = end + 1
    return found if pos == len(data) else None


def _contents(git, sizes, cached):
    for oid in sizes:
        if oid in cached:
            yield oid, cached[oid]
    missing = (oid for oid in sizes if oid not in cached)
    for batch in _chunks(missing, sizes.__getitem__, _READ_BATCH_OIDS, _READ_BATCH_BYTES):
        if (blobs := _read_blobs(git, batch, sizes)) is None:
            raise ValueError("unavailable blobs")
        yield from blobs


def _words(blob):
    if b"\0" in blob:
        return
    for match in re.finditer(rb"\w+", blob):
        word = match[0].lower()
        yield word
        if b"_" in word:
            for part in re.finditer(rb"[a-z0-9]+", word):
                yield part[0]


class _GitPath(str):
    """Round-trip gitcall.git_bytes names through the tree reader's name.encode()."""

    def encode(self, encoding="utf-8", errors="surrogateescape"):
        return super().encode(encoding, errors)


def _change_blobs(git, oids, budget):
    # Read each object once, but charge for every path that will scan it.
    sizes = _blob_sizes(git, dict.fromkeys(oids))
    if sizes is None:
        raise ValueError("unavailable change")
    if sum(sizes[oid] for oid in oids) > budget:
        return None
    return dict(_contents(git, sizes, {}))


def _query(git, empty, base_tree, tree, changed, allow_change_limit=False):
    changed = list(map(_GitPath, changed))
    if any(len(path.encode()) > 4096 for path in changed):
        raise ValueError("oversized Git path")
    before = _lookup(git, empty, base_tree, changed)
    after = _lookup(git, empty, tree, changed)
    if before.keys() | after.keys() != set(changed):
        raise ValueError("missing changed files")
    if (blobs := _change_blobs(git, [*before.values(), *after.values()], MAX_CHANGE_BYTES)) is None:
        if allow_change_limit:
            return None, None, "change-bytes"
        raise ValueError("excessive change")
    query = Counter()
    for path in changed:
        # A move between files must not cancel out.
        delta = Counter()
        for files, sign in ((before, -1), (after, 1)):
            if path not in files:
                continue
            for word in _words(blobs[files[path]]):
                if 3 <= len(word) <= 107:
                    delta[word] += sign
                    if len(delta) > MAX_VOCABULARY:
                        raise ValueError("excessive change vocabulary")
        for word, count in delta.items():
            if count:
                query[word] += abs(count)
                if len(query) > MAX_QUERY_TERMS:
                    raise ValueError("excessive query")
    return query, blobs, None


def _rank(query, hits, lengths):
    total = len(lengths)
    scores = defaultdict(list)
    for word, names in hits.items():
        if 2 * len(names) < total:
            weight = math.log((total + 1) / (len(names) + 1)) ** 2 * math.log1p(query[word])
            for name in names:
                scores[name].append(weight)
    return sorted(scores, key=lambda name: (-math.fsum(scores[name]) / (20 + lengths[name]) ** 0.35, name))


def _patterns(blob, extra=0):
    limit = MAX_PATTERNS_PER_BLOB + extra
    found = []
    for match in _QUOTED.finditer(blob):
        pat = match[2].decode("ascii")
        if _relative(pat) and pat not in found:
            found.append(pat)
            if len(found) >= limit:
                break
    return found


def _matches_any(pats, changed, local, remaining):
    for pat in pats:
        for target in (changed if "/" in pat else local):
            if remaining <= 0:
                return None, 0
            remaining -= 1
            if fnmatch.fnmatchcase(target, pat):
                return True, remaining
    return False, remaining


def _collect_paths(items, limit):
    if isinstance(items, (str, bytes, bytearray)) or not isinstance(items, Iterable):
        return None
    raw = list(islice(items, limit + 1))
    if len(raw) > limit:
        return None
    try:
        if not all(_relative(p) and len(p) <= 4096 and len(_GitPath(p).encode()) <= 4096 for p in raw):
            return None
    except UnicodeEncodeError:
        return None
    return list(dict.fromkeys(raw))


def _changed_tokens(changed):
    wanted = set()
    for path in changed:
        base = posixpath.basename(path)
        for name in (base, posixpath.splitext(base)[0]):
            raw = name.encode("ascii", "replace").lower()
            if _FILENAME_TOKEN.fullmatch(raw):
                wanted.add(raw)
    return wanted, {name for name in wanted if _ASCII_WORD.fullmatch(name)}


def _names_any(blob, wanted, words):
    for match in _FILENAME_TOKEN.finditer(blob):
        token = match[0].lower()
        if token in wanted or (token.startswith(b".") and token.lstrip(b".") in wanted):
            return True
        if words and (b"." in token or b"-" in token):
            if any(part[0] in words for part in _ASCII_WORD.finditer(token)):
                return True
    return False


def affected(checkout, tree, paths, changed):
    """Regular files in `tree` from `paths` that changed or explicitly name or match `changed`,
    or None if the tree, inputs or bounded scan cannot be verified."""
    if (not local_objects._oid(tree)
            or (path_list := _collect_paths(paths, MAX_TESTS)) is None
            or (changed_list := _collect_paths(changed, MAX_CHANGED)) is None):
        return None
    digest = _empty_tree(tree)
    empty = digest.hexdigest()
    path_set, changed_set = set(path_list), set(changed_list)
    try:
        with local_objects.reader(checkout, digest.name) as (git, matches_format):
            if not matches_format():
                return None
            if not path_list:
                return set() if suite_maintenance._blobs(git, empty, tree, []) == {} else None
            files = _lookup(git, empty, tree, list(map(_GitPath, path_list)))
            if files.keys() != path_set:
                return None
            if not changed_list:
                return set()
            matched = path_set & changed_set
            by_blob = defaultdict(list)
            for path in path_list:
                if path not in matched:
                    by_blob[files[path]].append(path)
            if not by_blob:
                return matched
            if (sizes := _blob_sizes(git, by_blob)) is None:
                return None
            wanted, words = _changed_tokens(changed_list)
            basenames = list(dict.fromkeys(posixpath.basename(p) for p in changed_list))
            remaining = MAX_COMBINATIONS
            for oid, blob in _contents(git, sizes, {}):
                if b"\0" in blob or (wanted and _names_any(blob, wanted, words)):
                    matched.update(by_blob[oid])
                    continue
                if not (pats := _patterns(blob, 1)):
                    continue
                if len(pats) > MAX_PATTERNS_PER_BLOB:
                    matched.update(by_blob[oid])
                    continue
                hit, remaining = _matches_any(pats, changed_list, basenames, remaining)
                if hit is None:
                    return None
                if hit:
                    matched.update(by_blob[oid])
            return matched
    except (gitcall.Stopped, record.StopRequested):
        raise
    except (config.Error, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError):
        return None


def matches(checkout, tree, times, changed_paths, excluded=()):
    """Timed existing regular test files in `tree` whose filename `patterns` match `changed_paths`,
    whose `references` name one by a rare identifier, and whose `basenames` hold a rare filename
    pattern matching one in another directory, each in (seconds, name) order once each; None when
    unavailable or over bounds, but only `basenames` is empty when over its own."""
    return _scan(checkout, tree, times, changed_paths, excluded, None)


def impact(checkout, base_tree, tree, times, changed_paths, *, require_files=False,
           allow_change_limit=False):
    """Pattern matches and ranked tests for all regular-file edits between two known trees.

    Binary blobs (containing NUL) contribute no words. Return None if unavailable or over bounds.
    With require_files, every unchanged timing name must be a regular file in tree. With
    allow_change_limit, exceeding MAX_CHANGE_BYTES returns {"limited": "change-bytes"} after
    validating changed and unchanged blob sizes without reading contents.
    """
    if not isinstance(base_tree, str) or not local_objects._oid(base_tree := base_tree.lower()):
        return None
    return _scan(checkout, tree, times, changed_paths, (), base_tree, require_files, allow_change_limit)


def _scan(checkout, tree, times, changed_paths, excluded, base_tree,
          require_files=False, allow_change_limit=False):
    if (not isinstance(tree, str) or not local_objects._oid(tree := tree.lower())
            or not isinstance(times, Mapping)
            or isinstance(changed_paths, (str, bytes, bytearray))
            or not isinstance(changed_paths, Iterable)):
        return None
    raw_changed = list(islice(changed_paths, MAX_CHANGED + 1))
    if len(raw_changed) > MAX_CHANGED:
        return None
    digest = _empty_tree(tree)
    empty = digest.hexdigest()
    if base_tree is not None:
        if len(base_tree) != len(tree) or empty in (tree, base_tree):
            return None
        if not all(map(_relative, raw_changed)):
            return None
    else:
        raw_changed = filter(_relative, raw_changed)
    result = {"patterns": [], **({"references": [], "basenames": []} if base_tree is None else {"related": []})}
    if not (changed := list(dict.fromkeys(raw_changed))) and not require_files:
        return result
    raw_skip = [p for p in (excluded or ()) if isinstance(p, str)]
    skip = set(changed) | set(raw_skip) | {_DOT.sub("", p) for p in raw_skip if len(p) <= 4096}
    by_path, count = defaultdict(list), 0
    for scanned, (name, raw) in enumerate(times.items(), 1):
        if scanned > MAX_TESTS * 5:
            return None
        if not isinstance(name, str) or len(name) > 4096 or name in skip:
            continue
        path = _DOT.sub("", name)
        if (path not in skip and suite_maintenance._file(path)
                and len(path.encode()) <= 4096 and record.finite_number(raw) and raw >= 0):
            count += 1
            if count > MAX_TESTS:
                return None
            by_path[path].append((float(raw), name))
    if not by_path and base_tree is None:
        return result
    try:
        with local_objects.reader(checkout, digest.name) as (git, matches_format):
            if not matches_format():
                return None
            if tree == empty:
                return result
            query, cached, limited = None, {}, None
            if base_tree is not None:
                query, cached, limited = _query(git, empty, base_tree, tree, changed, allow_change_limit)
            files = _lookup(git, empty, tree, by_path)
            if require_files and times.keys() - skip != files.keys():
                return None
            if limited:
                return ({"limited": limited}
                        if _blob_sizes(git, dict.fromkeys(files.values())) is not None else None)
            return _evaluate(git, files, by_path, changed, query, cached)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except (config.Error, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None


def _stems(changed):
    """Map each unique identifier (basename without the final extension) to its changed path."""
    stems = defaultdict(list)
    for path in changed:
        stem = posixpath.splitext(posixpath.basename(path))[0].encode("ascii", "replace")
        stems[stem].append(path)
    return {stem: paths[0] for stem, paths in stems.items() if len(paths) == 1 and alike_tests.WORD.fullmatch(stem)}


def _valid_paths(paths, limit, check):
    try:
        return (isinstance(paths, list) and len(paths) <= limit
                and all(isinstance(p, str) and len(p) <= 4096 and check(p)
                        and len(_GitPath(p).encode()) <= 4096 for p in paths))
    except UnicodeEncodeError:
        return False


def _reference_paths(edited, readers, edit_check=suite_maintenance._file):
    if not _valid_paths(edited, MAX_CHANGED, edit_check) or not _valid_paths(readers, MAX_OUTPUT, suite_maintenance._file):
        return None
    edited = set(edited)
    return edited, [p for p in dict.fromkeys(readers) if p not in edited]


def _reference_blobs(checkout, before, after, targets, readers):
    """Regular text edits for `targets` and unchanged regular text for `readers` in both trees."""
    if not local_objects._oid(before) or not local_objects._oid(after, len(before)):
        return None
    digest = _empty_tree(before)
    try:
        with local_objects.reader(checkout, digest.name) as (git, matches_format):
            if not matches_format():
                return None
            paths = [*targets, *readers]
            old = _lookup(git, digest.hexdigest(), before, paths)
            new = _lookup(git, digest.hexdigest(), after, paths)
            pairs = {p: (old[p], new[p]) for p in targets if p in old and p in new}
            same = {p: old[p] for p in readers if p in old and old[p] == new.get(p)}
            oids = [oid for pair in pairs.values() for oid in pair]
            blobs = _change_blobs(git, oids + list(same.values()), MAX_CHANGE_BYTES)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except (config.Error, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError):
        return None
    if blobs is None:
        return None
    edits = {p: (blobs[left], blobs[right]) for p, (left, right) in pairs.items()
             if left != right and b"\0" not in blobs[left] and b"\0" not in blobs[right]}
    return edits, {p: blobs[oid] for p, oid in same.items() if b"\0" not in blobs[oid]}


def removed_references(checkout, before, after, edited, readers):
    """Unchanged readers naming an edited stem and one of its lost identifiers on one line.
    Return paths in proposal order, or None for unavailable or excessive inputs."""
    if (paths := _reference_paths(edited, readers)) is None:
        return None
    edited, readers = paths
    stems = _stems(edited)
    if (files := _reference_blobs(checkout, before, after, list(stems.values()), readers)) is None:
        return None
    raw_edits, same = files
    lost = {}
    for stem, path in stems.items():
        if path in raw_edits:
            left, right = raw_edits[path]
            names = set(_NAME.findall(left)) - set(_NAME.findall(right)) - {stem}
            if names:
                lost[stem] = names
    found, remaining = [], MAX_COMBINATIONS
    for path, blob in same.items():
        for line in blob.split(b"\n"):
            words = set(_NAME.findall(line))
            stems = lost.keys() & words
            # isdisjoint walks the smaller set. Charge before checking any stem on this line.
            remaining -= sum(min(len(words), len(lost[stem])) for stem in stems)
            if remaining < 0:
                return None
            if any(not words.isdisjoint(lost[stem]) for stem in stems):
                found.append(path)
                break
    return found


def call_references(checkout, before, after, edited, timed, readers):
    """The sole reader of an edited test covering every distinct module call its peers make."""
    if (paths := _reference_paths(edited, readers)) is None:
        return None
    edited, peers = paths
    stems = _stems(edited)
    if len(peers) < 2 or timed.isdisjoint(stems.values()) or timed.issuperset(stems.values()):
        return []
    if (files := _reference_blobs(checkout, before, after, list(stems.values()), peers)) is None:
        return None
    raw_edits, same = files
    tests = {stem for stem, path in stems.items() if path in raw_edits and path in timed}
    qualifiers = {stem for stem, path in stems.items() if path in raw_edits and path not in timed}
    if not tests or not qualifiers:
        return []
    calls, remaining = {}, MAX_COMBINATIONS
    for path, blob in same.items():
        if not any(word[0] in tests for word in _NAME.finditer(blob)):
            continue
        pairs = set()
        for match in _CALL.finditer(blob):
            if match[1] in qualifiers:
                pairs.add(match.groups())
                if len(pairs) > remaining:
                    return None
        if pairs:
            calls[path] = pairs
            remaining -= len(pairs)
    if len(calls) < 2:
        return []
    union = set().union(*calls.values())
    covering = [path for path, pairs in calls.items() if pairs == union]
    return covering if len(covering) == 1 else []


def _syntax(body):
    # Python prints a warning for an odd escape in code ak only reads.
    with warnings.catch_warnings(action="ignore"):
        return ast.parse(body)


def _methods(body):
    """The syntax of each top-level class's methods other than its tests."""
    found = defaultdict(list)
    for owner in _syntax(body).body:
        if isinstance(owner, ast.ClassDef):
            for node in owner.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("test"):
                    # A property and its setter share a name.
                    found[owner.name, node.name].append(ast.dump(node))
    return found


def _bound(node):
    """Each `(name, module)` a node itself binds: None for what is no plain import, "*" for any name."""
    match node:
        case ast.Import(names):
            return [(name.asname or name.name.partition(".")[0], name.name) for name in names]
        case ast.ImportFrom(names=names):
            return [(name.asname or name.name, None) for name in names]
        case ast.alias():
            return []
        case (ast.Name(name, ast.Store() | ast.Del()) | ast.arg(name)
              | ast.AST(name=str(name)) | ast.AST(rest=str(name))):
            return [(name, None)]
    return []


def _outside(node):
    """The parts of a node with a scope of its own that run where it stands. None for any other node."""
    match node:
        case ast.ClassDef():
            return [*node.decorator_list, *node.bases, *node.keywords]
        case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.Lambda():
            # Each child of `args` is a default or an `arg`, whose own child is its annotation.
            parts = [[part] if isinstance(part, ast.expr) else ast.iter_child_nodes(part)
                     for part in ast.iter_child_nodes(node.args)]
            return [*getattr(node, "decorator_list", ()), *chain(*parts), *filter(None, [getattr(node, "returns", None)])]
        case ast.ListComp() | ast.SetComp() | ast.DictComp() | ast.GeneratorExp():
            return [node.generators[0].iter]


def _alias_methods(tree, alias):
    """Each `alias.Class.method` read in `tree` as `(modules, class, method)`, where `modules` holds every
    module the alias can be there, and None if it can be anything else. This goes in the order code runs.

    A scope is `(bindings, since, is_class)`. Of its `(module, sure)` bindings, a sure one always runs and
    so ends those before it. Code inside can run at any time after index `since`, so it sees all from there."""
    found, later, done = [], [], set()
    anytime = None, None    # bound from elsewhere, now or later, so no binding after it is sure

    def possible(scopes):
        modules = set()
        for bindings, since, is_class in reversed(scopes):
            start = max((i for i, (_, sure) in enumerate(bindings[:since]) if sure), default=None)
            modules.update(module for module, _ in bindings[start:])
            # A function's own name is never an outer one. A class's is until bound, and can then be the module's.
            if (start is not None) if is_class else (modules and not scopes[-1][2]):
                break
        return frozenset(modules)

    def read_inside(node, scopes, sure):
        # A value runs before the target it is for, and a comprehension's loops before what it makes.
        value = getattr(node, "iter", None) or getattr(node, "value", None)
        for child in sorted(ast.iter_child_nodes(node),
                            key=lambda child: (not isinstance(child, ast.comprehension), child is not value)):
            if child not in done:
                read(child, scopes, sure)

    def read(node, scopes, sure):
        bindings = scopes[-1][0]
        if (outside := _outside(node)) is not None:
            for part in outside:
                read(part, scopes, False)
            done.update(outside)
            for part in ast.walk(node):
                match part:
                    case ast.Global(names) if alias in names:
                        scopes[0][0].append(anytime)
                    case ast.Nonlocal(names) if alias in names:
                        for around, _, _ in scopes[1:]:
                            around.append(anytime)
                    case ast.NamedExpr(ast.Name(name)) if name == alias and hasattr(node, "generators"):
                        bindings.append(anytime)
            # Nothing in here sees the names of a class around it.
            inside = [(around, len(around) if since is None else since, False)
                      for around, since, is_class in scopes if not is_class]
            inside.append(([], None, isinstance(node, ast.ClassDef)))
            if isinstance(node, (ast.ClassDef, ast.ListComp, ast.SetComp, ast.DictComp)):
                read_inside(node, inside, True)
            else:
                later.append((node, inside))
        match node:
            case ast.Attribute(ast.Attribute(ast.Name(name), owner), method, ast.Load()) if name == alias:
                found.append((possible(scopes), owner, method))
            case ast.Global(names) | ast.Nonlocal(names) if alias in names:
                bindings.append(anytime)
        for name, module in _bound(node):
            if name in (alias, "*"):
                bindings.append((module, sure and name == alias and anytime not in bindings))
        if outside is None:
            # Anything in another kind of statement or expression can be skipped.
            read_inside(node, scopes, sure and isinstance(node, (ast.Assign, ast.Tuple, ast.List, ast.Starred)))

    read_inside(tree, [([], None, False)], True)
    # A function runs once what surrounds it has been read.
    for node, scopes in later:
        read_inside(node, scopes, True)
    return found


def method_references(checkout, before, after, edited, readers):
    """The only edited Python file with a changed or removed class method that unchanged readers
    can name as `alias.Class.method`, and the readers that can name no other file's there.
    None without exactly one such file and a reader. Raise where a file compared does not parse."""
    if ((paths := _reference_paths(edited, readers)) is None
            or (files := _reference_blobs(checkout, before, after, *map(sorted, paths))) is None):
        return None
    edits, same = files
    named = defaultdict(lambda: defaultdict(set))
    for path, blob in same.items():
        # Python looks in a script's own directory first. Elsewhere the same name can be another file.
        sources = {posixpath.splitext(posixpath.basename(source))[0]: source for source in edits
                   if posixpath.dirname(source) == posixpath.dirname(path)}
        tree = _syntax(blob)
        aliases = {name.asname or name.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                   for name in node.names if name.name in sources}
        for alias in aliases:
            for modules, *key in _alias_methods(tree, alias):
                for module in modules & sources.keys():
                    named[sources[module]][tuple(key)].update([path] if len(modules) == 1 else [])
    found = {}
    for source, keys in named.items():
        old, new = map(_methods, edits[source])
        if changed := [key for key in keys if key in old and old[key] != new.get(key)]:
            found[source] = set().union(*map(keys.get, changed))
    return found.popitem() if len(found) == 1 and all(found.values()) else None


def _spellings(changed):
    """Map each unique ASCII basename or final-extension-stripped stem to its changed path."""
    names = defaultdict(list)
    for path in changed:
        base = posixpath.basename(path)
        for name in {base, posixpath.splitext(base)[0]}:
            raw = name.encode("ascii", "replace")
            if _MODULE_NAME.fullmatch(raw):
                names[raw].append(path)
    return {name: paths[0] for name, paths in names.items() if len(paths) == 1}


def _has_module_marker(blob):
    return any((tail := m[1]) is None or (ch := tail.decode("utf-8", "replace")[:1]) in "$*{'\"" or ch.isidentifier()
               for m in _MODULE_LINE.finditer(blob))


def quotes_any(blob, names):
    return any(match[2] in names for match in _QUOTED_NAME.finditer(blob))


def module_references(checkout, before, after, edited, timed, readers):
    """The sole unchanged reader quoting an unambiguous basename or stem of an untimed
    in-place regular text edit that gains its first import or export line."""
    if (not local_objects._oid(before) or not local_objects._oid(after, len(before))
            or isinstance(timed, (str, bytes, bytearray)) or not isinstance(timed, Iterable)
            or (paths := _reference_paths(edited, readers, _relative)) is None):
        return None
    priced = set()
    for count, name in enumerate(timed, 1):
        if count > MAX_TESTS or not isinstance(name, str):
            return None
        priced.add(name)
    edited, peers = paths
    spellings = {name: path for name, path in _spellings(edited).items() if path not in priced}
    if not peers or not spellings:
        return []
    targets = list(map(_GitPath, dict.fromkeys(spellings.values())))
    if (files := _reference_blobs(checkout, before, after, targets, peers)) is None:
        return None
    edits, same = files
    gained = {path for path, (left, right) in edits.items()
              if not _has_module_marker(left) and _has_module_marker(right)}
    active = {name for name, path in spellings.items() if path in gained}
    if not active:
        return []
    matched = []
    for path, blob in same.items():
        if quotes_any(blob, active):
            matched.append(path)
            if len(matched) > 1:
                return []
    return matched


class _Matched(list):
    """Carry the reviewed tree's verified reader bytes alongside a single match."""

    def __init__(self, path, body):
        super().__init__([path])
        self.body = body


def _assignment_changes(edits):
    changed, remaining = defaultdict(set), MAX_COMBINATIONS
    for left, right in edits.values():
        old = Counter(match.groups() for match in _ASSIGNMENT.finditer(left))
        new = Counter(match.groups() for match in _ASSIGNMENT.finditer(right))
        if (remaining := remaining - len(old) - len(new)) < 0:
            return None, 0
        risen = {key for key, _ in new - old}
        for key, value in old - new:
            if key != value and key in risen:
                changed[key].add(value)
    return changed, remaining


def _origins_diff(checkout, before, after):
    with local_objects.reader(checkout, _empty_tree(before).name) as (git, matches_format):
        if not matches_format():
            return None
        res = git("diff-tree", "-r", "--find-renames", "--name-status", "-z", before, after, "--")
    return None if res.returncode or res.stderr else res.stdout.decode("utf-8", "surrogateescape")


def _has_assignment_change(checkout, before, after, edited):
    if (not local_objects._oid(before) or not local_objects._oid(after, len(before))
            or not _valid_paths(edited, MAX_CHANGED, suite_maintenance._file) or not edited):
        return False
    if (files := _reference_blobs(checkout, before, after, sorted(set(edited)), [])) is None:
        return False
    return bool(_assignment_changes(files[0])[0])


def assignment_references(checkout, before, after, edited, readers):
    """The sole unchanged reader quoting a key and old value whose assignment pair fell while
    another pair for that key rose in an in-place edited text file."""
    if (not local_objects._oid(before) or not local_objects._oid(after, len(before))
            or (paths := _reference_paths(edited, readers)) is None):
        return None
    edited, peers = paths
    if not edited or not peers:
        return []
    if (files := _reference_blobs(checkout, before, after, sorted(edited), peers)) is None:
        return None
    edits, same = files
    changed, remaining = _assignment_changes(edits)
    if changed is None:
        return None
    if not changed:
        return []
    wanted = set(changed).union(*changed.values())
    matched = []
    for path, blob in same.items():
        quoted = {match[2] for match in _QUOTED_NAME.finditer(blob) if match[2] in wanted}
        keys = changed.keys() & quoted
        remaining -= sum(min(len(quoted), len(changed[key])) for key in keys)
        if remaining < 0:
            return None
        if any(not quoted.isdisjoint(changed[key]) for key in keys):
            matched.append(path)
            if len(matched) > 1:
                return []
    return _Matched(matched[0], same[matched[0]]) if matched else []


def text_file(checkout, tree, path):
    """Blob and executable bit of one regular text file in a verified tree."""
    with local_objects.reader(checkout, _empty_tree(tree).name) as (git, matches_format):
        if not matches_format():
            return
        entry = git("--literal-pathspecs", "ls-tree", "-z", tree, "--", path)
        if entry.stderr or not (files := suite_maintenance._listed_blobs(entry, [path], tree)):
            return
        oid = files[path]
        blobs = _change_blobs(git, [oid], MAX_CHANGE_BYTES)
        if blobs and b"\0" not in blobs[oid]:
            return oid, entry.stdout.startswith(b"100755 ")


def verified_reader(checkout, tree, seen, winner=None):
    """A local replacement can invent a winner or hide a tie. Verify all unchanged peers."""
    empty = _empty_tree(tree)
    with local_objects.reader(checkout, empty.name) as (git, _):
        files = _lookup(git, empty.hexdigest(), tree, seen)
    ok = files.items() <= seen.items()
    if winner is None:
        return frozenset(files) if ok else frozenset()
    return ok and winner in files


def _edit_blobs(checkout, before, after, edited, timed):
    if (not _valid_paths(edited, MAX_CHANGED, _relative)
            or timed.isdisjoint(edited) or timed.issuperset(edited)):
        return None
    found = _reference_blobs(checkout, before, after, list(map(_GitPath, edited)), [])
    return found[0] if found else None


def _arguments(blob, wanted=None):
    """Count simple quoted tokens and comma-adjacent pairs left to right."""
    words, pairs, previous, end = Counter(), set(), None, 0
    for match in _ARGUMENT.finditer(blob):
        if wanted is None or match[2] in wanted:
            word = match[2]
            words[word] += 1
            if previous and _COMMA.fullmatch(blob, end, match.start()):
                pairs.add((previous, word))
            previous, end = word, match.end()
    return words, pairs


def argument_matcher(checkout, before, after, edited, timed, read=None):
    """Score readers only for one transition witnessed by one test and one source."""
    edits = read() if read else _edit_blobs(checkout, before, after, edited, timed)
    if not edits:
        return
    lost, gained, original = defaultdict(set), defaultdict(set), {}
    remaining = MAX_COMBINATIONS
    # Index the two directions separately. A rewrite needn't pair every loss with every gain.
    for path in edits.keys() - timed:
        (old, _), (new, _) = map(_arguments, edits[path])
        if (remaining := remaining - len(old) - len(new)) < 0:
            return
        original[path] = old.keys()
        for word in old - new:
            lost[word].add(path)
        for word in new - old:
            gained[word].add(path)

    question = None
    for path in edits.keys() & timed:
        (old, first), (new, last) = map(_arguments, edits[path])
        kept = first & last
        anchors = {word for pair in kept for word in pair}
        transitions = {(a, b) if a in old else (b, a) for a, b in last if (a in old) != (b in old)}
        for prior, replacement in transitions:
            if prior not in anchors or prior not in lost or replacement not in gained:
                continue
            sources, targets = lost[prior], gained[replacement]
            if (remaining := remaining - min(len(sources), len(targets))) < 0:
                return
            for source in sources & targets:
                if question:
                    return
                question = (replacement, {pair for pair in kept if prior in pair},
                            old.keys() & new.keys() & original[source])
    if not question or len(question[2]) < 3:
        return
    replacement, pairs, common = question
    wanted = common | {replacement} | {word for pair in pairs for word in pair}

    def score(blob):
        words, adjacent = _arguments(blob, wanted)
        points = len(common & words.keys())
        return points if points >= 3 and replacement not in words and not pairs.isdisjoint(adjacent) else 0

    return score


def _fragments(blob):
    found = set()
    for match in _FRAGMENT.finditer(blob):
        found.add(match[2])
        if len(found) > MAX_QUERY_TERMS:
            return None
    return found


def _templates(blob):
    return {match[1] for match in _TEMPLATE.finditer(blob) if b"{" in match[1] and b"}" in match[1]}


def _message_shape(template):
    if match := _ONE_VALUE.fullmatch(template, 1, len(template) - 1):
        return match.groups()


def _message_shapes(blob):
    return {shape for template in _templates(blob) if (shape := _message_shape(template))}


def _has_detail(text, prefix, suffix):
    lead, found, detail = text.partition(prefix)
    return (bool(found) and not lead[-1:].isalnum() and detail.endswith(suffix)
            and bool(detail.removesuffix(suffix).strip()))


def expanded_message_matcher(read, timed):
    """Find one old test template kept alongside a new example of a source's expanded message."""
    if not (edits := read()):
        return
    remaining, budget = MAX_COMBINATIONS, MAX_BYTES
    expansions = set()
    for path in edits.keys() - timed:
        old, new = edits[path]
        before, after = map(_fragments, (old, new))
        if before is None or after is None:
            return
        if not (phrases := before & after):
            continue
        for prefix, suffix in _message_shapes(new) - _message_shapes(old):
            if ((remaining := remaining - len(phrases)) < 0
                    or (budget := budget - len(prefix) * len(phrases)) < 0):
                return
            for phrase in phrases:
                if prefix.startswith(phrase) and re.match(rb"\W", prefix[len(phrase):]):
                    expansions.add((phrase, prefix, suffix))
                    if len(expansions) > MAX_QUERY_TERMS:
                        return
    if not expansions:
        return
    wanted = set()
    for path in edits.keys() & timed:
        old, new = map(_message_shapes, edits[path])
        added, kept = new - old, new & old
        if not added or not kept:
            continue
        if ((remaining := remaining - len(new) * len(expansions)) < 0
                or (budget := budget - sum(len(text) for _, text in new) * len(expansions)) < 0):
            return
        for phrase, prefix, suffix in expansions:
            if any(_has_detail(text, prefix, suffix) for _, text in added):
                wanted.update(shape for shape in kept if shape[1].endswith(phrase)
                              and not shape[1].removesuffix(phrase)[-1:].isalnum())
                if len(wanted) > 1:
                    return
    if not wanted:
        return

    def score(blob):
        nonlocal budget
        if (budget := budget - len(blob)) < 0:
            return None
        return int(b"\0" not in blob and any(_message_shape(m[1]) in wanted for m in _TEMPLATE.finditer(blob)))

    return score


def message_matcher(checkout, before, after, edited, timed, read=None):
    """Score readers by quoted occurrences of kept test fragments from a moved quoted template."""
    if not (edits := read() if read else _edit_blobs(checkout, before, after, edited, timed)):
        return
    edits = {p: pair for p, pair in edits.items() if b"\0" not in pair[0] and b"\0" not in pair[1]}
    remaining, budget, fragments = MAX_COMBINATIONS, MAX_BYTES, set()
    for path in edits.keys() & timed:
        if (before_frags := _fragments(edits[path][0])) is None or (after_frags := _fragments(edits[path][1])) is None:
            return
        fragments.update(before_frags & after_frags)
        if len(fragments) > MAX_QUERY_TERMS:
            return
    if not fragments:
        return
    retained, pending = set(), set(fragments)
    for path in edits.keys() - timed:
        old, new = edits[path]
        if not (added := set(new.splitlines()) - set(old.splitlines())) or not (templates := set().union(*map(_templates, added))):
            continue
        if (remaining := remaining - len(templates)) < 0 or (budget := budget - len(old)) < 0:
            return
        for template in templates & _templates(old):
            if ((remaining := remaining - len(pending)) < 0
                    or (budget := budget - len(template) * len(pending)) < 0):
                return
            if matched := {frag for frag in pending if frag in template}:
                retained.update(matched)
                pending.difference_update(matched)
                if not pending:
                    break
        if not pending:
            break
    if not retained:
        return

    def score(blob):
        return 0 if b"\0" in blob else sum(1 for match in _FRAGMENT.finditer(blob) if match[2] in retained)

    return score


def _elsewhere(mentions, changed, matched):
    """The paths whose rare filename pattern matches a changed basename in another directory.
    One matching in the path's own directory has put it in `matched` already."""
    names = {posixpath.basename(path) for path in changed}
    rare = {pat: paths for pat, paths in mentions.items() if len(paths) <= MAX_OUTPUT // 2}
    if len(rare) * len(names) > MAX_COMBINATIONS:
        return set()
    return {path for pat, paths in rare.items()
            if any(fnmatch.fnmatchcase(name, pat) for name in names) for path in paths}.difference(matched)


def _cheapest(by_path, paths):
    return [name for _, name in sorted(label for path in paths for label in by_path[path])[:MAX_OUTPUT]]


def _evaluate(git, files, by_path, changed, query, cached):
    by_dir = {}
    for path in changed:
        by_dir.setdefault(posixpath.dirname(path), []).append(posixpath.basename(path))
    by_blob = defaultdict(list)
    for path, oid in files.items():
        by_blob[oid].append(path)
    if (sizes := _blob_sizes(git, by_blob)) is None:
        return None
    remaining, matched = MAX_COMBINATIONS, []
    hits, lengths, retained = defaultdict(list), {}, 0
    readers = {stem: [] for stem in _stems(changed)} if query is None else {}
    mentions = {} if query is None else None
    for oid, blob in _contents(git, sizes, cached):
        if query:
            vocabulary = set()
            for word in _words(blob):
                vocabulary.add(word)
                if len(vocabulary) > MAX_VOCABULARY:
                    return None
            names = [name for path in by_blob[oid] for _, name in by_path[path]]
            lengths.update(dict.fromkeys(names, len(vocabulary)))
            for word in query.keys() & vocabulary:
                retained += len(names)
                if retained > MAX_HITS:
                    return None
                hits[word].extend(names)
        if readers and b"\0" not in blob:
            # One pass over the words costs the same however many or long the changed names are.
            for stem in readers.keys() & map(itemgetter(0), _NAME.finditer(blob)):
                # A name in over half a receipt's files is common, and leaves for good.
                if len(readers[stem]) + len(by_blob[oid]) > MAX_OUTPUT // 2:
                    del readers[stem]
                else:
                    readers[stem].extend(by_blob[oid])
        if not (pats := _patterns(blob)):
            continue
        if mentions is not None:
            for pat in filter(_NAME_PATTERN.fullmatch, pats):
                # One path more than a rare pattern has is enough to know a common one.
                mentions[pat] = (mentions.get(pat, []) + by_blob[oid])[:MAX_OUTPUT // 2 + 1]
            if len(mentions) > MAX_NAME_PATTERNS:
                mentions = None
        for path in by_blob[oid]:
            hit, remaining = _matches_any(
                pats, changed, by_dir.get(posixpath.dirname(path), ()), remaining)
            if hit is None:
                return None
            if hit:
                matched.append(path)
    patterns = _cheapest(by_path, matched)
    if query is None:
        return {"patterns": patterns, "references": _cheapest(by_path, set().union(*readers.values())),
                "basenames": _cheapest(by_path, _elsewhere(mentions or {}, changed, matched))}
    return {"patterns": patterns, "related": _rank(query, hits, lengths)}
