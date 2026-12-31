"""Find one whole-suite command from regular files in a single tree.

Only this module knows the candidate paths and what qualifies. The reader supplies
their contents, never a command to run. Discovery runs no project code.
"""

import json
import re


def discover(read):
    shell = ("scripts/test.sh", "test.sh", "tests/run.sh", "tests/test.sh")
    files = read("package.json", *shell)
    commands = []
    if _npm_test(files.get("package.json", "")):
        commands.append("npm test")
    for path in shell:
        text = files.get(path, "")
        first, _, body = text.partition("\n")
        match = re.fullmatch(r"#!\s*(?:/(?:usr/)?bin/|/usr/bin/env\s+)(bash|sh)\s*", first)
        if match and _has_code(body):
            commands.append(f"{match[1]} {path}")
    return commands[0] if len(commands) == 1 else None


def _has_code(text):
    return "\0" not in text and any(line.strip() and not line.lstrip().startswith("#")
                                    for line in text.splitlines())


def _npm_test(text):
    try:
        test = json.loads(text)["scripts"]["test"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return False
    if not isinstance(test, str) or not _has_code(test):
        return False
    # npm init supplies an echo followed by exit 1.
    return not re.fullmatch(r"(?:(?:echo|printf)\b[^;&|]*?(?:&&|;)?\s*)?(?:exit\s+\d+|true|false|:)?;?",
                            test.strip())
