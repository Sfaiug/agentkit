// Package loop drives one run of a task from its slot to its result, as Python's drive, loop,
// rounds, execute, verify_work, review, write_result and finish do: a PASS, a round budget spent, the
// same failure twice, and a worker that goes silent, fails on its provider or is blocked.
// Its interface is small: Start gives a launched run a driver process of its own, Follow shows a
// terminal what that driver does until it is gone, Await waits that out as a job does, Drive is
// that driver, End is its ending in
// error, Clean takes a run's checkout, StopRun ends a run, Pickup and Woken say which dead or
// woken one Reopen hands to a new driver, CheckLine is a landing line's lander, and Logging says a
// process writes into a run's log.  A review of somebody else's pull request takes the same
// driver, with no executor, as does a seat's own, whose fixer is the seat's orchestrator.
//
// It hides the stages (the workplace, the models, the executor's turn, the checks, the reviewer's
// verdict, the delivery), the round files under <run>/round-N, and the locks: every record is
// written through run.Change, under the run's own locks, by rename.
//
// The driver is a process of each run's own, which a foreground `ak run` follows, rather than one
// process from launch to result: Go cannot fork, so `--bg` needs a process started anew anyway, and
// with one the two launches are the same road.  A foreground driver shares its terminal's process
// group and dies with it, as Python's foreground run does; a `--bg` one has a session of its own.
//
// A run's record is Python's, so what Go does not carry out of it is Python's too: a run Go cannot
// stop or pick up is a run like its own to Python.  Any other road Go does not carry out ends the
// run in error, with a reason naming that road (notYet).
package loop

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"agentkit/internal/config"
	"agentkit/internal/gh"
	"agentkit/internal/handback"
	"agentkit/internal/history"
	"agentkit/internal/host"
	"agentkit/internal/pick"
	"agentkit/internal/run"
	"agentkit/internal/seat"
	"agentkit/internal/task"
	"agentkit/internal/usage"
	"agentkit/internal/worker"
)

// DriveFlag is the `ak run` word a driver process is started with: its cmdline still names
// `ak run`, which is how Python's process_active knows one with no identity on the record.
const DriveFlag = "--drive"

// ErrStopped is a run a stop ended before its driver started.
var ErrStopped = errors.New("a run a stop ended")

// followEvery is how often a terminal following a run looks for more: reading a file is cheap,
// and a run that just ended should not hold the terminal.
const followEvery = 200 * time.Millisecond

// landerAgain is how often a terminal following a run parked in its line starts its lander again.
const landerAgain = time.Minute

// followClock and followSleep are the time a terminal following a run keeps, a test's own in a test.
var followClock, followSleep = time.Now, time.Sleep

// errStop is a run a stop landed on: the record says so, and nothing is written over it.
var errStop = errors.New("the run was stopped")

// A blocked is a task that cannot be done as written, as an executor handed it in.
type blocked struct{ why, section string }

func (b *blocked) Error() string { return b.why }

// notYet is the reason a run ends in error on a road Go does not carry out.
func notYet(what, road string) error {
	return fmt.Errorf("%s: %s is not Go's yet", what, road)
}

// Start gives the launched run at dir a driver process of its own, under the locks the driver
// waits on, so a record that names it is written before it reads one, as Python's spawn_bg, and
// says on out where to look.  That transfers the slot the launch's receipt claimed, so the launch
// calls it under the slots lock.  A detached driver outlives its terminal.
func Start(dir string, out io.Writer, detached bool) error {
	started := run.Change(dir, func(record *run.Object) error {
		if record.Str("state") == "stopped" {
			return ErrStopped
		}
		waiting := record.Str("state") == "queued" && record.Truthy("slot_waiting")
		pid, err := spawn(dir, detached, record)
		if err != nil {
			return err
		}
		run.SetAll(record, "state", "running", "slot_waiting", false, "launch_pending", false, "pid", pid,
			"process_identity", Identity(pid))
		if waiting {
			run.SetAll(record, "state", "queued", "slot_waiting", true)
		}
		record.Delete("reservation_pending")
		return nil
	})
	if errors.Is(started, ErrStopped) {
		return started
	}
	if started != nil {
		reason := "Could not launch the run: " + started.Error()
		failedStart(dir, reason)
		return errors.New(reason)
	}
	fmt.Fprintf(out, "%s\n%s\n", filepath.Base(dir), filepath.Join(dir, "result.md"))
	return nil
}

