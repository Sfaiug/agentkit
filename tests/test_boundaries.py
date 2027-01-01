"""Boundaries: each piece of knowledge has one home, and the copies outside it only shrink.

A rule names the knowledge, a pattern `git grep` finds it by, the pathspecs that are its home,
and `max`: the count of matching lines outside that home on the day the rule was written.
A rule's `names` are what the pattern also finds that is not that knowledge, such as ak's own
names or another rule's: a line counts only if the pattern still finds something once they are
taken out of it.
A rule with `receivers` instead counts the lines of ak's own Python, as on disk, where an
attribute on one of those spellings of its home's module, as written, names one of that module's
recovery helpers (tests/every_file.py RECOVERY), each at the line the attribute ends on.
A rule with `statements` matches its pattern in each statement of that Python, its lines joined,
for knowledge named by two words that wrapping a call puts on two lines.
A rule with `asks` counts in that Python too, what only asks for one of those words left out
(`unasked`), and by `git grep` in every other file.
A count above `max` fails with every path:line; a count below it passes and says which `max`
to lower.  Any task may lower a `max` in the area it touches, and no task raises one.
Existing maxima cannot exceed origin/main's; an unreadable target skips that comparison.
The files every model ak runs is handed whole have a word `max` that only goes down the same way.
Offline: `git grep` over the tracked files of this checkout, and Python's parse of its files.
"""

import ast
import functools
import importlib.util
import io
import re
import subprocess
import tokenize
import unicodedata
import unittest
from pathlib import Path

from every_file import PRODUCT, RECOVERY, python_files

REPO = Path(__file__).resolve().parents[1]

# Tests pin knowledge with fixtures, and docs describe it to a reader: both follow the code
# wherever it lives, so the rules count where the product itself keeps a copy.
SCOPE = ("--", ".", ":!tests/", ":!*.md")

