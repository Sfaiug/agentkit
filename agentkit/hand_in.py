"""One checked worker channel for every harness: append evidence and close turns."""

from collections import Counter
from contextlib import suppress
from dataclasses import dataclass, field
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from . import command_help, config

FILE = "hand-in.jsonl"
STAGING = f".{FILE}."     # a channel's next whole content, written beside it before it replaces it
REPORT = "review.md"
ENV = "AK_HAND_IN"
CONTINUE = "AK_HAND_IN_CONTINUE"
FINDINGS_ENV = "AK_HAND_IN_FINDINGS"
CHECKS_ENV = "AK_HAND_IN_CHECKS"
OWNER_DIR = "owner"
FINDINGS_FILE = "findings.json"
OUTPUT_CAP = 8 * 1024
ANSWERS = ("uphold", "concede")
CLOSING = ("done", "blocked", "not-needed")
RISK_KINDS = ("database", "payments", "access", "none")
# What a reviewer names here keeps the change waiting for a whole suite.  Asked for stored data "changed
# for good" and money "spent", reviewers named a kind for eight of one project's first 17 approvals, six
# of them for a value stored wrong or missing, a wrong alert or an outside bill (2 Jan 2027).
RISK_QUESTION = (
    "done refused: this repository has real users. Say what a mistake in this change could do to them:\n"
    '  ak hand-in done database "WHAT"   many stored records, or their tables, changed or deleted at once\n'
    '  ak hand-in done payments "WHAT"   someone charged, paid or refunded wrongly, or a wrong order placed\n'
    '  ak hand-in done access "WHAT"     someone let in, shut out, or shown or sent what is not theirs\n'
    '  ak hand-in done none "WHY"        none of these\n'
    "The whole suite passes before anything but none goes live; none goes live now, and the suite follows. "
    "So these are none too: a broken page, a late or wrong message, values stored wrong or not at all from "
    "now on, and what an outside service costs. Judge what the changed lines decide, not the words in them; "
    "in doubt, name the kind; where two fit, either."
)


