"""Public command help, safe to print before importing operational command modules."""

import os

from . import config

WORKER_USAGE = ("usage: ak worker MODEL TASK [--workspace DIR] [--out DIR] [--session ID]\n"
                "       [--role executor|reviewer|fixer|reviewer-pr|executor-scratch|"
                "fixer-scratch|reviewer-scratch]")
NOTIFY_NEEDS = 'ak notify needs "QUESTION" [--session NAME] [--dry-run]'
NOTIFY_USAGE = f"usage: {NOTIFY_NEEDS}\n       ak notify --check"
RUN_GC = "ak run gc [--dry-run [--automatic]]"
HAND_IN_FINDING = 'ak hand-in finding PATH:LINE "WHAT" "WHY IT MATTERS" (--run COMMAND | --quote LINES)'
HAND_IN_FOLLOWUP = 'ak hand-in follow-up PATH:LINE "WHAT" "WHY IT MATTERS" (--run COMMAND | --quote LINES) [--before PROOF]'
HAND_IN_DISPUTE = 'ak hand-in dispute PATH:LINE "WHY IT IS WRONG" (--run COMMAND | --quote LINES)'
HAND_IN_UPHOLD = 'ak hand-in uphold PATH:LINE "WHY"'
HAND_IN_CONCEDE = 'ak hand-in concede PATH:LINE "WHY"'

ANSWER_DISPUTES = (f'Answer each finding left to you with `{HAND_IN_UPHOLD}` or `{HAND_IN_CONCEDE}`. '
                   "ak replays each upheld finding's own proof.")