RULES = [
    # Omitted reviewers follow the same record's builders. A second reader can mistake
    # an explicit empty list for the old implicit choice. Four readers moved from config.py
    # to role_choices.py (down from 20).
    {"name": "implicit reviewers",
     "flags": (),
     "pattern": r"""\.get\(["']reviewers["'], [^)]*workers|["']reviewers["']: \w+\[["']workers["']\]|"""
                r"workers if reviewers is None else|reviewers if reviewers is not None else workers|"
                r"review_bound if review_bound is not None else bound",
     "home": ("agentkit/role_choices.py",),
     "max": 14},
    # Only the role choices module knows where additional efforts live.
    {"name": "role choices field",
     "flags": (),
     "pattern": r"""["']role_choices["']""",
     "home": ("agentkit/role_choices.py",),
     "max": 0},
    # Live session selection across refreshes and Enter belongs to apply_panel.SessionSelection:
    # seat-identity matching and All/group/Only/session marking stay in one home.
    {"name": "apply session selection",
     "flags": (),
     "pattern": r"\bseat_token\(|session_rosters\.members\(|\[0\] == [\"']only[\"']|"
                r"kept\.keys\(\)\.isdisjoint\(",
     "home": ("agentkit/apply_panel.py",),
     "max": 0},
    # Lifecycle reads belong to the lightweight reader, so a completed tool never needs
    # the screen watcher. The two reads formerly in watch.py have moved here together.
    {"name": "lifecycle fact interpretation",
     "flags": (),
     "pattern": r'fact\.get\("event"\)|hook_facts_path\([^)]*\)\.read_text',
     "home": ("agentkit/lifecycle.py",),
     "max": 0},
    # The old wrapper owned four blocking transfer/drain sites. One relay now
    # owns both directions, so another injector cannot reintroduce their cycle.
    {"name": "terminal relay",
     "flags": (),
     "pattern": r"\b(to_child|to_owner)\b|write_all\((master_fd|stdout_fd)|"
                r"select\.select\(\[master_fd",
     "home": ("agentkit/pty_relay.py",),
     "max": 0},
    # Scoreboard formulas and display words stay together so a change has one home.
    {"name": "scoreboard",
     "flags": (),
     "pattern": r"\b(first_round|token_share|code_lines|readme_words|agents_words)\b|"
                r"Scoreboard \(reported tokens|no runs ended|median tokens per merged run",
     "home": ("agentkit/scoreboard.py",),
     "max": 0},
    # Process cleanup must use the worker's marker, so every ak home sweeps only its runs.
    {"name": "run marker",
     "flags": (),
     "pattern": r"AGENTKIT_RUN\b",
     "home": ("agentkit/worker.py",),
     "max": 0},
    # Host and cgroup readings have one reader: paths and counter names in code or
    # comments outside host.py count as another copy of how the host reports them.  A machine
    # reached over ssh has no host.py to import: tools/machine.sh reads it there.  A suite piece's
    # own cgroup is the next rule's.
    {"name": "host readings",
     "flags": (),
     "pattern": r"/proc/meminfo|/proc/loadavg|/sys/fs/cgroup|cgroup\.freeze|"
                r"\b(cpu|memory|pids)\.(pressure|stat|max|high|current|events)\b|"
                r"\bmemory\.swap\.current\b|CGROUP_ROOT",
     "names": r"/sys/fs/cgroup/(memory\.(events|peak|max)|cpu\.stat)",
     "home": ("agentkit/host.py", "tools/machine.sh"),
     "max": 0},
    # The boot, and the clocks and boot a key sets, have one reader: the boot a key sets is then
    # the one the whole of ak sees.
    {"name": "the boot",
     "flags": (),
     "pattern": r"random/boot_id|AK_NOW\b",
     "home": ("agentkit/pair_clock.py",),
     "max": 0},
    # A suite piece in the helper's VM or container has no host.py either: it counts its own
    # cgroup's kills for memory and reads what it used, and reads nothing else of the host.
    {"name": "a suite piece's own cgroup",
     "flags": (),
     "pattern": r"/sys/fs/cgroup/(memory\.(events|peak|max)|cpu\.stat)",
     "home": ("tools/helper/piece.sh",),
     "max": 0},
    # Machine-wide counters are read locally by host.py and over ssh by the Linux helper.
    {"name": "machine stat",
     "flags": (),
     "pattern": r"/proc/stat\b",
     "home": ("agentkit/host.py", "tools/helper/linux.sh"),
     "max": 0},
    # A process's stat and statm fields have one reader: host.proc_stat names them, and
    # host.resident_bytes counts pages. box_supervisor.py runs as its own script inside the
    # worker's walls, and proc_snapshot.py under sudo with no agentkit imports: each keeps a
    # copy. A Mac's turn VM runs /bin/bash alone with no host.py: tools/helper/mac.sh reads it
    # there.
    {"name": "process stat",
     "flags": (),
     "pattern": r'"stat"|"statm"|/stat\b|/statm\b',
     "names": r"/proc/stat\b",
     "home": ("agentkit/host.py", "tools/helper/mac.sh"),
     "max": 3},
    # The heavy-suite turn owns its lock files, landing wait marker and child flag.
    {"name": "heavy suite turn",
     "flags": (),
     "pattern": r"\.heavy-|landing_since|AK_HEAVY_TURN",
     "home": ("agentkit/gate.py",),
     "max": 0},
    # A proposed split proves itself in `ak pieces` alone: its line as pieces 1/3, 2/3 and 3/3,
    # their names held to its own whole run's (`gate.unlike`).  A copy in landing, selection or
    # a retry would hold runners already split to a proof only a new split is given.  None
    # outside on the day the proof gained its whole run.
    {"name": "the split proof",
     "flags": (),
     "pattern": r"\b[123]/3\b|\bunlike\(",
     "home": ("agentkit/gate.py",),
     "max": 0},
    # Run admission owns its lock and polling knob.
    {"name": "run admission",
     "flags": (),
     "pattern": r"\.slots\.lock|AK_SLOT_POLL",
     "home": ("agentkit/gate.py",),
     "max": 0},
    # A harness is its adapter pair and its plugin, and a model is bound to its harness and
    # provider by one config.default.toml entry: every other copy of a name is harness
    # knowledge that adding, renaming or dropping a harness has to find and change.
    # A seat plugin's folder is named for its harness and goes with it, so nothing in it is a
    # copy to find.
    {"name": "harness and provider names",
     "flags": ("-i", "-w"),
     "pattern": "claude|codex|muse|opencode|grok|grokbuild|antigravity|gemini|anthropic|openai"
                "|xai|mimo|[\"']meta[\"']|[\"']google[\"']",
     "home": ("adapters/", "agentkit/harness/", "config.default.toml", "hooks/opencode-seat/"),
     "max": 165},
    # What a refusal from a provider looks like is the harness's to say (adapters/*.toml,
    # its plugin): a copy in the loop or the watcher is a second classifier to keep in step.
    # Every provider word counts, in code or comment, but none of ak's own names: the
    # `quota_dry` mark and its `QuotaDry` stop, the tests' `.run-quota-` dirs, the cgroup CPU
    # quota (`cpu_quota`, systemd's `CPUQuota`, the user unit's `unit_quota`), the
    # usage-limit reset and its credits as the name of a feature, a spare check's room
    # (`spare_capacity`), and GitHub's hourly API allowance (gh's `api rate_limit` endpoint and
    # the `github_rate_limit` key that waits on it).
    {"name": "provider failure words",
     "flags": ("-i",),
     "pattern": "rate[ _-]?limit|quota|capacity|overload|usage[ _-]?limit",
     "names": r"quota[_-]?dry|run-quota|(cpu|unit)[ _]?quota|usage[ -]limit (reset|credit)"
              r"|(\"api\", \"|github_)rate_limit|\bspare_capacity\b",
     "home": ("adapters/", "agentkit/harness/"),
     "max": 56},
    # The run loop, admission and a stop write run.json through its one writer.
    # Called through the module (`record.save_state`); watch.py's own `save_state` writes the
    # watcher's state, not a run record.
    {"name": "run-record writes",
     "flags": (),
     "pattern": r"\.save_state\(",
     "home": ("agentkit/run.py", "agentkit/gate.py", "agentkit/stop.py", "agentkit/turns.py",
              "agentkit/transitions.py",
              "agentkit/handback.py",
              "agentkit/roundloop.py",
              "agentkit/deliver.py"),
     "max": 0},
    # A full inventory of the runs is the records API's to give: a scan elsewhere reads every
    # record, ended runs' of years too, and through `runs()` keeps each whole for the process's
    # life, to answer one question a query in record.py answers from the fields it needs, kept
    # compact while their files do not change (`record.branches`, a new worktree's names).  The
    # fewer callers scan, the less each process holds and the fewer places a change in how
    # records are kept must reach.  From 58 when written to 53 after landing line ranking;
    # 47 once admission counted only runs not ended (`record.unended`); 46 once duplicate launch
    # checks selected active runs (`record.matching`); 44 once deliveries selected possible peers;
    # 42 once git housekeeping read only who writes which checkout (`record.git_users`);
    # 34 after replacement reviews reused compact run fields.
    # 33 after the final session check began reading the archive one run at a time.
    {"name": "full run scans",
     "flags": (),
     "pattern": r"\b(record|run_record)\.(runs|runs_now|run_dirs)\(",
     "home": ("agentkit/record.py",),
     "max": 33},
    # A run's writer owns the temporary files and recovery lock it leaves on disk.
    {"name": "run record write",
     "flags": (),
     "pattern": r"run\.tmp|delivery\.tmp|recovery\.lock",
     "home": ("agentkit/record.py",),
     "max": 0},
    # A live loop writes its record through `Loop.write`, which keeps what the watcher or a
    # rename put there since; a whole save of its memory would put the old record back.
    {"name": "a live loop's whole saves",
     "flags": (),
     "pattern": r"save_state\((self\.)?lp\.",
     "home": (),
     "max": 0},
    # A seat's files are named once, so a rename, a forget or a new store moves them all.
    {"name": "per-seat state file names",
     "flags": (),
     "pattern": r"(session|notify|card|seat|hook|compact|stop|plan|title|rulebook)-"
                r"(\{[^}]*\}|\$\{?[A-Za-z_]+\}?|\*)\.(json|md)"
                r"|len\([\"'](session|notify|card|seat|hook|compact|stop|plan)-[\"']\)",
     "home": ("agentkit/config.py",),
     "max": 3},
    # A rename leaves a pointer at the old name; each implementation's config follows it.
    # A walk outside config is one more place to keep in step with how renames chain.
    # The one left is seat-state.sh's jq walk.  OpenCode's own `session.renamed` event is no
    # pointer.
    {"name": "rename chain walks",
     "flags": (),
     "pattern": r"[\"']renamed[\"']|\.renamed([^A-Za-z0-9_]|$)",
     "names": r"session\.renamed",
     "home": ("agentkit/config.py",),
     "max": 1},
    # The recorded ending of a turn has one decider. The native hook and the tick
    # supply their own evidence and census; parked-work and wait precedence stay in stop.py.
    {"name": "recorded turn ending",
     "flags": (),
     "pattern": r"^def recorded_ending\(|^def (waiting|parked)\(seat|"
                r"if not (parked|undecided) and",
     "home": ("agentkit/stop.py",),
     "max": 0},
    # A task file's format is read in one module: a pattern for its front-matter fence
    # (`^---\n`) or its `## Done when` heading is a second reader to keep in step.  A task
    # written out (`## Done when\n```bash`) is no reader, and `FRONT` reads AGENTS.md's front
    # matter, the repository's declarations, not a task's.
    {"name": "task file format",
     "flags": (),
     "pattern": r"\^---\\n|Done when\\s",
     "names": r"FRONT = re\.compile\(r\"\^---\\n",
     "home": ("agentkit/task.py",),
     "max": 0},
    # A job's receipt has one home: every read, write, path or fingerprint of it -- gc's,
    # status's, resume's and the menu's included -- asks its job module, so a line elsewhere that
    # names its file, in code or in a comment, is a second idea of where a job keeps it.
    {"name": "job receipt",
     "flags": (),
     "pattern": r"job\.json",
     "home": ("agentkit/job.py",),
     "max": 0},
    # Kept machine readings live in state/readings/*.jsonl and only readings.py reads or writes
    # them, so every caller asks readings.py rather than parsing the day files itself.
    {"name": "machine readings format",
     "flags": (),
     "pattern": r"""["']readings["']|readings/""",
     "home": ("agentkit/readings.py",),
     "max": 0},
    # A run's state words are grouped once, in record.py (ACTIVE, FAILED, ENDED, GOING): a
    # literal group elsewhere is a second copy that a new state word would miss. install.sh
    # reads run records before agentkit is installed, so it keeps its own.
    {"name": "run state groups",
     "flags": (),
     "pattern": r'\("(queued|running)", "(queued|running)"[,)]|"fail", "error", "blocked"|'
                r'^(ENDED|GOING) = ',
     "home": ("agentkit/record.py",),
     "max": 1},
    # A run's worktree goes one way: the repo's `cleanup:` line, then git, then its `ak/`
    # branch. Each call of the cleanup line outside worktrees.py spells that order again.
    {"name": "run worktree removal",
     "flags": (),
     "pattern": r"run_repo_cleanup\(",
     "home": ("agentkit/worktrees.py",),
     "max": 0},
    # The next three are asked elsewhere and written at home alone.  Each line naming one, or
    # statement for the third, counts, whatever else it does with it: a pattern of the ways to write
    # one missed more at each review.
    # A checkout whose work could not be saved is marked, and stays while it is: unmarked
    # elsewhere, the only copy could go.
    {"name": "kept checkout",
     "flags": (),
     "pattern": r"\bcheckout_kept\b",
     "asks": ("checkout_kept",),
     "home": ("agentkit/worktrees.py",),
     "max": 0},
    # A job's receipt written past job.py is written past the claim that keeps two schedulers off
    # one job.  Three lines print where its receipt is.
    {"name": "job receipt path",
     "flags": (),
     "pattern": r"\breceipt_path\(",
     "asks": ("receipt_path",),
     "home": ("agentkit/job.py",),
     "max": 3},
    # How a seat's `ak wait` ended, and that it was told, is `wait_mark`'s to write, which first
    # makes sure the seat still has that wait.  notify.py clears a wait, and deliver.py copies a
    # mark of a run's own wait for its landing.
    {"name": "how a wait ended",
     "statements": True,
     "pattern": r"""\bwait\b.*\b(told|over)(["']|=)|\b(told|over)(["']|=).*\bwait\b|"""
                r"seat_(write|put)\(.*\bwait\b",
     "asks": ("told", "over"),
     "home": ("agentkit/watch.py",),
     "max": 2},
    # A recovery helper is its module's alone: each call of one elsewhere, or use as a callback,
    # is one more way into recovery that a change to it has to find (a from-import of one fails
    # tests/every_file.py).  A spelling counts whatever it is bound to: following Python's
    # aliases misled three rounds, and the names ak gives each module reach every site.  Five on
    # the day written, all a job's: run.py's resume, background start and job loop, stop.py's
    # explicit stop and the watcher's relaunch of a job whose launcher is gone.
    {"name": "job recovery helpers",
     "receivers": ("jobs", "job", "agentkit.job"),
     "home": ("agentkit/job.py",),
     "max": 5},
    {"name": "watch recovery helpers",
     "receivers": ("watch", "_watch", "agentkit.watch"),
     "home": ("agentkit/watch.py",),
     "max": 0},
    {"name": "worktree recovery helpers",
     "receivers": ("worktrees", "agentkit.worktrees"),
     "home": ("agentkit/worktrees.py",),
     "max": 0},
    # Typing into a seat is the tick's, under its lock: a second typer needs claims and
    # delivery reports that each review round found a new race in (#439, 3 rounds).  The
    # guard names the typing commands to refuse them in a seat; each call outside watch.py
    # into a watch function that types is the one typer of its kind of line.
    {"name": "typing into a seat",
     "flags": (),
     "pattern": r"\"(send-keys|paste-buffer|send-prefix)\"|"
                r"watch\.(_send_line|_send_enter|type_into|type_checked|type_at_prompt|revive|"
                r"tell_gone|ask_inbox|after_merge_deliver|sync_title)\(",
     "home": ("agentkit/watch.py", "agentkit/guard.py"),
     "max": 8},
    # Every unit ak starts is started by orch.py, which decides what ends it: a seat's scope
    # and detached work's end with what they started, and a run's is stopped by its reaper.
    {"name": "unit starts",
     "flags": (),
     "pattern": r"\"systemd-run\"|StartTransientUnit",
     "home": ("agentkit/orch.py",),
     "max": 0},
    # Foreground and detached callers share the receipt and plain fallback in orch.py.
    {"name": "slice placement protocol",
     "flags": (),
     "pattern": r"\b(WITNESS|marked_pid|stop_placed)\b",
     "home": ("agentkit/orch.py",),
     "max": 0},
    # ak draws only in its one look's two shades (12, 20 Nov 2026), one table in each build, a
    # file of its own, and no name is drawn in a colour of its own.  A git file mode and the
    # zeros padding a fraction of a second are six digits in quotes, no colour.
    {"name": "colours",
     "flags": (),
     "pattern": r"#[0-9a-fA-F]{6}\b|[\"'`][0-9a-fA-F]{6}[\"'`]",
     "names": r'"100(644|755)"|"0{6}"\)\[:6\]',
     "home": ("agentkit/themes.py",),
     "max": 0},
    # A character has one shape in every terminal only where the terminal draws it itself (Box
    # Drawing and Block Elements) or every font it opens with carries it: SF Mono, Menlo,
    # JetBrains Mono, Cascadia Mono and DejaVu Sans Mono hold Windows-1252, `−≈≤≥` and
    # `●○■□✓▸◂←↑→↓⏎␣` (docs/cli-design.md, Characters).  Any other is borrowed from whatever font
    # the terminal finds, at another size and width in each.  The pattern is any byte past ASCII,
    # written as bytes because git's -E has no \x; `names` is the set past ASCII.  Its home is
    # where a character is not a screen's: the patterns ak reads another program's screen by, and
    # what it sends to Discord or a phone.
    {"name": "a character terminal fonts do not carry",
     "flags": (),
     "pattern": "[^\x01-\x7f]",
     "names": "[\u00a0-\u00ff€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ−≈≤≥\u2500-\u259f●○■□✓▸◂←↑→↓⏎␣]",
     "home": ("agentkit/watch.py", "adapters/*.toml", "agentkit/notify.py", "agentkit/alive.py"),
     "max": 3},
]

