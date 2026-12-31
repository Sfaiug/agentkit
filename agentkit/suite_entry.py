"""Find one whole-suite command from regular files in a single tree.

Only this module knows the candidate paths and what qualifies. The reader supplies
their bytes. Discovery runs no project code and returns only fixed commands.
"""

import configparser
import json
import re

# Load the installed runner before exposing the checkout and PYTHONPATH to test imports.
PYTEST = ("python3 -B -E -P -c 'import os, sys, pytest; del sys.argv[0]; "
          'sys.path[:0] = [os.getcwd(), *map(os.path.abspath, os.getenv("PYTHONPATH", "").split(os.pathsep))]; '
          "sys.exit(pytest.main())' pytest -p no:cacheprovider")


def discover(read):
    shell = ("scripts/test.sh", "test.sh", "tests/run.sh", "tests/test.sh")
    files = read("package.json", *shell, "pytest.ini")
    commands = []
    if "package.json" in files and _npm_test(files["package.json"]):
        commands.append("npm test")
    for path in shell:
        first, _, body = files.get(path, b"").decode(errors="replace").partition("\n")
        match = re.fullmatch(r"#!\s*(?:/(?:usr/)?bin/|/usr/bin/env\s+)(bash|sh)\s*", first)
        if match and "\0" not in body and any(_commands(body)):
            commands.append(f"{match[1]} {path}")
    if not commands and "pytest.ini" in files and _pytest_settings(files["pytest.ini"]):
        return PYTEST
    return commands[0] if len(commands) == 1 else None


class _Ini(configparser.RawConfigParser):
    # Only a comment may follow a section header. Keep option names case-sensitive.
    SECTCRE = re.compile(r"\[(?P<header>[^#;]+)\]\s*(?:[#;].*)?$")
    optionxform = staticmethod(str)


def _pytest_settings(raw):
    # configparser also accepts indented headers, which pytest refuses.
    if b"\0" in raw or not re.search(rb"^\[pytest\]", raw, re.M):
        return False
    ini = _Ini()
    try:
        ini.read_string(raw.decode())
    except (ValueError, configparser.Error):
        return False
    return ini.has_section("pytest")


def _commands(text):
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            yield line


def _npm_test(raw):
    try:
        test = json.loads(raw.decode("utf-8-sig"))["scripts"]["test"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return False
    if not isinstance(test, str) or "\0" in test:
        return False
    # npm init supplies an echo followed by exit 1.
    placeholder = r"(?:(?:echo|printf)\b[^;&|]*(?:(?:&&|;)\s*exit\s+\d+)?|exit\s+\d+|true|false|:);?"
    return any(not re.fullmatch(placeholder, line) for line in _commands(test))
