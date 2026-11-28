package task

import (
	"cmp"
	"regexp"
	"strings"

	"agentkit/internal/config"
)

var unslug = regexp.MustCompile(`[^a-z0-9]+`)

// Slug is Python's slugify: Python lowers İ to i and a combining dot, Go to i alone.
func Slug(title string) string {
	slug := unslug.ReplaceAllString(strings.ToLower(strings.ReplaceAll(title, "İ", "i̇")), "-")
	slug = strings.Trim(slug, "-")
	return cmp.Or(strings.Trim(slug[:min(len(slug), 40)], "-"), "task")
}

// WithoutFront is AGENTS.md text past its front matter.
func WithoutFront(text string) string {
	if at := agentsRe.FindStringIndex(text); at != nil {
		return text[at[1]:]
	}
	return text
}

// Group is a command list split on the `# once` marker, markers stripped, Python's group_commands.
func Group(cmds []string) (every, once []string) {
	for _, cmd := range cmds {
		if bare, marked := SplitOnce(cmd); marked {
			once = append(once, bare)
		} else {
			every = append(every, bare)
		}
	}
	return every, once
}

// RoundCommands is the done-when as a round runs it, Python's with_suite: the lines less the
// declared suite's, "" for none; a run that lands has the suite as its one `# once` line, one that
// does not runs it nowhere and every other line each round, its mark stripped.
func RoundCommands(cmds []string, suite string, landing bool) []string {
	var kept []string
	target := collapsed(suite)
	for _, cmd := range cmds {
		bare, marked := SplitOnce(cmd)
		if suite != "" && (marked && bare == suite || !marked && collapsed(bare) == target) {
			continue
		}
		if !landing {
			cmd = bare
		}
		kept = append(kept, cmd)
	}
	if suite == "" || !landing {
		return kept
	}
	return append(kept, suite+"  # once")
}

func collapsed(text string) string {
	return strings.Join(strings.FieldsFunc(text, config.Space), " ")
}

// FrontLines is the lines of AGENTS.md front matter that say something: neither blank nor a comment.
func FrontLines(text string) []string {
	match := agentsRe.FindStringSubmatch(text)
	if match == nil {
		return nil
	}
	var found []string
	for _, line := range config.SplitLines(match[1]) {
		trimmed := strings.TrimFunc(line, config.Space)
		if trimmed != "" && !strings.HasPrefix(trimmed, "#") {
			found = append(found, trimmed)
		}
	}
	return found
}