# Every model ak runs is handed these whole, so each word costs every task some of its attention
# (the owner's yes, 15 Oct 2026, set at their size of 16 Oct).  A line added makes room: a rule
# turned into a check, what one area needs moved to a comment at that code, or what is stale
# deleted.  No task raises a max; the owner raises one by merging that change by hand.
WORDS = {"AGENTS.md": 1079, "orchestrator.md": 1775}


# Each recovery helper's home: the file of the module owning it.
HOMES = {helper: (module.replace(".", "/") + ".py",)
         for module, helpers in RECOVERY.items() for helper in helpers}


def product_python():
    """Each `(path, text)` of ak's own Python, as on disk."""
    for path in (path for folder in PRODUCT for path in python_files(REPO / folder)):
        # as tests/every_file.py's import check reads it, so what it refuses cannot reach here
        yield str(path.relative_to(REPO)), importlib.util.decode_source(path.read_bytes())


def statements(text):
    """Each `(line, statement)` of Python's `text`: the line it starts on, and its lines as one."""
    lines, start = text.split("\n"), None
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type == tokenize.NEWLINE:     # a line end inside a statement is an NL
            yield start, " ".join(line.strip() for line in lines[start - 1:token.start[0]])
            start = None
        elif start is None and token.type not in (tokenize.NL, tokenize.COMMENT, tokenize.INDENT,
                                                  tokenize.DEDENT):
            start = token.start[0]


