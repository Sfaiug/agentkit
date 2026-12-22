"""Which of a harness's listed models are the newest release of their line.

How a label gives a line and a release stays here: a label's first number (digits, and more
digits after each `.`) is its release, compared part by part as whole numbers with a missing part
below any; the rest of the label, lower case with every run of other than letters and digits one
space, is its line.  `Bolt 5.5`, `Bolt 5` and `Bolt 4.8` are one line; `Bolt 5.5` and
`Bolt 5.5 Fast` are two; a label with no number is a line of its own.
"""

import re

NUMBER = re.compile(r"\d+(?:\.\d+)*")


def _whole(digits):
    """Order key for a whole number of any length, ASCII or Unicode decimal digits alike, without
    hitting Python's decimal-to-int digit limit."""
    ascii_digits = digits if digits.isascii() else "".join(str(int(char)) for char in digits)
    trimmed = ascii_digits.lstrip("0") or "0"
    return len(trimmed), trimmed


def _line_release(label):
    """`(line, release)` of `label`, or None where it holds no number."""
    found = NUMBER.search(label)
    if not found:
        return None
    rest = label[:found.start()] + label[found.end():]
    line = " ".join("".join(char if char.isalnum() else " " for char in rest.lower()).split())
    return line, tuple(_whole(part) for part in found.group(0).split("."))


def _best(models):
    """Each line's highest release and the first label listing it."""
    best = {}
    for model in models:
        entry = _line_release(model["label"])
        if entry is not None:
            line, release = entry
            if line not in best or release > best[line][0]:
                best[line] = release, model["label"]
    return best


def newest(models, extras=()):
    """The models of `models` (each holding `label`) where no other of the same line has a higher
    release, in `models`'s order, followed by each model of `extras` whose line `models` does not
    list and has no higher release in `extras`.  A model whose label holds no number is always
    kept."""
    best, extra_best = _best(models), _best(extras)
    return [model for model in models
            if (entry := _line_release(model["label"])) is None or entry[1] == best[entry[0]][0]] + [
        model for model in extras
        if (entry := _line_release(model["label"])) is None
        or (entry[0] not in best and entry[1] == extra_best[entry[0]][0])]


def newer(models, running):
    """{id: (current label, newest listed label, every id listing that release)} for releases
    behind on this harness.

    The listing names both releases, unless the running id is unlisted, when its config
    label stands in just as it does on Models. Only a listed release can be news.
    """
    best = _best(models)
    labels = {model["id"]: model["label"] for model in models}
    found = {}
    for model, label in running.items():
        label = labels.get(model, label)
        entry = _line_release(label)
        if entry and (top := best.get(entry[0])) and top[0] > entry[1]:
            found[model] = label, top[1], [one["id"] for one in models if _line_release(
                one["label"]) == (entry[0], top[0])]
    return found