// Identity is a process's birth as a record holds it, nil where it cannot be read.
func Identity(pid int) any {
	if born, ok := host.ReadIdentity(pid); ok {
		return run.Fields("boot", born.Boot, "ticks", int(born.Ticks), "started_at", born.StartedAt)
	}
	return nil
}

// spawn starts the run's driver, writing to the run's log, in the run's own unit.
func spawn(dir string, detached bool, record *run.Object) (int, error) {
	self, err := os.Executable()
	if err != nil {
		return 0, err
	}
	cmd := exec.Command(self, "run", DriveFlag, dir)
	if record.Truthy("followup") || record.Truthy("night") {
		cmd.Env, err = siblingEnv(record)
		if err != nil {
			return 0, err
		}
	}
	cmd.Env = slices.DeleteFunc(cmd.Environ(), func(pair string) bool {
		return strings.HasPrefix(pair, "AGENTKIT_RUN_DIR=")
	})
	if detached {
		// the detached launch's own process, as Python's spawn_bg names it: it alone moves to an
		// install landing while it waits for its slot (launch's pickUp)
		cmd.Env = append(cmd.Env, "AGENTKIT_RUN_DIR="+dir)
	}
	return place(dir, cmd, detached, record)
}

// Follow shows out what the run's log holds past offset until its driver is gone, then answers
// from the record, `ak run`'s exit status as Python's follow_run says it.  A run parked in its
// landing line is followed through its lander's wake; any other still going with its driver gone
// is left as it is for Python's tick, which Python's follow waits on.
func Follow(dir string, offset int64, out, errOut io.Writer) int {
	log, err := os.Open(filepath.Join(dir, "log.txt"))
	if err != nil {
		return 2
	}
	defer log.Close()
	log.Seek(offset, io.SeekStart)
	Await(dir, func() { io.Copy(out, log) })
	io.Copy(out, log)
	record, _ := run.Read(dir)
	if record != nil && run.Active(record) {
		fmt.Fprintln(errOut, "the run's driver died; ak's tick carries it on")
		return 1
	}
	// a --no-merge launch runs in Python's own foreground, where bin/ak says why it ended in error
	if opts := launchOpts(record); record != nil && record.Str("state") == "error" && record.Truthy("error") && opts != nil && opts.Truthy("--no-merge") {
		fmt.Fprintln(errOut, "ak run: "+record.Str("error"))
	}
	return exitStatus(record)
}

// Await follows the run at dir until its driver is gone and it waits in no landing line, calling
// look before each look at it, and answers its record then, nil for none.  Its lander is started
// again now and then, counted from the driver's leaving, as Python's job_await does.
func Await(dir string, look func()) *run.Object {
	// the first look that found the driver gone, zero while it lives: the driver started a lander
	// as it left, and one started before that holds the line's lock checks the same pass beside it
	var asked time.Time
	for {
		look()
		record, _ := run.Read(dir)
		active := record != nil && run.ProcessActive(record)
		if record == nil || !active && !parkedInLine(record) {
			// the process a record names writes it before it ends, as a driver parking in its line
			// and a resume starting the next driver do, so it can end between that read and this
			// check: only a record unchanged since says its process is gone
			if again, _ := run.Read(dir); again == nil || record != nil && run.Equal(again, record) {
				return record
			}
			continue
		}
		switch {
		case active:
			asked = time.Time{}
		case asked.IsZero():
			asked = followClock()
		case followClock().Sub(asked) >= landerAgain:
			asked = followClock()
			startLine(filepath.Join(run.Runs(), landingLine(record)), io.Discard)
		}
		followSleep(followEvery)
	}
}

func launchOpts(record *run.Object) *run.Object {
	if record == nil {
		return nil
	}
	return record.Dict("launch_opts")
}