def results(node):
    """Each expression `node` can come to: both branches of an `if`/`else`, never its condition."""
    return results(node.body) + results(node.orelse) if isinstance(node, ast.IfExp) else [node]


def unasked(text, names):
    """Python's `text` without what only asks for one of `names`: the key of a `.get`, or the
    function whose path is asked if it `exists()`, each also as a branch of an `if`/`else` there.
    Any other spelling counts, a question too: it is asked one of these ways instead, as following
    values through Python would have no end.  A keyword so named is written `name=`."""
    rows, spots = [row.encode() for row in text.split("\n")], []     # ast counts UTF-8 columns
    for node in ast.walk(ast.parse(text)) if any(name in text for name in names) else ():
        match node:
            case (ast.Call(ast.Attribute(ast.Name("dict"), "get"), [_, key, *_])
                  | ast.Call(ast.Attribute(attr="get"), [key, *_])):
                spots += [(asked.end_lineno, asked.end_col_offset, b"")
                          for asked in results(key) if isinstance(asked, ast.Constant)]
            case (ast.Call(ast.Attribute(attr="exists") | ast.Name("exists"), [path])
                  | ast.Call(ast.Attribute(attr="exists") | ast.Name("exists"), [],
                             [ast.keyword("path", path)])
                  | ast.Call(ast.Attribute(path, "exists"), [])):
                spots += [(asked.func.end_lineno, asked.func.end_col_offset, b"")
                          for asked in results(path) if isinstance(asked, ast.Call)]
            case ast.keyword(str(name)):
                spots.append((node.lineno, node.col_offset + len(name), rb"\1="))
    ends = re.compile(rf"\b({'|'.join(names)})(?=[\"']*$)".encode())
    for line, end, new in sorted(spots, reverse=True):      # a line's last first: none moves
        rows[line - 1] = ends.sub(new, rows[line - 1][:end]) + rows[line - 1][end:]
    return b"\n".join(rows).decode()


