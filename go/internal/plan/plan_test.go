package plan

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestATickChangesOnlyTheBoxAndTheDone(t *testing.T) {
	where := "~/code/acme#0123456789ab · written 2026-10-20 09:00"
	for text, want := range map[string]string{
		// a check holding ` · done ` keeps it: only the done field the format parsed goes
		"- [x] x · check: `grep ' · done ' log` · " + where + " · done by hand": "x · check: `grep ' · done ' log` · " + where,
		"\x1f - [ ] y · check: `true` · " + where + " on 0123456789ab \x1f":     "y · check: `true` · " + where + " on 0123456789ab",
	} {
		line, ok := parse(text)
		if !ok || line.proven() || line.ticked("") != "- [ ] "+want || line.ticked("abc1234 fix") != "- [x] "+want+" · done abc1234 fix" {
			t.Fatalf("%q: %+v", text, line)
		}
	}
	if line, ok := parse("- [x] z · your eye · " + where); !ok || line.Check != "" {
		t.Fatalf("an eye line has no check: %+v", line)
	}
	if line, _ := parse("- [x] z · check: `true` · " + where + " · done 0123456789ab init"); !line.proven() {
		t.Fatal("a line done on a commit is proven")
	}
	if _, ok := parse("- [ ] shipped the parser"); ok {
		t.Fatal("a hand-kept line is no line ak wrote")
	}
}

func TestOnlyTheRunningLaunchsTurnCountsAReachOfTheLiveHost(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", os.Getenv("HOME"))
	state := filepath.Join(os.Getenv("HOME"), ".agentkit", "state")
	put := func(name, text string) {
		if err := os.MkdirAll(state, 0o700); err != nil || os.WriteFile(filepath.Join(state, name), []byte(text), 0o600) != nil {
			t.Fatal(name)
		}
	}
	put("session-acme.json", `{}`)
	put("stop-acme.json", `{"turn": 100}`)
	if ReachedLive("acme") {
		t.Fatal("no reach is no reach")
	}
	put("live-acme.txt", "101.5\n")
	if !ReachedLive("acme") {
		t.Fatal("a reach since the turn began counts")
	}
	// renamed into acme, its harness still writes under the old name, whose turn is the newer
	put("session-old.json", `{"renamed": "acme"}`)
	put("stop-old.json", `{"turn": 200}`)
	if ReachedLive("acme") {
		t.Fatal("a reach before the running launch's turn counts not")
	}
	put("live-old.txt", "200")
	if !ReachedLive("acme") {
		t.Fatal("the running launch's reach counts")
	}
}

func TestARenamedSeatReadsThePlanPythonPicks(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", os.Getenv("HOME"))
	state := filepath.Join(os.Getenv("HOME"), ".agentkit", "state")
	stamp := time.Unix(1700000000, 0)
	for name, record := range map[string]string{"ash": `{}`, "elm": `{"renamed": "ash"}`} {
		plan := filepath.Join(state, "plan-"+name+".md")
		if os.MkdirAll(state, 0o700) != nil || os.WriteFile(filepath.Join(state, "session-"+name+".json"), []byte(record), 0o600) != nil ||
			os.WriteFile(plan, nil, 0o600) != nil || os.Chtimes(plan, stamp, stamp) != nil {
			t.Fatal(name)
		}
	}
	// written at the same time, the later path, as Python's max of (mtime, path)
	if got, err := (Look{}).path("ash"); err != nil || got != filepath.Join(state, "plan-elm.md") {
		t.Fatalf("%q, %v", got, err)
	}
}