# Each entry is (usage, description, example). Model selections remain in config.toml;
# MODEL in usage/examples stands for one of that file's keys.
COMMANDS = {
    "models": ("usage: ak models [--json]",
               "Show each role's models by the tasks they did with the team now.\n"
               "--json prints ak's own run counts, tasks, role tables, week meters and plan prices.\n"
               "In its `runs` and `own`, `live` counts what merged, not what was seen working.",
               "ak models"),
    "usage": ("usage: ak usage [--json]", "Show provider usage and worker pick order.",
              "ak usage --json"),
    "worker": (WORKER_USAGE, "Run one headless model turn from a task or prompt file.",
               "ak worker MODEL task.md --role reviewer"),
    "hand-in": (f"usage: {HAND_IN_FINDING}\n       {HAND_IN_FOLLOWUP}\n       {HAND_IN_DISPUTE}\n"
                f"       {HAND_IN_UPHOLD}\n       {HAND_IN_CONCEDE}\n       ak hand-in done\n"
                '       ak hand-in blocked "WHY"\n       ak hand-in not-needed "WHY"',
                "Hand in review evidence or close a worker turn.\n"
                "The loop names AK_HAND_IN; outside a turn this command is refused.\n"
                "Paths and lines must exist in the checkout; a quote must occur in that file.\n"
                "--run executes in the checkout and records bounded output excerpts and the exit status.\n"
                "A finding's command must fail while the defect exists; ak re-runs it on commit and base.\n"
                "Failing on base too, with that exit and the same words printed, but for those your\n"
                "run and ak's differ in, one off the change's lines is a defect from before the task, a\n"
                "follow-up, unless it passes on the commit the last review judged, with no newer\n"
                "base taken in since: it broke again.\n"
                "A task review's --run finding may cite one line of the task with --requirement TEXT;\n"
                "ak marks it present or unverified there; what is present, ## Decided aside,\n"
                "blocks though base lacks it too.\n"
                "A follow-up is a defect from before the task; --before names the base or an ancestor commit, or verbatim lines in its file at base, and its command must fail on base.\n"
                "Without --before, its --run must fail now and on the reviewed commit, and one\n"
                "passing on base is weighed as a finding, since this change caused it.\n"
                "Unproven follow-ups, and every one in a scratch review, which has no base, are dropped into Notes.\n"
                "A follow-up's --run is one line without backticks or this checkout's path.\n"
                "Only an executor or fixer may dispute a blocking finding handed to its turn; its command must exit 0.\n"
                "When findings share PATH:LINE, choose one with PATH:LINE@N.\n"
                "ak gives the next reviewer the dispute and its own proof output beside the finding.\n"
                f"{ANSWER_DISPUTES}\n"
                "A review's done waits until every handed dispute has an answer.\n"
                "done closes any turn; in a review, any blocking finding means FAIL, otherwise PASS.\n"
                "Executors and fixers use blocked when the task is impossible or has a question only its author\n"
                "can answer, or not-needed when a fix run's first turn finds the defect gone or being fixed.\n"
                "Review turns refuse blocked and not-needed; other turns refuse finding and follow-up.\n"
                "A closing record refuses later records.",
                'ak hand-in finding api.py:12 "Wrong result" "Breaks callers" --quote "return None"'),
    "hand-in finding": (f"usage: {HAND_IN_FINDING}",
                        "Hand in a finding for ak to weigh, with a failing command or quoted evidence.\n"
                        "In a task review, --requirement TEXT beside --run cites one line of the task.",
                        'ak hand-in finding api.py:12 "Wrong result" "Breaks callers" --run "python3 reproduce.py"'),
    "hand-in follow-up": (f"usage: {HAND_IN_FOLLOWUP}",
                          "Hand in a defect that existed before the task, to fix after the merge (--before proves it);\n"
                          "without --before, --run must fail on the reviewed commit, and one passing on base is weighed as a finding, since this change caused it.\n"
                          "Its command becomes the done-when of a fix run of its own.",
                          'ak hand-in follow-up api.py:12 "Wrong result" "Breaks callers" --run "python3 reproduce.py" --before "return None"'),
    "hand-in dispute": (f"usage: {HAND_IN_DISPUTE}",
                        "Dispute a blocking finding handed to this turn, with a passing command or quoted evidence.\n"
                        "When findings share PATH:LINE, name PATH:LINE@N (counting handed findings there from 1).",
                        'ak hand-in dispute api.py:12 "The result is correct" --run "python3 check_result.py"'),
    "hand-in uphold": (f"usage: {HAND_IN_UPHOLD}",
                       "Uphold a disputed finding and have ak replay its proof. Use PATH:LINE@N for a shared line.",
                       'ak hand-in uphold api.py:12 "The task requires a different default"'),
    "hand-in concede": (f"usage: {HAND_IN_CONCEDE}",
                        "Accept a dispute and record why it is right. Use PATH:LINE@N for a shared line.",
                        'ak hand-in concede api.py:12 "The default is required"'),
    "hand-in done": ("usage: ak hand-in done", "Close this worker turn; a review derives its verdict.",
                     "ak hand-in done"),
    "hand-in blocked": ('usage: ak hand-in blocked "WHY"',
                        "End an executor or fixer run whose task is impossible or has a question only its author can answer.",
                        'ak hand-in blocked "The task requires an unavailable file"'),
    "hand-in not-needed": ('usage: ak hand-in not-needed "WHY"',
                           "End a fix run on its first turn if its defect is gone or already being fixed.",
                           'ak hand-in not-needed "The target already fixes empty input"'),
    "run": (f"""usage: ak run TASK [TASK ...] [--rounds N] [--exec MODEL] [--review MODEL]
              [--anyway] [--first] [--no-worktree] [--no-merge] [--bg] [--parallel N]
              [--in-order]
       ak run --review-pr URL [--review MODEL] [--first] [--no-merge] [--bg]
       ak run status [ID] [--history] [--why] [--plain] [--json] [--tests]
       ak run resume ID [--rounds N] [--bg]
       ak run stop ID [--keep]
       ak run merge ID | ak run clean ID | {RUN_GC}""",
            """Execute, verify, review, push, open a PR and merge.
$run_budget
--anyway starts even when a run in the same repository looks already under way;
$rounds_refusal
--no-worktree uses the repo's current branch; --no-merge keeps work local.
--bg detaches and prints a launch receipt, run ID and result path.
--first admits the run ahead of every queued run without it, skipping a pinned load gate; a heavy suite turn still goes by wait.
From a seat, --exec, --review, --anyway and --first are refused: ak picks the models,
decides what goes first and refuses a second run of a change under way.
Several task files run as one job of independent pieces; --parallel caps it.
--in-order starts each task once the one before it merged, and none after one that did not.
$pr_delivery
Task size: $executor_size.
Seat's work: $orchestrator_size.
Task fields: repo, base, target, from, merge (squash|merge|rebase), rounds.""",
            "ak run task.md --bg"),
    "run status": ("usage: ak run status [ID] [--history] [--why] [--plain] [--json] [--tests]",
                   "Show current work and result paths; --history includes older runs.\n"
                   "--tests alone audits this checkout's test times, flakes, catches and main reds\n"
                   "over its retained rows, suggesting splits and flake investigations.",
                   "ak run status --history --json"),
    "run resume": ("usage: ak run resume ID [--rounds N] [--bg]",
                   "Resume interrupted or exhausted work; $resume_budget",
                   "ak run resume RUN_ID$resume_example --bg"),
    "run merge": ("usage: ak run merge ID",
                  "Retry delivery of a finished PASS; reverify if integration changes its commit.",
                  "ak run merge RUN_ID"),
    "run stop": ("usage: ak run stop ID [--keep]",
                 "Stop a run or a whole job deliberately; --keep keeps its worktree and branch for a from: relaunch.",
                 "ak run stop RUN_ID"),
    "run clean": ("usage: ak run clean ID", "Remove a run's worktree.", "ak run clean RUN_ID"),
    "run gc": (f"usage: {RUN_GC}",
               "Collect inactive temporary state and merged checkouts.\n"
               "--dry-run previews the full sweep. Add --automatic to see only what the background\n"
               "collector would plan if due now, before final checks.",
               "ak run gc --dry-run --automatic"),
    "orch": ("""usage: ak orch [NAME] [--model MODEL] [--workers A,B] [--dry-run]
       ak orch list [--why] | ak orch why NAME | ak orch check SEAT | ak orch look FILE
       ak orch stop NAME | ak orch rename [--auto] [OLD] NEW
       ak orch project [SEAT] CHECKOUT | ak orch rules CODE | ak orch pair SEAT""",
             "Start or attach to a named orchestrator session; a new one opens only from a terminal.\n"
             "--dry-run prints the launch plan.",
             "ak orch parser-fix"),
    "orch rules": ("usage: ak orch rules CODE",
                   "Say this seat's conversation read the rulebook file its prompt named,\n"
                   "with the code on that file's last line: its prompts stop naming it until it changes.",
                   "ak orch rules 3f2a9c81d0e4"),
    "orch pair": ("usage: ak orch pair SEAT",
                  "Print a code that pairs the provider's app with a seat's remote connection; it pages nobody.\n"
                  "SEAT is the seat's name, a name it had, or the path of its home.",
                  "ak orch pair parser-fix"),
    "orch list": ("usage: ak orch list [--why]",
                  "List orchestrator sessions and their selections;\n"
                  "--why adds what decided each seat's state, on what evidence, and since when.",
                  "ak orch list --why"),
    "orch why": ("usage: ak orch why NAME",
                 "Explain one seat's state: the authority, the rule or hook event,\n"
                 "the evidence line and when that state began.",
                 "ak orch why parser-fix"),
    "orch check": ("usage: ak orch check SEAT",
                   "Ask a model of each of two labs whether a seat's work holds all its owner asked of it.\n"
                   "Exits 1 naming each gap in the owner's words, 0 with none, 2 if it could not check.\n"
                   "What it ran or saw for each stays in ~/.agentkit/state/answers-SEAT.json.",
                   "ak orch check parser-fix"),
    "orch look": ("usage: ak orch look FILE",
                  "Keep a picture, as it is now, of what this seat's done check cannot open itself,\n"
                  "such as the drawing its owner picked: an image or a text capture of a screen.",
                  "ak orch look chart.png"),
    "orch stop": ("usage: ak orch stop NAME",
                  "Stop a session and keep it; stop it again to remove it.",
                  "ak orch stop parser-fix"),
    "orch rename": ("usage: ak orch rename [--auto] [OLD] NEW",
                    "Rename a session; omit OLD to rename the session this runs in.\n"
                    "--auto names only an unnamed seat; an already named seat is left alone.",
                    "ak orch rename parser-fix parser-review"),
    "orch project": ("usage: ak orch project [SEAT] CHECKOUT",
                     "File a seat under a checkout by name or path; omit SEAT for this session.\n"
                     "Only known checkouts are accepted; it stays there until it is filed again.\n"
                     "Then lists what the project's other sessions have in flight: their open\n"
                     "plan lines and the files their going runs change.",
                     "ak orch project acme"),
    "notify": (NOTIFY_USAGE,
               "Record a needs-you question.\n"
               'ak notify settled ["QUESTION"] takes back every question this seat asks, or that one.\n'
               "--session and --dry-run apply to needs; --check checks without posting.",
               'ak notify needs "Which branch?" --session parser-fix --dry-run'),
    "notify needs": (f"usage: {NOTIFY_NEEDS}",
                     "Ask for a blocking decision: the question first, context after it.\n"
                     "--dry-run prints the payload without posting.",
                     'ak notify needs "Which branch?" --session parser-fix --dry-run'),
    "wait": ("usage: ak wait PR_URL|RUN_ID",
             "End this turn waiting on that pull request or run; ak wakes you with one line\n"
             "when it merges, closes or ends. One already over is refused. Never a session.\n"
             "Waiting on someone outside ak: ak wait until DATE \"WHAT\", DATE as YYYY-MM-DD\n"
             "or \"YYYY-MM-DD HH:MM\" in this host's time; ak wakes you when it comes.",
             "ak wait https://github.com/acme/api/pull/12"),
    "plan": ("usage: ak plan | ak plan add \"OUTCOME\" --check 'COMMAND' [--repo PATH] | "
             "ak plan check N 'COMMAND'",
             "This session's plan: each line an outcome with the check that proves it.\n"
             "Use --repo PATH to check this outcome in another git checkout.\n"
             "add runs the check on the project's default branch and refuses one that passes,\n"
             "does not finish or holds the project's checkout path (it runs in a clean one);\n"
             "check N puts your own test in place of line N's check, such as a review\n"
             "follow-up's probe; it must fail on the commit the line names, where its check failed.\n"
             "Listing ticks each check line that now passes on its project's default branch;\n"
             "with every line ticked, the work is checked against what the owner asked,\n"
             "and with nothing missing the session's work is done.\n"
             "This check takes minutes and goes on when the command ends.\n"
             "add also has a model list what the owner asked, in the background; both name that list.",
             "ak plan add \"export only active names in input order\" --check "
             "'set -o pipefail; bash export.sh Cy:active Bea:archived Ada:active | awk 1 | diff <(echo \"Cy Ada\") -'"),
    "update": ("usage: ak update [--dry-run]",
               "Upgrade harnesses and verify with acceptance gates; --dry-run prints the plan.",
               "ak update --dry-run"),
    "watch": ("usage: ak watch [--dry-run]",
              "Check PRs and stalled sessions; --dry-run lists what a tick would do.",
              "ak watch --dry-run"),
    "browser": ("usage: ak browser <status|login|mcp-register|install>",
                "Inspect the shared browser, sign in, register MCP tools, or install the stack.",
                "ak browser status"),
    "browser status": ("usage: ak browser status",
                       "Show units, CDP, open tabs, the desktop and the noVNC URL.",
                       "ak browser status"),
    "browser login": ("usage: ak browser login",
                      "Show the noVNC URL and password to sign a site in by hand.",
                      "ak browser login"),
    "browser mcp-register": ("usage: ak browser mcp-register",
                             "Register browser and desktop MCP servers with every harness that can take them.",
                             "ak browser mcp-register"),
    "browser install": ("usage: ak browser install",
                        "Install the stack if absent; verify an existing installation.",
                        "ak browser install"),
    "doctor": ("usage: ak doctor",
               "Show the agents' slice, the tick's state, each machine ak may use, and any\n"
               "model set to an effort it does not take, which it names and never changes.\n"
               "Says `no slice` where the machine has no user systemd manager.\n"
               "Exits 1 when no tick has ended for long enough to call the tick hung.",
               "ak doctor"),
    "attach": ("usage: ak attach [--client] [--dry-run]",
               "Open the session menu (also: ak). --client stays on this host;\n"
               "--dry-run prints planned actions.",
               "ak attach --client"),
    "fetch": ("usage: ak fetch PATH [PATH ...] | ak fetch --serve",
              "Copy requested Mac files to this host; --serve handles the Mac bridge connection.\n"
              "Use -- before paths to request a file named -h or --help.",
              "ak fetch /Users/me/Desktop/report.pdf"),
    "macbridge": ("usage: ak macbridge [--reader]", "macOS only: forward requested files to the server over SSH.\n"
                  "Without --reader it also moves ak here to the server's version about once a day.\n"
                  "--reader starts a detached reader under this terminal app for dropped files.",
                  "ak macbridge"),
    "standby": ("usage: ak standby [ALIAS]\n"
                "       ak standby --copied HOST WALL SINCE BOOT yes|no|back\n"
                "       ak standby --home",
                "On a client of ALIAS, keep this machine's crontab job that does this every three minutes,\n"
                "then copy from that home to the same paths here each harness's logins, every account's,\n"
                "and the folders its conversations are in, then ~/code file by file, its .git folders and\n"
                "links too, then ak's folder with every run, each folder in ak's runs on either machine,\n"
                "but its .git and .box-* folders and each run's tmp* folders; the rest of ak's runs is\n"
                "each machine's own.  It sends what changed, compressed, and what the home deleted in\n"
                "those folders goes here too; a login or folder the home lacks stays here.  Nor does it\n"
                "copy a folder in ~/code or ak's wt or work the home's account cannot list or enter, with\n"
                "all in it, or a regular file there it cannot read.  This machine keeps the rest of each\n"
                "harness's folders, its own record of its server, of an install.sh owed and of its pages,\n"
                "ak's tmp folder, repository and versions.  It saves ak's branches and checkout records\n"
                "for takeover.  ak standby says when branches did not cross.  Each pass retries a page of\n"
                "its own the webhook did not take.  Refused on any other machine, if ak here runs from\n"
                "under ~/code, or if a link here is at one of those kept or at ak's runs, at a folder\n"
                "between it and ak's folder, or at a folder between HOME and a harness's login or\n"
                "conversations; one while a pass is under way copies nothing.  A pass fails before it\n"
                "copies anything if ~/code or ak's runs is a link on that home.  After the copy, move ak\n"
                "here forward to the commit ak is at on that home, once its move there is final, and run\n"
                "its install.sh again while it is owed.  A move here is final once a pass of it ends well:\n"
                "the job puts back one that none has within an hour, and no pass goes to that commit\n"
                "again.  Without ALIAS, show the home this machine copies and the copy's age, from when\n"
                "the last pass that ended well began, and why ak here does not follow that home yet: exit\n"
                "1 if none from that home has.  On no home's client, show each machine that said it\n"
                "copied this one, how old its copy is and whether it takes over as home when this one\n"
                "stops.  --copied keeps HOST's record, the last one's replaced: its copy taken at WALL\n"
                "SINCE BOOT, the stamp of this machine's clocks HOST's pass was handed when it began, and\n"
                "yes if it takes over, back if it does and home goes back to it once it is steady.  HOST\n"
                "is 1 to 64 letters, digits, - and . beginning with a letter or digit.  --home prints\n"
                "nothing and exits 0 if this machine is no home's client and its proof that it holds\n"
                "ak's lease on ak's remote is under 10 minutes old, else 1.",
                "ak standby acme-mini"),
}


