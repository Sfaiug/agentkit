package screen

import (
	"slices"
	"strings"
	"testing"
)

// A command a harness moved to the background is held while its screen lists it under the
// composer; the list gone holds nothing, and a footer too narrow to read says nothing either way.
func TestHeldIsTheBackgroundListUnderTheComposer(t *testing.T) {
	read := rulesOf(t, "antigravity")
	rule, footer := strings.Repeat("─", 40), "? for shortcuts              agentkit (GPT-OSS 120B (Medium))  /agents · 1 task(s) · /tasks"
	for _, each := range []struct {
		name, tail string
		held       []string
		read       bool
	}{
		{"one running", rule + "\n>\n" + rule + "\n  ● [12:08:46] sleep 45 running\n" + rule + "\n" + footer, []string{"shell"}, true},
		{"two running", rule + "\n>\n" + rule + "\n● [12:08:46] sleep 45 running\n● [12:09:01] make acme running\n" + rule + "\n" + footer, []string{"shell", "shell"}, true},
		{"none", rule + "\n>\n" + rule + "\n? for shortcuts              agentkit (GPT-OSS 120B (Medium))  /agents", []string{}, true},
		{"too narrow", rule + "\n>\n" + rule + "\n? for shortcuts", nil, false},
		{"1.5 none", "  STARTED\n" + rule + "\n>\n" + rule, []string{}, true},
		{"1.5 muted hint", rule + "\n> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n" + rule, []string{}, true},
		{"1.5 multi-line draft", rule + "\n> first line\n  second line\n" + rule, []string{}, true},
		{"1.5 rule-shaped continuation", rule + "\n> first line\n  ────────\n  second line\n" + rule, []string{}, true},
		{"1.5 rule-shaped continuation with running", rule + "\n> first line\n  ────────\n  second line\n" + rule + "\n  ● [14:54:48] sleep 900 running\n" + rule, []string{"shell"}, true},
		{"1.5 three running", "  STARTED\n" + rule + "\n>\n" + rule + "\n  ● [14:54:48] sleep 900 running\n  ● [14:54:47] sleep 900 running\n  ● [14:54:47] sleep 900 running\n" + rule, []string{"shell", "shell", "shell"}, true},
		{"1.5 overflow", rule + "\n>\n" + rule + "\n  ● [14:54:48] sleep 900 running\n  ● [14:54:47] sleep 900 running\n  ↓ 7 more\n" + rule, []string{"shell", "shell", "shell"}, true},
		{"1.5 quoted list above composer", rule + "\n> quoted\n" + rule + "\n  ● [12:00:00] fake running\n" + rule + "\n  STARTED\n" + rule + "\n>\n" + rule, []string{}, true},
		{"1.5 no composer box", rule + "\n  ● [14:54:48] sleep 900 running\n" + rule, nil, false},
		{"1.5 non-running row", rule + "\n>\n" + rule + "\n  ● [14:54:48] sleep 900 done\n" + rule, nil, false},
		{"1.5 overflow only", rule + "\n>\n" + rule + "\n  ↓ 7 more\n" + rule, nil, false},
		{"1.5 two overflow rows", rule + "\n>\n" + rule + "\n  ● [14:54:48] sleep 900 running\n  ↓ 7 more\n  ↓ 1 more\n" + rule, nil, false},
	} {
		held, known := read.Held(each.tail)
		if known != each.read || !slices.Equal(held, each.held) {
			t.Errorf("%s: %q, %v", each.name, held, known)
		}
	}
	if held, known := rulesOf(t, "claude").Held("anything"); held != nil || known {
		t.Error("a harness whose manifest reads none said what it holds")
	}
}