func TestCheckFindsItsLineAsPythonsIntReadsTheNumber(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", os.Getenv("HOME"))
	state := filepath.Join(os.Getenv("HOME"), ".agentkit", "state")
	line := "the parser works · check: `%s` · ~/code/gone#0123456789ab · written ٢٠٢٦-١٠-٠٢ 12:40"
	plan := "# acme\n\x1f - [x] " + fmt.Sprintf(line, "false") + " · done by hand\n"
	if os.MkdirAll(state, 0o700) != nil || os.WriteFile(filepath.Join(state, "session-acme.json"), []byte(`{}`), 0o600) != nil ||
		os.WriteFile(filepath.Join(state, "plan-acme.md"), []byte(plan), 0o600) != nil {
		t.Fatal("no plan")
	}
	for number, shown := range map[string]string{"00": "0", "2": "2", "0099999999999999999999": "99999999999999999999"} {
		if _, err := Check(context.Background(), "acme", number, "true"); err == nil || err.Error() != "no plan line "+shown+"; `ak plan` lists them" {
			t.Fatalf("%s: %v", number, err)
		}
	}
	// a line naming no commit takes its check unproven, open, its leading space kept
	want := "- [ ] " + fmt.Sprintf(line, "true")
	if got, err := Check(context.Background(), "acme", strings.Repeat("0", 700)+"1", " true "); err != nil || got != want {
		t.Fatalf("%q, %v", got, err)
	}
	if data, _ := os.ReadFile(filepath.Join(state, "plan-acme.md")); string(data) != "# acme\n\x1f "+want+"\n" {
		t.Fatalf("%q", data)
	}
	// a path Go cannot read as Python's Path does is Python's, the plan as it was
	for _, project := range []string{"~bob/code/acme", "/code/link/../acme"} {
		plan := "- [ ] " + strings.Replace(fmt.Sprintf(line, "false"), "~/code/gone", project, 1) + "\n"
		if os.WriteFile(filepath.Join(state, "plan-acme.md"), []byte(plan), 0o600) != nil {
			t.Fatal("no plan")
		}
		_, err := Check(context.Background(), "acme", "1", "true")
		if data, _ := os.ReadFile(filepath.Join(state, "plan-acme.md")); !errors.Is(err, ErrUnread) || string(data) != plan {
			t.Fatalf("%s: %v %q", project, err, data)
		}
	}
}

func TestServedLineMatchesExactCheckEdgeSpaceAside(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", os.Getenv("HOME"))
	state := filepath.Join(os.Getenv("HOME"), ".agentkit", "state")
	plan := "- [ ] api result · check: `test -e 'api result.txt'` · ~/code/acme#0123456789ab · written 2026-10-20 09:00\n"
	if os.MkdirAll(state, 0o700) != nil || os.WriteFile(filepath.Join(state, "session-acme.json"), []byte(`{}`), 0o600) != nil ||
		os.WriteFile(filepath.Join(state, "plan-acme.md"), []byte(plan), 0o600) != nil {
		t.Fatal("no plan")
	}
	want := "api result · written 2026-10-20 09:00"
	for _, check := range []string{"test -e 'api result.txt'", "  test -e 'api result.txt'  ", "test -e 'api result.txt'  # once"} {
		if got, err := ServedLine("acme", []string{check}, nil); err != nil || got != want {
			t.Fatalf("%q: got %q, %v; want %q", check, got, err, want)
		}
	}
	for _, check := range []string{"test -e 'api  result.txt'", "test    -e   'api result.txt'"} {
		if got, err := ServedLine("acme", []string{check}, nil); err != nil || got != "" {
			t.Fatalf("%q: got %q, %v; want empty", check, got, err)
		}
	}
}