# `ak --help` is one screen: the menu, then the commands an orchestrator uses, one line
# each, and under one dim `internal:` line the ones the toolkit runs for itself.
ORCHESTRATOR = ("run", "plan", "notify", "wait", "usage", "models", "browser", "fetch")
INTERNAL = ("orch", "worker", "hand-in", "watch", "update", "macbridge", "attach", "doctor", "standby")

PURPOSES = {
    "run": "execute a task file to a merged PR",
    "plan": "show or write this session's checked plan",
    "orch": "open a seat",
    "worker": "run one headless model turn from a task or prompt file",
    "hand-in": "hand in review evidence or close a worker turn",
    "attach": "the menu",
    "usage": "show provider usage and worker pick order",
    "models": "show each role's models by the tasks they did with the team now",
    "browser": "inspect the shared browser, sign in, register MCP tools, or install the stack",
    "update": "upgrade harnesses and verify with acceptance gates",
    "watch": "check PRs and stalled sessions",
    "doctor": "show the slice, the tick, the machines, and any model set to an effort it does not take",
    "notify": "record a needs-you question",
    "wait": "end this turn waiting on a pull request or run",
    "fetch": "copy requested Mac files to this host",
    "macbridge": "macOS only: forward requested files to the server over SSH",
    "standby": "copy the server's logins, conversations and ak's folder to the same paths here",
}


