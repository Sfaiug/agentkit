package screen

import (
	"strings"
	"testing"

	"agentkit/internal/config"
)

func rulesOf(t *testing.T, harness string) *Rules {
	t.Helper()
	chrome, err := config.Section(harness, "screen")
	if err != nil {
		t.Fatal(err)
	}
	rules, err := config.ScreenRules(harness)
	if err != nil {
		t.Fatal(err)
	}
	read, err := Compile(chrome, rules)
	if err != nil {
		t.Fatal(err)
	}
	return read
}

func TestEveryManifestCompiles(t *testing.T) {
	names, err := config.ManifestNames()
	if err != nil || len(names) < 6 {
		t.Fatal(names, err)
	}
	for _, name := range names {
		chrome, err := config.Section(name, "screen")
		if err != nil {
			t.Fatal(err)
		}
		rules, err := config.ScreenRules(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := Compile(chrome, rules); err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestWhatPythonRefusesIsARefusal(t *testing.T) {
	chrome := map[string]any{"composer": "x"}
	if _, err := Compile(chrome, []map[string]any{{"id": "a", "state": "working", "newest": `(x`}}); err == nil {
		t.Error("a rule Python refuses compiled")
	}
	if _, err := Compile(map[string]any{"composer": `[x`}, nil); err == nil {
		t.Error("chrome Python refuses compiled")
	}
	if _, err := Compile(chrome, []map[string]any{{"id": "a", "state": "busy"}}); err == nil {
		t.Error("a state no seat has compiled")
	}
}

const (
	rule80 = "────────────────────────────────────────"
	foot   = "  ⏵⏵ bypass permissions on (shift+tab to cycle)"
)

func TestTheComposerRowReadsAfterPythonsStrip(t *testing.T) {
	got := rulesOf(t, "claude").Read(rule80 + "\n❯ \n" + rule80 + "\n" + foot)
	if got.State != "at_prompt" || got.Rule != "prompt.composer" {
		t.Fatalf("%+v", got)
	}
}

func TestTheComposerTellsTypedTextFromASuggestion(t *testing.T) {
	read := rulesOf(t, "claude")
	for tail, want := range map[string]Reading{
		rule80 + "\n❯ fix the build\n" + rule80 + "\n" + foot:                      {"draft", "prompt.draft", "fix the build"},
		rule80 + "\n\x1b[2m❯ try this\x1b[0m\n" + rule80 + "\n" + foot:             {"at_prompt", "prompt.suggestion", "❯ try this"},
		rule80 + "\n❯ \x1b[7mf\x1b[0m\x1b[2mix it\x1b[0m\n" + rule80 + "\n" + foot: {"at_prompt", "prompt.suggestion", "❯ fix it"},
		"● it said ❯ quoted\nmore output":                                          {},
	} {
		if got := read.Read(tail); got != want {
			t.Errorf("%q: %+v, not %+v", tail, got, want)
		}
	}
}

// A composer holding only a hint in a colour the manifest names faint, a 256-colour one or the
// terminal theme's `90`, is empty; text in the terminal's own colour is typed, under the hint or
// under a muted row above the composer too, and a scroll marker says text is there.
func TestAMutedHintIsAnEmptyComposer(t *testing.T) {
	read := rulesOf(t, "antigravity")
	rule, mark := "\x1b[38;5;239m"+strings.Repeat("─", 80), "\x1b[38;5;111m>\x1b[39m "
	hint := mark + "\x1b[38;5;103mAuto mode: edits & safe commands\x1b[39m"
	framed := func(rows string) string { return rule + "\n" + rows + "\n" + rule }
	for _, each := range []struct{ pane, rule, held string }{
		{framed(hint), "prompt.composer", ""},
		{framed(mark + "\x1b[90mAuto mode: edits & safe commands\x1b[39m"), "prompt.composer", ""},
		{framed(mark + "tell me more"), "draft.typed", "tellmemore"},
		{framed(mark + "\x1b[38;5;103m↑ 2 more lines\x1b[39m"), "draft.typed", ""},
		{framed(hint + "\n  owner draft"), "draft.typed", "ownerdraft"},
		{hint + "\n" + framed(mark+"owner draft"), "draft.typed", "ownerdraft"},
	} {
		held, _ := read.ComposerDraft(each.pane)
		if got := read.Read(each.pane); got.Rule != each.rule || held != each.held {
			t.Errorf("%q: %+v holding %q, not %s holding %q", each.pane, got, held, each.rule, each.held)
		}
	}
}

func TestAgyDraftQuotingControlsStaysADraft(t *testing.T) {
	read := rulesOf(t, "antigravity")
	rule := strings.Repeat("─", 80)
	foot := "                                     agentkit (Gemini 3.8 Flash · high)  /agents"
	for _, marker := range []string{
		"esc to cancel",
		"enter Select · tab Complete",
		"Do you trust the contents of this project? Yes, I trust this folder. No, exit.",
		"You are currently not signed in. Select login method and Enter Select.",
	} {
		pane := rule + "\n> " + marker + "\n" + rule + "\n" + foot
		if got := read.Read(pane); got.State != "draft" || got.Rule != "draft.typed" {
			t.Errorf("%q: got %+v, want draft/draft.typed", marker, got)
		}
	}
	// A short pane clips the trust dialog's navigation hint while keeping both choices usable.
	shortTrust := "Do you trust the contents of this project?\nAntigravity CLI requires permission.\n> Yes, I trust this folder\n  No, exit"
	if got := read.Read(shortTrust); got.State != "asking" || got.Rule != "asking.trust" {
		t.Errorf("short trust: got %+v, want asking/asking.trust", got)
	}
	// Whole-screen rules still read a tall draft quoting cancel and a spinner above it.
	tallDraft := rule + "\n> tell me more\n" + strings.Repeat("  acme draft row\n", 15) + "  esc to cancel\n" + rule
	if got := read.Read(tallDraft); got.State != "draft" || got.Rule != "draft.typed" {
		t.Errorf("tall draft: got %+v, want draft/draft.typed", got)
	}
	spinner := "⣷  Running command... 2s"
	if got := read.Read(spinner + "\n" + tallDraft); got != (Reading{"working", "working.spinner", spinner}) {
		t.Errorf("spinner over tall draft: got %+v, want working/working.spinner", got)
	}
	if _, err := Compile(map[string]any{}, []map[string]any{{"state": "working", "whole": true}}); err == nil {
		t.Error("whole = true without rows should fail to compile")
	}
}

func TestAViewScrolledAwayReadsNothing(t *testing.T) {
	tail := "● old words\n" + "Enter to select · ↑/↓ to navigate\nJump to bottom (ctrl+End) ↓\n" + rule80
	if got := rulesOf(t, "claude").Read(tail); got != (Reading{}) {
		t.Fatalf("%+v", got)
	}
}

func TestSaidLeavesOutTheChromeBelowWhatWasSaid(t *testing.T) {
	said := rulesOf(t, "claude").Said("● done\n" + rule80 + "\n❯ unsent words\n" + rule80 + "\n" + foot)
	if len(said) != 1 || said[0] != "● done" {
		t.Fatalf("%q", said)
	}
}

func TestLastInColour(t *testing.T) {
	pane := "\x1b[31m● API Error\x1b[0m\n● the words API Error"
	if whole, attributes := LastInColour(pane, 0, "● API Error"); !whole || !attributes {
		t.Fatal(whole, attributes)
	}
	if whole, attributes := LastInColour(pane, 1, "● the words API Error"); whole || !attributes {
		t.Fatal(whole, attributes)
	}
	if _, attributes := LastInColour("● API Error", 0, "● API Error"); attributes {
		t.Fatal("a plain capture holds no attributes")
	}
}