// exitStatus is `ak run`'s exit status for a run's ending, as Python's follow_run says it.
func exitStatus(record *run.Object) int {
	switch {
	case record == nil:
		return 1
	case record.Str("state") == "error":
		return 2
	case record.Str("state") == "not_needed":
		return 0
	case record.Str("state") == "pass" && run.ReviewPass(record, run.Models()) && !record.Truthy("merge_failed"):
		return 0
	}
	return 1
}

// A loop is one driver's run.
type loop struct {
	ctx           context.Context
	dir           string
	id            string
	body          string
	every         []string // the done-when lines as a round runs them
	prompt        string
	workspace     string
	place         workplace
	title         string
	cmds          []string     // the done-when lines a round reads
	usersAt       string       // the ref a review's `users:` is read at
	reviewLines   config.Lines // the first review's ceiling
	once          []string     // those deferred to landing
	executor      string
	reviewer      string
	workers       []string // the lists the run was launched with, nil where none was bound
	reviewers     []string
	alone         bool // review off (run.ReviewOff): no reviewer, its checks judge the work (judgeOnChecks)
	efforts       *run.Object
	silence       time.Duration
	ceiling       time.Duration
	budget        int       // the rounds this run may spend
	rnd           int       // the round under way, the rounds spent before it
	execSession   string    // the conversation a fixer resumes, "" before any
	reviewSession string    // and a later review
	findings      string    // the last review's whole text, for its fixer
	findingsFile  string    // and where it is
	prior         bool      // the record already names its workplace: this driver carries the run on
	resumed       bool      // its receipt is a resume's (takeResume)
	pull          string    // the pull request this run reviews alone, "" for a run of a task
	voice         io.Writer // where the loop speaks, the run's log where none: a lander checks a run in its line's
	marker        string    // what marks the processes it starts, the process's own where none: a check beside the review has its own
	line          string    // the landing line whose checker this is: its checks wait for a turn as the line's own
}

// Drive is the driver process of the run at dir, its exit status the ending's.  It is no turn, so
// nothing it runs hands in to one above it.
func Drive(dir string) int {
	return drive(dir, func(l *loop) error {
		switch {
		case l.resumed: // said as it took its receipt up (takeResume)
		case l.pull != "":
			l.say(fmt.Sprintf("run %s: review of %s", l.id, l.pull))
		default:
			l.say(fmt.Sprintf("run %s: %s", l.id, filepath.Join(dir, "task.md")))
		}
		if l.pull != "" {
			// one woken in its landing line, as somebody else's with review off is too, lands as a seat's own
			if record, _ := run.Read(dir); record != nil && (record.Truthy("own_pr") || landingLine(record) != "") {
				return l.reviewOwn()
			}
			return l.reviewPull()
		}
		return l.work()
	})
}

// drive is the run at dir driven by this process, job its work once the run is adopted.
func drive(dir string, job func(*loop) error) (code int) {
	defer wakesUnderWay.Wait() // last: the next delivery's wake hands its run on (landFromLine)
	defer func() {
		if failure := recover(); failure != nil {
			code = End(dir, fmt.Sprintf("the driver failed: %v", failure))
		}
	}()
	host.Lower()
	if err := holdThreads(); err != nil {
		endNoRoom(dir, err)
		return End(dir, err.Error())
	}
	for _, name := range []string{"AK_HAND_IN", "AK_HAND_IN_CONTINUE", "AK_HAND_IN_FINDINGS"} {
		os.Unsetenv(name)
	}
	// a signal ends the turn under way before the driver goes
	ctx, release := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT, syscall.SIGHUP)
	defer release()
	l := &loop{ctx: ctx, dir: dir, id: filepath.Base(dir)}
	defer gh.Serve(l.say, l.wait)()
	l.takeResume()
	// a delivery from its first step: idle, one took 128 s from its wake to its merge beside a
	// line's check, 38 s beside none (14 Nov 2026)
	if record, _ := run.Read(dir); record != nil {
		host.Weigh(record.Str("scope"), green(record.Dict("waiting_on")), l.say)
	}
	err := WaitSlot(ctx, dir)
	if err == nil {
		err = l.adopt()
	}
	if err == nil {
		err = job(l)
	}
	code = l.finish(err)
	endWord(dir)
	return code
}