def purpose(command, table=None):
    """The command's one-line purpose: the top table's for a top-level command,
    otherwise its description's first line."""
    if command in PURPOSES:
        return PURPOSES[command]
    return config.in_force(COMMANDS[command][1].splitlines()[0], table)


def _same_sentence(first, second):
    """Whether two purpose lines say the same sentence: case, a trailing full
    stop and surrounding space never distinguish them."""
    return first.strip().rstrip(".").lower() == second.strip().rstrip(".").lower()


def render(command):
    if not command:
        # terminal here and not at the top: help is printed before any operational module
        # is imported, and terminal.py is layout only
        from . import terminal
        width = max(len(name) for name in ORCHESTRATOR)
        lines = ["usage: ak [command]", "", f"  {'ak'.ljust(width)}  {PURPOSES['attach']}"]
        lines += [f"  {name.ljust(width)}  {PURPOSES[name]}" for name in ORCHESTRATOR]
        lines += ["", terminal.styled("internal:  " + "  ".join(INTERNAL), "dim"), ""]
        return "\n".join(lines) + "\nUse -h or --help after any command.\nExample: ak run task.md --bg\n"
    numbers = None
    if os.environ.get(config.SESSION_ENV):
        try:
            seat = config.session_record(config.current_session()) or {}
            numbers = config.seat_numbers(None, config.policy(seat.get("repo", seat.get("cwd"))), record=seat)
        except config.Error:
            pass        # help still prints when a seat or its settings cannot be read
    usage, description, example = (config.in_force(text, numbers) for text in COMMANDS[command])
    # the one-line purpose first, then the usage and the rest of the
    # description as today: a description that opens by repeating the purpose
    # keeps only the purpose line, never the same sentence twice
    lines = description.splitlines()
    said = purpose(command, numbers)
    if lines and _same_sentence(lines[0], said):
        description = "\n".join(lines[1:])
    body = f"{said}\n\n{usage}"
    if description:
        body += f"\n\n{description}"
    return body + f"\n\nExample: {example}\n"