def references(rules):
    """By rule name, each `path:line` outside a rule's home where one of its home's recovery
    helpers is reached through one of the rule's receivers: one scan serves every rule given."""
    found = {rule["name"]: set() for rule in rules}
    helpers = {helper: rule for helper, home in HOMES.items() for rule in rules
               if rule["home"] == home}
    for where, text in product_python():
        # A helper may be written in other letters NFKC turns into it; most files still name
        # none and need no parse.
        normal = unicodedata.normalize("NFKC", text)
        if not any(helper in normal for helper in helpers):
            continue
        for node in ast.walk(ast.parse(text, where)):
            rule = helpers.get(node.attr) if isinstance(node, ast.Attribute) else None
            if rule and where not in rule["home"]:
                receiver = ast.unparse(node.value)
                # Python reads each name as NFKC normalizes it (`wªtch` is `watch`): that is no
                # spelling of ak's.
                written = re.sub(r"#.*|[\s()\\]", "", ast.get_source_segment(text, node.value))
                if receiver == written and receiver in rule["receivers"]:
                    found[rule["name"]].add((where, node.end_lineno))
    return {name: [f"{where}:{line}" for where, line in sorted(lines)]
            for name, lines in found.items()}


def counter(rules):
    """Each of `rules`' lines outside its home, given the rule: the rules with `receivers` share
    one scan, made by the first of them counted, so a file it cannot parse fails those alone."""
    shared = functools.cache(lambda: references([rule for rule in rules if "receivers" in rule]))
    return lambda rule: shared()[rule["name"]] if "receivers" in rule else outside(rule)