// adopt takes the run over from its launch, as Python's wait_for_slot finds a slot already
// claimed: Start spawned this process inside its own change, so this one reads the record naming it.
func (l *loop) adopt() error {
	return run.Change(l.dir, func(record *run.Object) error {
		pid, _ := record.Int("pid")
		switch {
		case record.Str("state") == "stopped":
			return errStop
		case pid != os.Getpid() && run.ProcessActive(record):
			return errStop // it is that process's to end
		case record.Str("state") != "running" || pid != os.Getpid():
			return errors.New(l.id + ": another process owns this launch")
		}
		depth, _ := record.Int("run_depth")
		parent := record.Str("parent_run")
		if parent == "" {
			parent = l.id
		}
		os.Setenv("AK_RUN_DEPTH", strconv.Itoa(depth+1))
		os.Setenv("AK_PARENT_RUN", parent)
		os.Setenv(host.Marker, l.dir)
		l.prior = record.Truthy("worktree")
		l.pull = record.Str("review_pr")
		l.workers, l.reviewers = names(record.List("workers")), names(record.List("reviewers"))
		l.alone = run.ReviewOff(record)
		l.efforts = record.Dict("efforts")
		minutes, _ := record.Num("silence_minutes")
		hours, _ := record.Num("ceiling_hours")
		l.silence = time.Duration(minutes * float64(time.Minute))
		l.ceiling = time.Duration(hours * float64(time.Hour))
		return nil
	})
}

// save changes the record as it stands, unless a stop landed or a signal came, and the history row
// keeps what it keeps of it, as Python's LoopState.save.
func (l *loop) save(change func(*run.Object)) error {
	if l.ctx.Err() != nil {
		return context.Cause(l.ctx)
	}
	var before, after *run.Object
	err := write(l.dir, func(record *run.Object) {
		before = record.Copy()
		change(record)
		after = record
	})
	if err == nil {
		history.Keep(before, after, l.say)
	}
	return err
}

// write is save for an ending, which no signal holds back: a stop that landed stands.
func write(dir string, change func(*run.Object)) error {
	return run.Change(dir, func(record *run.Object) error {
		if record.Str("state") == "stopped" {
			return errStop
		}
		change(record)
		return nil
	})
}

// stopCheck is nil where work may go on, as Python's stop_check, read under the lock a stop marks
// under, so a checker queued behind the stop never starts what the sweep already passed.
func (l *loop) stopCheck() error {
	return l.save(func(*run.Object) {})
}

// say is one line of the run's log, with its time.
func (l *loop) say(message string) {
	if l.voice != nil {
		io.WriteString(l.voice, message+"\n")
		return
	}
	appendLog(l.dir, stamped(message))
}

func stamped(message string) string {
	return time.Now().Format("[15:04:05] ") + message + "\n"
}

func appendLog(dir, text string) {
	log, err := os.OpenFile(filepath.Join(dir, "log.txt"), os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o666)
	if err != nil {
		return
	}
	defer log.Close()
	log.WriteString(text)
}

// A stampedLog writes each line given it as a line of the run's log with its time.
type stampedLog struct{ dir string }

func (w stampedLog) Write(data []byte) (int, error) {
	for _, line := range config.SplitLines(string(data)) {
		appendLog(w.dir, stamped(line))
	}
	return len(data), nil
}

// A rawLog writes what it is given into the run's log as it is.
type rawLog struct{ dir string }

func (w rawLog) Write(data []byte) (int, error) {
	appendLog(w.dir, string(data))
	return len(data), nil
}

// work is the run's stages, and whatever ends them early.
func (l *loop) work() error {
	if err := l.open(); err != nil {
		return err
	}
	// Python's history_start once more, once its loop has its workplace
	if record, _ := run.Read(l.dir); record != nil {
		history.Start(record, l.say)
	}
	if err := l.pick(); err != nil {
		return err
	}
	if err := l.fixOnTip(); err != nil {
		return err
	}
	passed, err := l.rounds()
	if err != nil || !passed {
		return err
	}
	return l.place.finished(l)
}