def asked(argv, passage=None):
    """Whether `argv` asks for help: -h or --help anywhere before --, but as the text of a
    `passage` flag, (the index its verb's flag pairs begin at, the flags), in a flag's place."""
    args = argv[:argv.index("--")] if "--" in argv else argv
    start, flags = passage or (len(args), ())
    cited = {at + 1 for at in range(start, len(args) - 1, 2) if args[at] in flags}
    return any(arg in ("-h", "--help") and at not in cited for at, arg in enumerate(args))


# Each command's flags whose exit and lines are their whole answer: each takes no word, help
# included, as help's 0 and lines after one would read as that answer.
ANSWERS = {"standby": ("--home", "--takers", "--steady")}
# Each verb's flags whose text is words quoted from a file or the task, whatever they spell,
# with the index its flag pairs begin at (`hand_in.checked`'s grammar): an owner's answer
# `--help` cited with `--quote` is that answer, and help printed for it would drop its finding.
# Help asked anywhere else, `--run`'s command or a flag the verb refuses included, is help.
PASSAGES = {"hand-in finding": (4, ("--quote", "--requirement")),
            "hand-in follow-up": (4, ("--quote", "--before")),
            "hand-in dispute": (3, ("--quote",))}


def show(command, argv):
    """Handle help anywhere before --, choosing a recognized leading nested verb; none after a
    leading `ANSWERS` flag, which the command refuses as any word, nor as a `PASSAGES` text."""
    if not asked(argv, PASSAGES.get(f"{command} {argv[0]}" if argv else command)) or (
            argv[0] in ANSWERS.get(command, ())):
        return False
    args = argv[:argv.index("--")] if "--" in argv else argv
    nested = f"{command} {args[0]}" if args else command
    print(render(nested if nested in COMMANDS else command), end="")
    return True