def output_excerpt(output, start=0):
    size = output.tell() - start
    output.seek(start)
    if size > OUTPUT_CAP:
        head = output.read(OUTPUT_CAP // 2).decode("utf-8", "replace")
        output.seek(-OUTPUT_CAP // 2, os.SEEK_END)
        return (head + "\n[output truncated; rerun the command for full evidence]\n"
                + output.read(OUTPUT_CAP // 2).decode("utf-8", "replace"))
    return output.read(OUTPUT_CAP).decode("utf-8", "replace")


def proof_text(proof):
    status = "did not finish" if proof.get("killed") or proof["returncode"] < 0 else f"exit {proof['returncode']}"
    # a run started before 2 Jan 2027 saved what it inherited (`prompts.inherited_findings`) without any
    return f"[{status}]\n{proof.get('output', '')}"


def proof_failed(proof):
    # Output can report a missing application file even when the proof ran.
    return (proof["returncode"] > 0 and proof["returncode"] not in (126, 127)
            and not proof.get("killed"))


def fails_as(proof, proven):
    """Whether `proof`, run again, fails as `proven` did, with its exit code.  One failing
    otherwise shows no defect: its own `timeout` on a loaded host ends a proof of exit 1 with
    124, and a fix renaming the private name a proof imports ends it in an ImportError's 1."""
    return proof_failed(proof) and proof["returncode"] == proven["returncode"]


def plan_check(command, root=None):
    """Whether `command` can check a follow-up: its fix run's done-when runs it on a fresh
    checkout of the default branch, as one shell command on one line, without backticks or this
    checkout's path (`root`)."""
    return (len(command.strip().splitlines()) == 1 and "`" not in command
            and not (root and str(root) in command))


def unbounded(evidence):
    """`evidence`'s command as a follow-up's check, without the `timeout N` its reviewer began it
    with: a fix run's done-when bounds it itself, and on a loaded host a right fix ran past the
    reviewer's 120 s (213 s at load 240, 4 s idle; 12 Nov 2026), which ended its fix run
    blocked.  A proof that ended in 124 keeps its bound: there the bound is what fails."""
    bound = re.match(r"timeout\s+\d+(?:\.\d+)?[smhd]?\s+(?=\S)", evidence["run"])
    return evidence["run"][bound.end():] if bound and evidence["returncode"] != 124 else evidence["run"]


def exit_guard(command):
    """The exit-0 guard in `command`'s shell words, if any: `true` or `:` run right after `||`,
    `exit 0` or `set +e`, each a path to success whatever the code does.  A command's word is
    its first after any NAME=value words and redirections; quoted text, an operator's included,
    is a word and holds none, and a command shlex cannot split is left to bash."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True    # `+e` is one word, as bash reads it
    # posix shlex drops quotes: note each word read inside one, so `'||'` stays an argument
    words, quoted, read = [], set(), lexer.instream.read
    lexer.instream.read = lambda size: (
        lexer.state in ("'", '"', "\\") and quoted.add(len(words))) or read(size)
    try:
        while (word := lexer.get_token()) is not None:
            words.append(word)
    except ValueError:
        return None
    after, simple = ";", []
    for i, word in enumerate([*words, ";"]):
        if i in quoted or not re.fullmatch(r"[();<>|&]+", word):
            simple.append(word)
            continue
        # shlex reads a run such as `)||>` as one word
        for redirection, operator in re.findall(r"(&?[<>][<>&|]*)|(\|\||&&|[;&|()])", word):
            if redirection:
                simple.append(None)
                continue
            while simple:
                if simple[0] is None:
                    del simple[:2]    # a redirection and its target
                elif re.match(r"[A-Za-z_]\w*=", simple[0]) or (
                        simple[0].isdigit() and simple[1:2] == [None]):
                    del simple[0]    # NAME=value, or the descriptor of a redirection
                else:
                    break
            if after == "||" and simple[:1] in (["true"], [":"]):
                return f"|| {simple[0]}"
            if simple[:2] in (["exit", "0"], ["set", "+e"]):
                return " ".join(simple[:2])
            after, simple = operator, []
    return None


def item_text(row, site=None):
    if row["kind"] in ANSWERS:
        return f"{row['path']}:{row['line']} - {row['why']}"
    if row["kind"] == "dispute":
        text = item_text(row["finding"], row.get("answer_site")) + "\nDispute: " + row["why"]
    else:
        site = site or f"{row['path']}:{row['line']}"
        text = f"{site} - {row['what']} - {row['why']}"
    if "requirement" in row:
        # as `prompts.cite` marked it; joined, not formatted, so `read` refuses a passage that
        # is not text
        cited = row.get("cited", "ak has not checked it against the task")
        text += ("\nTask requirement (present in the task): " if cited == "present" else
                 f"\nTask requirement (UNVERIFIED: {cited}; challenge it): ") + row["requirement"]
    evidence, base = row["evidence"], row["evidence"].get("base")
    # until 2 Jan 2027 ak kept base's run though the fix had changed the tests it ran, and did not say whose those were
    older = base and base.get("tests") != evidence.get("commit")
    if "quote" in evidence:
        text += "\nQuote:\n" + evidence["quote"]
    else:
        text += f"\n$ {evidence['run']}\n"
        if "commit" in evidence:
            text += f"Commit {evidence['commit']}:\n"
        text += proof_text(evidence)
        if base:
            restored = (" (cited path restored from the reviewed commit)"
                        if base.get("cited_path_restored") else "")
            restored += ", as an earlier review ran it, maybe with older tests" if older else ""
            text += f"\nBase {base['sha']}{restored}:\n" + proof_text(base)
    if "since" in evidence:
        # a replay does not re-run `since`, and tests or checks may have changed meanwhile
        text += (f"\nBlocking: an earlier review saw its proof pass on {evidence['since']}, "
                 "reviewed before, as the checks stood then"
                 if row.get("replayed") else
                 f"\nBlocking: its proof passes on {evidence['since']}, reviewed before, so it broke since")
    elif (row["kind"] == "finding" and row.get("handed") == "follow-up" and base and not older
          and base["returncode"] == 0 and not base.get("killed")):      # base may fail it by a later replay
        text += "\nBlocking: its proof passes on base and fails on this commit, so this change caused it"
    if row.get("before"):
        text += "\nBefore the task: " + row["before"]
    if row.get("dropped"):
        text += "\nDropped follow-up: " + row["dropped"]
    if row.get("outside"):
        text += "\nOutside " + row["outside"]
    if row.get("replayed"):
        text += "\nRe-proven by ak on this commit: " + row["replayed"]
    if row.get("conceded"):
        text += "\nConceded: " + row["conceded"]
    # the text begins with its path, a leading space of which names another file
    text = text.rstrip()
    base = evidence.get("base")
    same = "[captured output identical to the commit's above]"
    if base and base["output"] == evidence["output"] and len(same) < len(base["output"]):
        # a trace read twice costs the fixer a read and pushes other evidence out of the kept
        # tail; the base keeps its own exit, as equal excerpts are not one failure.  Measured
        # whole, as an output ending the item shows without its trailing whitespace
        referenced = {**evidence, "base": {**base, "output": same}}
        return min(text, item_text({**row, "evidence": referenced}, site), key=len)
    return text


@dataclass
class Review:
    records: list
    handed_findings: list = field(default_factory=list)
    handed_disputes: list = field(default_factory=list)

    @property
    def closing(self):
        return self.records[-1] if self.records and self.records[-1]["kind"] in CLOSING else None

    @property
    def done(self):
        return bool(self.records) and self.records[-1]["kind"] == "done"

    @property
    def risk(self):
        done = self.closing if self.done else None
        return {"kind": done["risk"], "why": done["why"]} if done and "risk" in done else None

    @property
    def findings(self):
        return [row for row in self.records if row["kind"] == "finding"]

    @property
    def faults(self):
        """(path, line, what) of each fault once, however many commands show it.  The same words
        at another line are another place to mend."""
        return list(dict.fromkeys((row["path"], row["line"], row["what"]) for row in self.findings))

    @property
    def disputes(self):
        return [row for row in self.records if row["kind"] == "dispute"]

    @property
    def verdict(self):
        return ("FAIL" if self.findings else "PASS") if self.done else None

    @property
    def followups(self):
        return [item_text(row) for row in self.records if row["kind"] == "follow-up"]

    @property
    def followup_checks(self):
        """Each follow-up's failing command by its text, without its reviewer's bound
        (`unbounded`): its fix run's done-when.  A finding ak made a follow-up may carry a
        proof that cannot be one (`plan_check`): its fix run writes a regression test of its own
        instead."""
        return {item_text(row): unbounded(row["evidence"]) for row in self.records
                if row["kind"] == "follow-up" and "run" in row["evidence"]
                and plan_check(row["evidence"]["run"])}

    @property
    def followup_defects(self):
        """Each follow-up's text with the defect it names: its file and what is wrong there,
        whatever line, why or proof a later round's head gives it."""
        return {item_text(row): json.dumps([row["path"], row["what"]])
                for row in self.records if row["kind"] == "follow-up"}

    @property
    def preexisting(self):
        """The follow-ups from before the task: what the review found already on the base."""
        return [row for row in self.records if row["kind"] == "follow-up" and row.get("before")]

    @property
    def notes(self):
        return [item_text(row) for row in self.records if row["kind"] == "note"]

    @property
    def unproven(self):
        """By the defect it names, as `followup_defects`, each note of it: no fixer is told of one
        (`prompts.without_followups`), so none has mended it.  None are left of what is proven or fixed."""
        kept = {}
        for row in self.records:
            if "what" in row:
                now = row["evidence"] if row.get("replayed") else {}
                fixed = now.get("returncode") == 0 and not now.get("killed")
                kept.setdefault(json.dumps([row["path"], row["what"]]), []).extend(
                    [item_text(row)] if row["kind"] == "note" and not fixed else [])
        return kept

    def text(self, verdict=None):
        """The records as text, under the round's `verdict` where ak turned the reviewer's PASS
        to FAIL: a failed review whose own text says PASS misleads whoever reads it."""
        parts = [f"VERDICT: {verdict or self.verdict}"] if self.done else []
        for kind, heading in (("finding", "Findings"), ("follow-up", "Follow-ups"),
                              ("note", "Notes"), ("dispute", "Disputes")):
            items = ["- " + item_text(row).replace("\n", "\n  ")
                     for row in self.records if row["kind"] == kind]
            if items:
                parts.append(f"## {heading}\n" + "\n".join(items))
        return "\n\n".join(parts) + "\n"


def read(path, *, strict=False):
    """None means a stub never reached worker.call, or with `strict` a file that cannot be
    parsed; without it, that is an empty turn, which still needs a closing."""
    path = Path(path)
    bad = None if strict else Review([])
    try:
        if not path.exists():
            return None
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        if not rows or rows[0].get("kind") != "turn":
            return bad
        records = rows[1:]
        role = rows[0].get("role", "reviewer")
        allowed = (("finding", "follow-up", *ANSWERS, "done") if role.startswith("reviewer")
                   else ("dispute", *CLOSING) if may_dispute(role, rows[0].get("findings")) else CLOSING)
        if any(row.get("kind") not in allowed for row in records):
            return bad
        for row in records:
            if row["kind"] in ("blocked", "not-needed", *ANSWERS):
                if not isinstance(row.get("why"), str) or not row["why"].strip():
                    return bad
            if row["kind"] == "done" and "risk" in row:
                if (row["risk"] not in RISK_KINDS
                        or not isinstance(row.get("why"), str) or not row["why"].strip()):
                    return bad
            if row["kind"] not in CLOSING:
                item_text(row)
        if any(row["kind"] in CLOSING for row in records[:-1]):
            return bad
        findings, disputes = rows[0].get("findings", []), rows[0].get("disputes", [])
        if not isinstance(findings, list) or not isinstance(disputes, list):
            return bad
        for row in findings + disputes + records:
            if row["kind"] in CLOSING:
                continue
            if not isinstance(row["path"], str) or type(row["line"]) is not int:
                return bad
            if row["kind"] in (*ANSWERS, "dispute") and not isinstance(row["finding"], dict):
                return bad
        if any(not isinstance(row["what"], str) for row in disputes):
            return bad
        return Review(records, findings, disputes)
    # a line nested past Python's recursion limit is one json cannot parse either
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return bad


def write(path, rows):
    """Replace the channel `path` whole through a staging file beside it: a write cut short
    leaves it as it was."""
    fd, staging = tempfile.mkstemp(dir=Path(path).parent, prefix=STAGING)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(row) + "\n" for row in rows))
        os.replace(staging, path)
    except BaseException:
        Path(staging).unlink(missing_ok=True)
        raise


def start(out_dir, workspace, previous=None, role="reviewer", findings=None, checks=None):
    """The call this one continues (`previous`) hands on its records, but completion belongs
    to this call alone."""
    path = Path(out_dir).resolve() / FILE
    review = read(previous) if previous else None
    handed = (json.loads(Path(findings).read_text()) if findings
              else review.handed_findings + review.handed_disputes if review else [])
    rows = [{"kind": "turn", "workspace": str(Path(workspace).resolve()), "role": role,
             "findings": [row for row in handed if row["kind"] != "dispute"]}]
    disputes = [row for row in handed if row["kind"] == "dispute"]
    if disputes:
        rows[0]["disputes"] = disputes
    if checks is not None:
        if "asks" in checks:
            # read here, not by the turn: its box shows the temporary folders empty
            checks = {**checks, "asks": json.loads(Path(checks["asks"]).read_text(encoding="utf-8"))}
        rows[0]["checks"] = checks
    if review:
        rows += [row for row in review.records if row["kind"] not in CLOSING]
    write(path, rows)
    return str(path)


def checked_site(site, workspace, quote=None, masked=(), commit=None):
    """The checkout, file and line `site` names.  A path in `masked`, or below one, is one the
    reviewer's checkout holds as the base has it (`gitcall.base_rules`): it is read at the
    reviewed `commit` alone, whatever HEAD or the checkout holds there, and never through a link
    to it."""
    name, colon, line = site.rpartition(":")
    if not colon or not name or not line.isdecimal():
        raise config.Error("name the location as path:line with a numeric line")
    root = Path(workspace).resolve()

    def omitted(path):
        return any(path.is_relative_to(root / entry) for entry in masked)
    path = Path(os.path.normpath(root / name))
    if omitted(path):
        from . import gitcall
        try:
            content = gitcall.tracked_file(root, str(path.relative_to(root)), commit)[1].decode(
                errors="replace")
        except (ValueError, subprocess.CalledProcessError):
            raise config.Error("name a regular file of the reviewed commit") from None
    else:
        path = (root / name).resolve()
        if not path.is_relative_to(root) or omitted(path) or not path.is_file():
            raise config.Error("name a file that exists inside this checkout")
        with path.open(errors="replace", newline="") as fh:
            content = fh.read()
    line = int(line)
    if not 1 <= line <= len(content.splitlines()):
        raise config.Error(f"choose a line from 1 to {len(content.splitlines())} in {path.relative_to(root)}")
    if quote is not None and (not quote.strip() or quote not in content):
        raise config.Error("use a quote found verbatim in the named file")
    return root, path, line


def site_proof(row):
    """A finding's or follow-up's site and the proof it was handed in with."""
    evidence = row.get("evidence") or {}
    return row.get("path"), row.get("line"), evidence.get("run"), evidence.get("quote")


def numbered(findings):
    """Number only the findings sharing a line, in the order handed to this turn."""
    sites = [f"{row['path']}:{row['line']}" for row in findings]
    counts, seen = Counter(sites), Counter()
    for site, row in zip(sites, findings):
        seen[site] += 1
        yield (f"{site}@{seen[site]}" if counts[site] > 1 else site), row


def dispute_finding(site, findings, verb="dispute"):
    """Select the handed finding named by `site` (`path:line` or `path:line@N`, 1-based)."""
    name, colon, tail = site.rpartition(":")
    line, at, pick = tail.partition("@")
    base = f"{name}:{line}" if colon else site
    matches = [row for row in findings if f"{row['path']}:{row['line']}" == base]
    if not matches:
        target = "a blocking finding" if verb == "dispute" else "a dispute"
        allowed = ", ".join(key for key, _ in numbered(findings)) or "none"
        raise config.Error(f"{verb} must name {target} handed to this turn (choices: {allowed})")
    if not at and len(matches) == 1:
        return base, matches[0]
    for index, row in enumerate(matches, 1):
        if pick == str(index):
            return base, row
    choices = ", ".join(f"{key} - {' '.join(row['what'].split())}" for key, row in numbered(matches))
    raise config.Error(f"choose a finding for {verb} from {choices}")


def objection(finding, evidence):
    """A dispute's evidence, the proof it stands against, and which finding that proved."""
    return [[each.get(key) for each in (finding["evidence"], evidence) for key in ("run", "quote")],
            finding["what"], [finding["path"], finding["line"]]]


def objected(finding, evidence, before):
    """Whether one of `before` (`objection`) is this: the same commands about a finding in the same words,
    wherever a fix moved its line, or at the same line, however a later review puts it.  One proof can show
    two faults, and what answers one of them says nothing of the other."""
    commands, what, place = objection(finding, evidence)
    return any(each[0] == commands and (each[1] == what or each[2] == place) for each in before)


def holds(text, other):
    """Whether `text` has `other` whole, word for word: "exits 12" does not hold "exits 1".  Its first letter
    is a capital only where it starts a sentence: "Verified: the total is off" holds "The total is off"."""
    first, rest = re.escape(other[:1]), re.escape(other[1:])
    return re.search(rf"(?<!\w)(?i:{first}){rest}(?!\w)", text) is not None


def may_dispute(role, findings):
    """A fixer, and a builder handed what an earlier attempt at its change was sent back for."""
    return role.startswith("fixer") or role == "executor" and bool(findings)


def owner_check(role, shared_quote_dir):
    return role == "reviewer-scratch" and shared_quote_dir == OWNER_DIR


def checked(argv, workspace, role="reviewer", findings=(), disputes=(), records=(), *,
            shared_quote_dir=None, lines=(), words=None, masked=(), commit=None, real_users=False,
            turned_down=()):
    # bytes a shell passed that are not UTF-8 reach Python as lone surrogates, which the
    # channel keeps but no report can write
    if not all(word.encode(errors="replace").decode() == word for word in argv):
        raise config.Error("hand in UTF-8 text only: ak writes every word into the review's report")
    reviewing = role.startswith("reviewer")
    if argv and argv[0] in ANSWERS:
        kind = argv[0]
        if not reviewing:
            raise config.Error(f"{kind} is only for review turns")
        if len(argv) != 3 or not argv[2].strip():
            raise config.Error(f'use {kind} with path:line and one nonempty "why"')
        _, dispute = dispute_finding(argv[1], disputes, kind)
        return {"kind": kind, "path": dispute["path"], "line": dispute["line"],
                "finding": dispute["finding"], "why": argv[2].strip()}
    if argv and argv[0] in ("blocked", "not-needed"):
        if reviewing:
            raise config.Error("blocked and not-needed are only for executor or fixer turns")
        if len(argv) != 2 or not argv[1].strip():
            raise config.Error('use blocked or not-needed with one nonempty "why"')
        return {"kind": argv[0], "why": argv[1].strip()}
    if argv and argv[0] in ("finding", "follow-up") and not reviewing:
        raise config.Error("finding and follow-up are only for review turns")
    if argv and argv[0] == "dispute" and not may_dispute(role, findings):
        raise config.Error("dispute is only for fixer turns")
    if argv and argv[0] == "done" and real_users and role in ("reviewer", "reviewer-pr"):
        if len(argv) == 3 and argv[1] in RISK_KINDS and argv[2].strip():
            return {"kind": "done", "risk": argv[1], "why": argv[2].strip()}
        raise config.Error(RISK_QUESTION)
    if argv == ["done"]:
        return {"kind": "done"}
    if argv and argv[0] == "dispute":
        if len(argv) < 3 or not argv[2].strip():
            raise config.Error('use dispute with path:line, "why it is wrong" and evidence')
        kind, site, why, *args = argv
        site, finding = dispute_finding(site, findings)
        what = finding["what"]
    else:
        if not argv or argv[0] not in ("finding", "follow-up") or len(argv) < 4:
            raise config.Error("use finding or follow-up with path:line, what, why it matters and evidence, dispute, or done alone")
        kind, site, what, why, *args = argv
    if not what.strip() or not why.strip():
        raise config.Error("supply both what is wrong and why it matters")
    on_line = False     # whether the site is a line of the owner's asks (`asks.words`)
    if owner_check(role, shared_quote_dir):
        from . import asks
        named, _, number = site.rpartition(":")
        on_line = Path(workspace, named).resolve() == Path(workspace, asks.FILE).resolve()
        if on_line:     # ak takes the owner's words from that line, never from the turn
            args = [] if args else ["--quote", asks.words(lines, number)]
        if kind != "finding" or len(args) != 2 or args[0] != "--quote" or not args[1].strip():
            raise config.Error('use finding with asks.md:N alone, or with --quote "exact words from the owner\'s message or answer"')
    flags = {}
    for i in range(0, len(args), 2):
        flag = args[i]
        if flag not in ("--run", "--quote", "--before", "--requirement") or flag in flags or i + 1 == len(args):
            raise config.Error("use one evidence flag, --run COMMAND or --quote LINES, and --before PROOF for a follow-up that predates the task")
        flags[flag] = args[i + 1]
    if ("--run" in flags) == ("--quote" in flags) or not (flags.get("--run") or flags.get("--quote") or "").strip():
        raise config.Error("supply evidence with exactly one of --run COMMAND or --quote LINES")
    if kind == "follow-up" and "--before" in flags and not flags["--before"].strip():
        raise config.Error("--before names the base or an ancestor commit, or verbatim lines from the named file at base")
    if kind == "follow-up" and "--before" not in flags and "--run" not in flags:
        raise config.Error("a follow-up without --before needs --run: its command becomes the check that fixes it")
    if kind != "follow-up" and "--before" in flags:
        raise config.Error("use follow-up for a defect that existed before the task")
    # only a task review has a task to cite, which `prompts.cite` reads where the loop saved it
    requirement = flags.get("--requirement")
    if requirement is not None and (role != "reviewer" or kind != "finding" or "--run" not in flags):
        raise config.Error("--requirement cites the task only beside --run on a task review's finding")
    if requirement is not None and (not requirement.strip() or requirement.splitlines() != [requirement]):
        raise config.Error("--requirement takes one nonblank line of the task's own words")
    try:
        root, path, line = checked_site(
            site, workspace, flags.get("--quote"),
            # only these two read a private checkout (`turns.call_retrying`)
            masked if role in ("reviewer", "reviewer-pr") else (), commit)
    except config.Error:
        listed = finding if kind == "dispute" else next(
            (row for row in findings if site == f"{row['path']}:{row['line']}"), None)
        if listed is None or "--quote" in flags:
            raise
        # a fix deleted the line or the file this finding was handed or listed at: the site it
        # was named at is still its own, to dispute or to hand in again by a command
        root = Path(workspace).resolve()
        path, line = root / listed["path"], int(listed["line"])
    # `item_text` writes the site as text and `handback.followup_place` reads it back from there,
    # a listed site's as much as one found
    name = str(path.relative_to(root))
    if re.search(r"[\r\n]|:\d", name) or name != name.strip():
        raise config.Error("name a file whose path holds no line break, no colon before a digit "
                           "and no whitespace at either end: ak reads the site back from its "
                           "path:line text")
    if words and not on_line and not any(
            flags["--quote"] in each for each in ([words[name]] if name in words else words.values())):
        raise config.Error("quote the owner's own words: a card's question or an `ak:` line is not theirs")
    command = flags.get("--run")
    if kind == "follow-up" and command and not plan_check(command, root):
        raise config.Error("write a follow-up's --run as one shell command, without backticks, "
                           "line breaks or this checkout's path: it becomes its fix run's done-when")
    guard = command and exit_guard(command)
    if guard:
        raise config.Error(f"`{guard}` makes the command pass whatever the code does, so its replay "
                           "could call a defect fixed, or win a dispute, without testing anything; "
                           "write a command whose exit is the check's")
    if kind == "dispute" and objected(finding, {"run": command, "quote": flags.get("--quote")}, turned_down):
        raise config.Error("a review turned that very evidence down against this finding's proof: mend "
                           "it, or dispute it with other evidence")
    if on_line or (kind == "finding" and "--quote" in flags
                   and str(Path(name).parent) == shared_quote_dir):
        records = (row for row in records if row["kind"] != "finding"
                   or (row["what"], row["why"]) == (what, why))
    same = name, line, flags.get("--run"), flags.get("--quote")
    if kind != "dispute" and any(site_proof(row) == same for row in records):
        raise config.Error(f"{name}:{line} with that proof is handed in already")
    if "--quote" in flags:
        evidence = {"quote": flags["--quote"]}
    else:
        from . import gitcall
        # ak runs it again on the commit alone, where a test only this copy holds fails for want of
        # itself, with the exit it had here. 20 of 15,683 reviews left anything there (Dec 2026)
        if reviewing and (own := gitcall.reviewer_edits(root)):
            names = ", ".join(p if p.isprintable() else repr(p) for p in own[:3])
            raise config.Error(
                f"{names} changed in this copy since the review began. ak tries your command on the commit "
                "alone. Put the copy back, have the command write and remove what it needs, and hand it in again.")
        env = dict(os.environ)
        env.pop(ENV, None)
        env.pop(CONTINUE, None)
        env.pop(FINDINGS_ENV, None)
        # Spool rather than holding an arbitrarily large reproduction in memory.
        with tempfile.TemporaryFile(dir=root) as output:
            result = subprocess.run(["bash", "-c", flags["--run"]], cwd=root, env=env,
                                    stdout=output, stderr=subprocess.STDOUT)
            text = output_excerpt(output)
        if kind == "finding" and result.returncode == 0:
            raise config.Error("the command exited 0; write it to fail while the defect exists, or use --quote")
        if kind == "follow-up" and "--before" not in flags and result.returncode == 0:
            raise config.Error("the command exited 0; write it to fail while the defect exists")
        if kind == "dispute" and result.returncode != 0:
            raise config.Error("a dispute's command must exit 0 to show the behaviour is right")
        evidence = {"run": flags["--run"], "returncode": result.returncode,
                    "output": text}
        if kind == "finding":
            # a fault proven once more, "(clean proof)" behind its words, keeps its first ones, an earlier
            # review's too, and so counts once (`Review.faults`).  One whose words hold another's whole is
            # that one: so were 6 of 1,059 pairs on one line from 8 Dec 2026 to 2 Jan 2027, each one fault.
            # Words alike are not enough: "loses its tax" and "loses its discount" are two to mend.
            what = next((row["what"] for row in (*findings, *disputes, *records)
                         if "what" in row and (row["path"], row["line"]) == (name, line)
                         and (holds(what, row["what"]) or holds(row["what"], what))), what)
    row = {"kind": kind, "path": name, "line": line,
           "what": what, "why": why, "evidence": evidence}
    if kind == "follow-up" and "--before" in flags:
        row["before"] = flags["--before"]
    if requirement is not None:
        row["requirement"] = requirement
    if kind == "dispute":
        row["finding"] = finding
    return row


def answer(finding, records):
    return next((row for row in reversed(records)
                 if row["kind"] in ANSWERS and row["finding"] == finding), None)


def check_disputes(turn, records):
    unanswered = [f"{site} - {row['what']}" for site, row in numbered(turn.get("disputes", []))
                  if not answer(row["finding"], records)]
    if unanswered:
        raise config.Error("done refused: unanswered disputes:\n" + "\n".join(unanswered)
                           + "\n" + command_help.ANSWER_DISPUTES)


def failed_checks(turn, commands, until=None):
    from . import record, worker
    timeout = shutil.which("timeout")
    if not timeout:
        return []
    checks = turn.get("checks", {})
    deadline = until or time.monotonic() + checks.get("limit", record.CEILING_HOURS * 3600)
    env = dict(os.environ)
    for key in (ENV, CONTINUE, FINDINGS_ENV, CHECKS_ENV):
        env.pop(key, None)
    failed = []
    for name, command in commands:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        # The worker already has its checkout and sandbox; never reset its uncommitted fix.  The
        # box's temporary folder, not the run's (`record.scratch`): in the box's own pid
        # namespace this process's pid names another one outside it.
        with tempfile.TemporaryDirectory() as cache, \
                tempfile.NamedTemporaryFile(dir=cache) as output:
            env["PYTHONPYCACHEPREFIX"] = cache
            try:
                # A timeout kills the group, distinct from a check that itself exits 124.
                code, _, killed = worker.limited(
                    [timeout, "-s", "KILL", str(left), "bash", "-c", command], left,
                    silence=checks.get("silence", record.SILENCE_MINUTES * 60),
                    # The declared bound holds off the turn's silence, not this check's.
                    declared=lambda pid: False, activity=output.name, output=output,
                    cwd=turn["workspace"], env=env, stdin=subprocess.DEVNULL,
                    stderr=subprocess.STDOUT)
            except (FileNotFoundError, PermissionError):
                continue
            if proof_failed({"returncode": code, "killed": killed}):
                tail = "\n".join(output_excerpt(output).splitlines()[-10:])
                failed.append(f"{name} [exit {code}]\n{tail}")
    return failed


def failed_proofs(turn, proofs):
    """`failed_checks` of a review's proofs, each asked in a copy of the checkout as it stands, which goes
    with what the proof did there (the owner, 23 Dec 2026: `prompts.proof_on`); in the checkout itself
    only where no copy starts. A proof that ends its copy before the answer blocks no more than any
    signalled one (`proof_failed`)."""
    from . import record, worker
    checks = turn.get("checks", {})
    until = time.monotonic() + checks.get("limit", record.CEILING_HOURS * 3600)
    only = {"workspace": turn["workspace"], "checks": {"silence": checks["silence"]} if "silence" in checks else {}}
    ask = ("import json, sys; sys.path.insert(0, sys.argv[1]); from agentkit import hand_in; "
           "print(flush=True); "    # says the copy started: from here on its proof never runs in the checkout
           "print(json.dumps(hand_in.failed_checks(*json.load(sys.stdin.buffer))))")
    failed = []
    for proof in proofs:
        left = until - time.monotonic()
        # Never TMPDIR, which may lie in the checkout: the box writes beside this file, and a copy holds
        # no place that outlives it. Every box needs /var/tmp (`box.TRANSIENT`).
        with tempfile.NamedTemporaryFile(dir="/var/tmp") as said, \
                tempfile.TemporaryFile(dir="/var/tmp") as payload:
            with suppress(OSError, ValueError, subprocess.SubprocessError, config.Error):
                # On stdin, never argv: JSON escaping can expand a valid command past Linux's 131,072-byte cap.
                payload.write(json.dumps([only, [proof], until]).encode())
                payload.flush()
                payload.seek(0)
                worker.boxed([sys.executable, "-I", "-c", ask, str(config.REPO)],
                             left, first="true", silence=left, activity=said.name, output=said, cwd=turn["workspace"],
                             env=dict(os.environ), stdin=payload, stderr=subprocess.DEVNULL)
            said.seek(0)
            if answer := said.read():
                with suppress(ValueError):
                    failed += json.loads(answer)
            else:
                failed += failed_checks(turn, [proof], until)
    return failed


def check_fixer_proofs(turn, records):
    disputed = [row["finding"] for row in records if row["kind"] == "dispute"]
    failed = failed_proofs(turn, [
        (f"{site} - {finding['what']}", command)
        for site, finding in numbered(turn.get("findings", []))
        if finding not in disputed and (command := finding["evidence"].get("run"))])
    if failed:
        raise config.Error("done refused: earlier findings still fail:\n" + "\n".join(failed)
                           + '\nFix the code or dispute the finding with '
                           '`ak hand-in dispute path:line "why" --run COMMAND` '
                           'whose command exits 0.')


def oversize(wt, base, head, limit):
    """The refusal and lines over `limit` for a turn before the first review, counted as the gate
    after the turn counts `head`, the commit the loop makes of this workspace
    (`roundloop.first_review_ceiling`), so whoever added them learns it with the work in front of it."""
    from . import transitions
    if limit == "no limit":
        return None, None
    lines = transitions.diff_lines(wt, base, head, added_only=True)
    carried = transitions.carried_lines(wt, base, head)
    why = transitions.first_review_refusal("this change", lines, limit, carried)
    if not why:
        return None, None
    # A cut that drops asked-for behaviour fails review or the checks later, at more cost than a split.
    # So does packing code denser: a real executor told its limit (5 Nov 2026) wrote each function
    # on one line to fit, which a reviewer reads no faster than the lines it saved.
    why += ("\nMake the same change in fewer lines, every asked-for behaviour kept and "
            "every line formatted as the project formats code (a denser line is no smaller a change), "
            'or hand in `ak hand-in blocked "why"` naming the pieces it splits into.')
    return why, lines - carried - limit


def check_workspace(channel, rows):
    from . import change_rules, gitcall
    turn = rows[0]
    checks = turn.get("checks", {})
    if not checks.get("base") or checks.get("scratch"):
        return
    wt, base = turn["workspace"], checks["base"]
    with gitcall.leftover_commit(wt, checks.get("artifacts", ()), channel.parent) as (head, index):
        # A merge the loop will commit moves the base, as `roundloop.follow_target` will.
        base = gitcall.integrated_base(wt, base, checks.get("upstream"), head)
        scope = change_rules.files_scope(wt, base, checks.get("files", ()), head=head)
        rules = change_rules.rules_check(wt, base, head=head, env=index, at_ceiling=checks.get("at_ceiling"),
                                         reverts=checks.get("reverts"))
        size, over = oversize(wt, base, head, checks.get("lines", "no limit"))
    if over is not None:
        turn["size_refusals"] = turn.get("size_refusals", 0) + 1
        turn["min_lines_over"] = min(turn.get("min_lines_over", over), over)
        with suppress(OSError):    # A lost measurement must not hide the refusal.
            write(channel, rows)
    if failure := "\n".join(filter(None, (scope, rules, size))):
        raise config.Error("done refused: " + failure)


def main(argv):
    if command_help.show("hand-in", argv):
        return 0
    path = os.environ.get(ENV)
    if not path or not Path(path).is_file():
        raise config.Error("hand-in needs an active worker turn; use it from the worker's shell")
    try:
        channel = Path(path)
        lock = os.open(channel.parent, os.O_RDONLY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            rows = [json.loads(line) for line in channel.read_text(encoding="utf-8").splitlines()]
            if not rows or rows[0].get("kind") != "turn":
                raise config.Error("the worker turn's record file is invalid; ask the loop to retry")
            if any(row.get("kind") in CLOSING for row in rows):
                raise config.Error("this turn is already closed; hand in records before done, blocked or not-needed")
            checks = rows[0].get("checks", {})
            asked = checks.get("asks", {})
            if "said" in asked and argv != ["done"]:
                raise config.Error("write asks.md and finish with `ak hand-in done`")
            role = rows[0].get("role", "reviewer")
            if argv and argv[0] == "done" and role.startswith("reviewer"):
                check_disputes(rows[0], rows[1:])
            row = checked(argv, rows[0]["workspace"], role,
                          rows[0].get("findings", []), rows[0].get("disputes", []), rows[1:],
                          shared_quote_dir=checks.get("shared_quote_dir"),
                          lines=asked.get("lines", ()), words=asked.get("words"),
                          masked=checks.get("masked", ()), commit=checks.get("commit"),
                          real_users=bool(checks.get("real_users")),
                          turned_down=checks.get("turned_down", ()))
            if row["kind"] == "done" and asked:
                from . import asks
                if why := (asks.refusal(rows[0]["workspace"], asked["said"], asked["keep"]) if "said" in asked
                           else asks.unanswered(asked, rows[1:])):
                    raise config.Error("done refused: " + why)
            if row["kind"] == "done" and not role.startswith("reviewer"):
                check_workspace(channel, rows)
                failed = failed_checks(rows[0], [(f"$ {cmd}", cmd)
                                               for cmd in checks.get("commands", [])])
                if failed:
                    raise config.Error("done refused: task checks still fail:\n" + "\n".join(failed)
                                       + '\nFix the cause or hand in `ak hand-in blocked "why"`.')
                if rows[0].get("role", "").startswith("fixer"):
                    check_fixer_proofs(rows[0], rows[1:])
                # Again: those commands can write here too, as a formatter does, and the loop commits
                # what they leave.  The first look spares a refused change their wait.
                check_workspace(channel, rows)
            if row["kind"] in ANSWERS and (old := answer(row["finding"], rows)):
                rows.remove(old)
            write(channel, [*rows, row])
        finally:
            os.close(lock)
    except (OSError, ValueError, KeyError, AttributeError) as exc:
        raise config.Error("cannot hand in this record: " + " ".join(str(exc).split())) from None
    return 0