func TestAddAndCheckRefuseTheDeclaredSuiteBeforeRunningIt(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	run := func(dir string, args ...string) {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-C", dir, "-c", "user.name=Test", "-c", "user.email=test@example.com"}, args...)...)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	origin := filepath.Join(home, "origin.git")
	repo := filepath.Join(home, "code", "acme")
	for _, dir := range []string{origin, filepath.Dir(repo), filepath.Join(home, ".agentkit", "state")} {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	run(origin, "init", "--bare", "-q", "-b", "main")
	run(filepath.Dir(repo), "clone", "-q", origin, repo)
	const suite = "sh checks.sh 2>&1"
	if err := os.WriteFile(filepath.Join(repo, "AGENTS.md"), []byte("---\ntests: "+suite+"\n---\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repo, "checks.sh"), []byte("if [ \"$#\" -eq 0 ]; then touch \"$HOME/suite-ran\"; fi\nexit 1\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	run(repo, "add", "AGENTS.md", "checks.sh")
	run(repo, "commit", "-qm", "init")
	run(repo, "push", "-q", "-u", "origin", "main")
	if err := os.WriteFile(filepath.Join(home, ".agentkit", "state", "session-acme.json"), []byte(fmt.Sprintf(`{"repo": %q}`, repo)), 0o600); err != nil {
		t.Fatal(err)
	}
	// A local branch dropping AGENTS.md does not bypass the suite declared on origin.
	run(repo, "checkout", "-qb", "local")
	run(repo, "rm", "-q", "AGENTS.md")
	run(repo, "commit", "-qm", "drop local agents")
	for _, check := range []string{suite, "  " + suite + "  "} {
		if _, err := Add(context.Background(), "acme", repo, "the api works", check); err == nil || !strings.Contains(err.Error(), "whole-suite") {
			t.Fatalf("Add(%q): %v, want whole-suite refusal", check, err)
		}
		if _, err := os.Stat(filepath.Join(home, "suite-ran")); !os.IsNotExist(err) {
			t.Fatalf("Add(%q) ran the suite", check)
		}
	}
	// A check on a base without AGENTS.md is still judged against origin's current default branch.
	run(repo, "checkout", "-q", "main")
	run(repo, "rm", "-q", "AGENTS.md")
	run(repo, "commit", "-qm", "no agents")
	run(repo, "push", "-q", "origin", "main")
	line, err := Add(context.Background(), "acme", repo, "the api works", "sh checks.sh api")
	if err != nil {
		t.Fatalf("Add focused: %v", err)
	}
	run(repo, "checkout", "-qb", "trunk")
	if err := os.WriteFile(filepath.Join(repo, "AGENTS.md"), []byte("---\ntests: "+suite+"\n---\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	run(repo, "add", "AGENTS.md")
	run(repo, "commit", "-qm", "declare suite on trunk")
	run(repo, "push", "-q", "origin", "trunk")
	run(origin, "symbolic-ref", "HEAD", "refs/heads/trunk")
	planPath := filepath.Join(home, ".agentkit", "state", "plan-acme.md")
	withoutBase, _, _ := strings.Cut(line, " on ")
	for _, stored := range []string{line, withoutBase} {
		if err := os.WriteFile(planPath, []byte(stored+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := Check(context.Background(), "acme", "1", suite); err == nil || !strings.Contains(err.Error(), "whole-suite") {
			t.Fatalf("Check(%q): %v, want whole-suite refusal", stored, err)
		}
		if _, err := os.Stat(filepath.Join(home, "suite-ran")); !os.IsNotExist(err) {
			t.Fatalf("Check(%q) ran the suite", stored)
		}
	}
	// Non-UTF-8 bytes in AGENTS.md decode with UTF-8 replacement, matching gitcall.Suite.
	if err := os.WriteFile(filepath.Join(repo, "AGENTS.md"), []byte("---\ntests: sh checks.sh # caf\xe9\n---\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	run(repo, "add", "AGENTS.md")
	run(repo, "commit", "-qm", "latin-1 suite")
	run(repo, "push", "-q", "origin", "trunk")
	decoded := "sh checks.sh # caf\ufffd"
	if _, err := Add(context.Background(), "acme", repo, "the api works", decoded); err == nil || !strings.Contains(err.Error(), "whole-suite") {
		t.Fatalf("Add decoded latin-1 suite: %v, want whole-suite refusal", err)
	}
	if _, err := Check(context.Background(), "acme", "1", decoded); err == nil || !strings.Contains(err.Error(), "whole-suite") {
		t.Fatalf("Check decoded latin-1 suite: %v, want whole-suite refusal", err)
	}
	if _, err := os.Stat(filepath.Join(home, "suite-ran")); !os.IsNotExist(err) {
		t.Fatal("latin-1 suite ran")
	}
}
