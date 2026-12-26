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
    """The last line of what a row opens above the keys of a full-height menu, or ""."""
    return next((rows[n - 2].strip() for n, line in enumerate(rows) if n >= 2 and
                 ("esc leave" in line or "tab models" in line)), "")


def seat_models(rows):
    """The two model lines at the top of a framed menu, above the blank over the first heading."""
    rows = [line.rstrip() for line in rows]
    rule = next((n for n, line in enumerate(rows) if line.startswith("──")), len(rows))
    first = next((n for n, line in enumerate(rows) if n > rule + 3
                  and re.match(r"\S|  no sessions; n", line)), 0)
    return (rows[first - 3], rows[first - 2]) if first and not rows[first - 1] else ("", "")