def outside(rule):
    """Each `path:line: text` matching the rule outside its home; a `path:line` for a rule with
    `receivers`."""
    if "receivers" in rule:
        return references([rule])[rule["name"]]
    python = dict(product_python()) if "asks" in rule else {}
    pieces = statements if "statements" in rule else lambda text: enumerate(text.split("\n"), 1)
    named = [f"{where}:{line}:{piece}" for where, text in python.items()
             if where not in rule["home"]
             for (line, piece), (_, left) in zip(pieces(text), pieces(unasked(text, rule["asks"])))
             if re.search(rule["pattern"], left)]
    if "statements" in rule:
        return named
    proc = subprocess.run(["git", "-C", str(REPO), "grep", "-n", "-I", "--no-color", "-E",
                           *rule["flags"], "-e", rule["pattern"], *SCOPE,
                           *(f":!{home}" for home in rule["home"]),
                           *(f":(exclude,literal){where}" for where in python)],
                          capture_output=True, text=True)
    if proc.returncode not in (0, 1):     # 1 is no match at all
        raise AssertionError(f"git grep failed: {proc.stderr}")
    # git ends a line at \n alone, where splitlines() would also cut one holding a U+2028
    found = proc.stdout.split("\n")[:-1]
    if rule.get("names"):
        case = re.I if "-i" in rule["flags"] else 0     # as git grep matched: `İ` folds to `i`
        found = [line for line in found if re.search(
            rule["pattern"], re.sub(rule["names"], "", line.split(":", 2)[2], flags=case), case)]
    return named + found


