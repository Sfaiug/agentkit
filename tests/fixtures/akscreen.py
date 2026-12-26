"""Plain offline environment (`ENV`) and trimmed screen lines (`lines`) for black-box tests."""

import re

ENV = {"NO_COLOR": "1", "TZ": "UTC", **{name: "http://127.0.0.1:9" for name in (
    "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")}}


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def words(line):
    """The line's words in their order, every run of blanks as one: columns may move, words not."""
    return re.sub(" +", " ", line)


def seat_line(rows):
    """The last detail line on a full-height menu, a blank line before the keys."""
    return next((rows[n - 2] for n, line in enumerate(rows) if n >= 2 and
                 ("esc leave" in line or "tab models" in line)), "")