// open writes down what the run is and makes its workplace, Python's loop up to its first pick.
func (l *loop) open() error {
	path := filepath.Join(l.dir, "task.md")
	meta, cmds, err := task.Read(path)
	if err != nil {
		return err
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	text := task.Text(data)
	l.body = task.Body(text)
	l.title = task.Title(text, "task")
	words, points := task.Size(l.body)
	if err := l.save(func(record *run.Object) {
		if !l.prior {
			run.SetAll(record, "verdict", nil, "started_at", clock())
		}
		run.SetAll(record, "run_id", l.id, "title", l.title, "task", path, "state", "running", "reported", false,
			"task_words", words, "task_points", points, "task_checks", len(cmds))
	}); err != nil {
		return err
	}
	record, err := run.Read(l.dir)
	if record == nil {
		return cmp.Or(err, errors.New("run.json cannot be read"))
	}
	// Python's history_start, once the record says what the run is: before anything its workplace
	// cuts can fail
	history.Start(record, l.say)
	files := task.Files(text)
	l.place = placeOf(record)
	l.reviewLines = numbersOf(record)
	switch place := l.place.(type) {
	case *repoPlace:
		place.title, place.files = l.title, files
	case scratch:
		l.place = scratch{files}
	}
	if l.prior {
		l.takeUp(record)
		err = l.place.reopen(l, record)
	} else {
		var rounds int
		var method string
		if rounds, method, err = budget(meta, path, l.dir); err == nil {
			l.budget = rounds
			err = l.place.open(l, meta, path, []any{"stalls", []any{}, "executor", nil, "reviewer", nil, "rounds", rounds,
				"finished_at", nil, "round_summaries", []any{}, "findings", "", "merge_method", method,
				"pr", nil, "merged", false, "merge_note", nil})
		}
	}
	if err != nil {
		return err
	}
	landing, suite := l.place.landing()
	l.cmds = task.RoundCommands(cmds, suite, landing)
	l.every, l.once = task.Group(l.cmds)
	l.body += l.place.rules()
	scope := ""
	if len(files) > 0 {
		scope = "\n\nfiles: " + strings.Join(files, ", ")
	}
	checks := make([]string, len(l.every))
	for i, cmd := range l.every {
		checks[i] = "  $ " + cmd
	}
	l.prompt = fmt.Sprintf("%s\n\n%s\n\n%s\n\nDone-when commands, all must exit 0 (run them in %s):\n%s",
		l.place.where(l), l.body, foreground, l.workspace, strings.Join(checks, "\n"))
	if len(l.once) > 0 {
		l.prompt += "\nThe loop runs these once at landing on the commit to be merged; do not run them yourself:"
		for _, cmd := range l.once {
			l.prompt += "\n  $ " + cmd
		}
	}
	l.prompt += scope
	l.body += scope
	return nil
}

// budget is the task's round budget and merge method, as Python's loop refuses them: the launch's
// `--rounds`, else the task's own line, else the host's policy.
func budget(meta map[string]string, path, dir string) (rounds int, method string, err error) {
	record, err := run.Read(dir)
	if record == nil {
		return 0, "", cmp.Or(err, errors.New("run.json cannot be read"))
	}
	raw := ""
	if opts := record.Dict("launch_opts"); opts != nil {
		raw = opts.Str("--rounds")
	}
	if raw == "" {
		raw = meta["rounds"]
	}
	number, err := run.PolicyRounds(record)
	if err != nil {
		return 0, "", err
	}
	if raw != "" {
		parsed := config.Int(raw)
		if parsed == nil || parsed.Sign() < 1 || !parsed.IsInt64() {
			return 0, "", fmt.Errorf("%s: rounds must be a positive integer (got %s)", path, quoted(raw))
		}
		number = int(parsed.Int64())
	}
	method = strings.ToLower(meta["merge"])
	if method == "" {
		method = "squash"
	}
	if method != "squash" && method != "merge" && method != "rebase" {
		return 0, "", fmt.Errorf("%s: merge must be one of squash, merge, rebase (got %s)", path, quoted(meta["merge"]))
	}
	return number, method, nil
}

// names is the record's list as names.
func names(list []any) (found []string) {
	for _, name := range list {
		found = append(found, run.Text(name))
	}
	return found
}

// rules is what every pick of this run reads: the lists it was launched with, Python's run_workers
// and run_reviewers, as the config can change while it lives; the home's where none was bound
// (pick.Load), a seat's own inside one.  With review off its executor is picked alone.
func (l *loop) rules() (rules *pick.Rules, ok bool) {
	if l.workers == nil {
		rules, ok = pick.Load()
	} else {
		rules, ok = pick.Within(l.workers, l.reviewers)
	}
	if ok && l.alone {
		rules = rules.Alone()
	}
	return rules, ok
}

// pick chooses who executes and who reviews, as Python's pick_models and best_pair: a harness that
// cannot run a turn here is left out before any budget rule reads the list.
func (l *loop) pick() error {
	record, err := run.Read(l.dir)
	if record == nil {
		return cmp.Or(err, errors.New("run.json cannot be read"))
	}
	if l.prior {
		l.executor, l.reviewer = record.Str("executor"), record.Str("reviewer")
		l.say(l.staffed(l.budget))
		return nil
	}
	rules, ok := l.rules()
	if !ok {
		return notYet("the models cannot be picked here", "a pick Python makes")
	}
	// the launch's --exec, a worker of the run (launch.drivable): whether it can run is asked of it alone
	named := ""
	if opts := launchOpts(record); opts != nil {
		named = opts.Str("--exec")
	}
	// refused before the meters are read: nothing a meter says lets a harness that cannot run here run
	cannot := unable()
	if why := cannot[named]; why != "" {
		return fmt.Errorf("%s cannot run here: %s", named, why)
	}
	if why := rules.Unstaffed(cannot); why != "" {
		return errors.New(why)
	}
	readings, err := usage.Read()
	if err != nil {
		return notYet("the meters cannot be read: "+err.Error(), "a pick without them")
	}
	room := ready{readings, cannot}
	logged := rawLog{l.dir}
	rules.Order(room, false, logged)
	rules.Order(room, true, logged)
	executor, reviewer, found := rules.Pair(room)
	switch {
	case named != "":
		executor = named
		if reviewer, found = rules.PairFor(room, named); !found {
			return &exhausted{"no eligible reviewer: no worker with budget is left to review for executor " + named + "; waiting for review", true}
		}
	case len(rules.Order(room, false, nil)) == 0:
		return &exhausted{"every worker has a gate meter at 100% used", true}
	case !found:
		return &exhausted{"no eligible reviewer: no worker with budget is left to review; waiting for review", true}
	}
	l.executor, l.reviewer = executor, reviewer
	var rounds int
	if err := l.save(func(record *run.Object) {
		run.SetAll(record, "executor", executor, "reviewer", none(reviewer))
		rounds, _ = record.Int("rounds")
	}); err != nil {
		return err
	}
	l.say(l.staffed(rounds))
	l.sayLaunched()
	return nil
}

// finish is how a run ends once its work stopped, as Python's loop and finish say it.
func (l *loop) finish(err error) int {
	var cannot *blocked
	var unnecessary *notNeeded
	var gone *overtaken
	switch {
	case errors.Is(err, errStop):
		return 1
	case errors.Is(err, ErrLeft):
		return 3
	case err != nil && (l.ctx.Err() != nil || errors.Is(err, worker.ErrInterrupted)):
		// killed, it is an ordinary dead loop, as Python's is, for `ak run resume` to carry on
		return 1
	case errors.As(err, &cannot):
		l.say("BLOCKED " + cannot.why)
		err = write(l.dir, func(record *run.Object) {
			run.SetAll(record, "state", "blocked", "verdict", "BLOCKED", "error", cannot.why,
				"blocked", cannot.section, "finished_at", clock())
			record.Delete("quota_dry")
			record.Delete("transient_wait")
			EndErrorRetry(record)
		})
	case errors.As(err, &unnecessary):
		err = l.finishNotNeeded(unnecessary)
	case errors.As(err, &gone):
		err = write(l.dir, func(record *run.Object) {
			run.SetAll(record, "state", "fail", "error", gone.why, "finished_at", clock())
			EndErrorRetry(record)
		})
		l.say("FAIL " + gone.why)
	case err != nil:
		said, park, stands := parked(err)
		if !stands {
			endNoRoom(l.dir, err)
			return End(l.dir, err.Error())
		}
		l.say(said)
		if write(l.dir, park) == nil {
			settle(l.dir)
		}
		record, _ := run.Read(l.dir)
		return exitStatus(record)
	default:
		err = write(l.dir, func(record *run.Object) {
			state := "fail"
			switch {
			case record.Str("state") == "waiting":
				state = "waiting" // a parked run is no ending: its wait is the tick's
			case run.ReviewPass(record, run.Models()):
				state = "pass"
			}
			// one in its landing line has not ended: it is the lander's until it does
			var finished any = clock()
			if parkedInLine(record) {
				finished = nil
			}
			run.SetAll(record, "state", state, "finished_at", finished)
			// a finished run waits on nothing: a wait that ended, a window it ran dry on, a refusal's
			// or an error's retry
			for _, key := range []string{"transient_wait", "quota_dry", "refusal_retry"} {
				record.Delete(key)
			}
			EndErrorRetry(record)
		})
	}
	if errors.Is(err, errStop) {
		return 1
	}
	if record, _ := run.Read(l.dir); parkedInLine(record) {
		WriteResult(l.dir, record)
		releaseLine(l.dir, stampedLog{l.dir})
		return 0
	}
	return conclude(l.dir)
}

// End is the driver's own ending in error, why its reason, as Python's mark_state: the verdict it
// reached stands, as does a stop that landed or an ending already written, and the tick's retry is
// stamped on it or the error parked.  A driver that could not start ends its run here too.  It is
// the exit status of the ending.
func End(dir, why string) int {
	err := run.Change(dir, func(record *run.Object) error {
		if !run.Active(record) {
			return errStop
		}
		now := time.Now()
		run.SetAll(record, "state", "error", "error", why, "finished_at", float64(now.UnixNano())/1e9)
		ParkError(dir, record, now)
		return nil
	})
	if err != nil {
		record, _ := run.Read(dir)
		return exitStatus(record)
	}
	return conclude(dir)
}

// conclude is what follows an ending on the record: its result, what it left running, ended once,
// and the log's last word.
func conclude(dir string) int {
	record := settle(dir)
	if record == nil {
		return 2
	}
	said := stampedLog{dir}
	if handback.Give(dir, nil, func(line string) { fmt.Fprintln(said, line) }) {
		dropTold(dir, said)
	}
	if record.Str("state") == "error" {
		fmt.Fprintln(said, "FAIL -> "+filepath.Join(dir, "result.md")+" (error)")
		return 2
	}
	fmt.Fprintln(said, run.Delivery(record, run.Models())+" -> "+filepath.Join(dir, "result.md"))
	return exitStatus(record)
}

// settle is what every ending leaves on the record: its result, and what it left running, ended
// once.  It is the record as it was read.
func settle(dir string) *run.Object {
	record, _ := run.Read(dir)
	if record == nil {
		return nil
	}
	said := stampedLog{dir}
	record = FinishSeat(dir, record)
	if record == nil {
		return nil
	}
	history.Finish(record, func(line string) { fmt.Fprintln(said, line) })
	recordResult(dir, record)
	host.EndMarked(dir, said)
	if record.Truthy("merged") || record.Str("state") == "not_needed" {
		// a merged run's work is on its remote, and a run not needed has none: its checkout and
		// its branch go
		stopCheckout(dir, record, func(line string) { fmt.Fprintln(said, line) }, false)
	}
	// said on the record, so nothing reaps it again
	write(dir, func(record *run.Object) {
		record.Set("tree_stopped", []any{record.Get("pid"), record.Get("process_identity")})
	})
	seat.Redress(run.Seat(record)) // the ending lands on the bar too
	return record
}

// recordResult is result.md for an ending, Python's record_result: with nothing to report on but
// why, its reason is said in the log too.
func recordResult(dir string, record *run.Object) {
	if record.Truthy("error") && !fullResult(record) {
		fmt.Fprintln(stampedLog{dir}, "ERROR "+record.Str("error"))
	}
	WriteResult(dir, record)
}

func clock() float64 { return float64(time.Now().UnixNano()) / 1e9 }

// quoted is text as Python's repr shows it.
func quoted(text string) string {
	return "'" + strings.ReplaceAll(text, "'", `\'`) + "'"
}
