"""Which priced files a change adds, edits or deletes, read from Git's raw report on two trees.

A pure parser of the whole output of `git diff-tree -r --raw -z --no-renames base tree`, which a
collector bounds at LIMIT and whose two trees its caller authenticates. It reads records as Git
writes them and proves neither Git's objects nor what a check covers or may skip.
"""

import math
import re

from . import local_objects

LIMIT = 1 << 20  # bytes: a report cut to fit would hide changes, so a longer one is refused


def parse(raw, base, tree, prices):
    """{base, tree, changed, removed, names, seconds} from the report `raw`, or None.

    `changed` counts every path (a rename is a deletion and an addition), `removed` the deleted
    paths `prices` ({path: seconds}) names, and `names` the added or edited ones it names, with
    `seconds` their sum. A link, a submodule, another status, an edit changing nothing, a repeated
    or malformed path, a cut record or input of another form gives None.
    """
    if not (isinstance(raw, bytes) and len(raw) <= LIMIT and local_objects._oid(base)
            and local_objects._oid(tree, len(base)) and type(prices) is dict
            and all(type(path) is str and _path(path) and type(seconds) in (int, float)
                    and 0 <= seconds < math.inf for path, seconds in prices.items())):
        return None
    # With -r Git writes a regular file's mode as 100644 or 100755 and an absent side as zeros,
    # and an edit only where the mode or ID changes. Any other mode is a link or a submodule; a
    # zero ID beside a mode, a file only in a checkout.
    mode, none = rb"100(?:644|755)", rb"0{%d}" % len(base)
    oid = rb"(?!%b)[0-9a-f]{%d}" % (none, len(base))
    record = re.compile(rb":(?:000000 %b %b %b A|%b 000000 %b %b (D)|(?!(\S+) \2 (\S+) \3 )%b %b %b %b M)"
                        rb"\0([^\0]+)\0" % (mode, none, oid, mode, oid, none, mode, mode, oid, oid))
    at, paths, removed, names = 0, set(), 0, []
    while at < len(raw):
        if not (match := record.match(raw, at)):
            return None
        at = match.end()
        path = match[4].decode("utf-8", "surrogateescape")
        if path in paths or not _path(path):
            return None
        paths.add(path)
        if path in prices:
            if match[1]:
                removed += 1
            else:
                names.append(path)
    names.sort()
    try:
        seconds = math.fsum(prices[path] for path in names)
    except OverflowError:  # finite prices can still sum past a float
        return None
    return {"base": base, "tree": tree, "changed": len(paths), "removed": removed, "names": names,
            "seconds": seconds}


def _path(name):
    # Git refuses a path with NUL, or an empty, dot or `.git` part in any case, whatever its config.
    return "\0" not in name and all(part.lower() not in ("", ".", "..", ".git") for part in name.split("/"))