def left_main():
    """The commit where this change left its default branch, origin/HEAD, as ak names it
    (gitcall.default_base)."""
    # against where this change started: a commit main has since moved past (as the host's
    # live check tests) is not held to what main changed after it
    return subprocess.run(["git", "-C", str(REPO), "merge-base", "HEAD", "origin/HEAD"],
                          capture_output=True, text=True).stdout.strip() or "origin/main"


def where_change_left_main(test, path):
    """`path`'s text where this change left origin/main; an unreadable one skips `test`."""
    proc = subprocess.run(["git", "-C", str(REPO), "show", f"{left_main()}:{path}"],
                          capture_output=True, text=True)
    if proc.returncode:
        print(f"origin/main:{path} is not readable; skipping the comparison")
        test.skipTest("origin/main is not readable")
    return proc.stdout


class Boundaries(unittest.TestCase):
    def test_no_max_rises_above_origin_main(self):
        source = where_change_left_main(self, "tests/test_boundaries.py")
        # Literal parsing keeps target code from running during the comparison.
        found = {target.id: ast.literal_eval(node.value) for node in ast.parse(source).body
                 if isinstance(node, ast.Assign) for target in node.targets
                 if isinstance(target, ast.Name) and target.id in ("RULES", "WORDS")}
        maxima = {rule["name"]: rule["max"] for rule in found["RULES"]} | found.get("WORDS", {})
        for name, most in ({rule["name"]: rule["max"] for rule in RULES} | WORDS).items():
            if name in maxima:
                with self.subTest(name):
                    self.assertLessEqual(
                        most, maxima[name],
                        f"{name}: max {most} exceeds the max {maxima[name]} where this change "
                        "left origin/main; a max only goes down")

    def test_no_count_rises_above_its_max(self):
        count = counter(RULES)
        for rule in RULES:
            with self.subTest(rule["name"]):
                found = count(rule)
                self.assertLessEqual(
                    len(found), rule["max"],
                    f"{rule['name']}: {len(found)} lines outside {', '.join(rule['home'])}, "
                    f"max {rule['max']}; a max only goes down, so move the knowledge home:\n"
                    + "\n".join(found))
                if len(found) < rule["max"]:
                    print(f"{rule['name']}: {len(found)} lines, under max {rule['max']}: "
                          f"lower its max in tests/test_boundaries.py to {len(found)}")

    # `AGENTS.md` and `orchestrator.md` have word maxima. [1 Oct, 4 Oct, 16 Oct, 20 Oct]
    def test_no_file_grows_past_its_word_max(self):
        for path, most in WORDS.items():
            with self.subTest(path):
                words = len((REPO / path).read_text().split())
                self.assertLessEqual(
                    words, most,
                    f"{path}: {words} words, max {most}; a max only goes down, so make room: "
                    "turn a rule into a check, move what one area needs to its code, or delete "
                    "what is stale")
                if words < most:
                    print(f"{path}: {words} words, under max {most}: lower its max in "
                          f"tests/test_boundaries.py to {words}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
