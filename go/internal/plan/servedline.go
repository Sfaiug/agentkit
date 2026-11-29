package plan

import (
	"cmp"
	"context"
	"strings"

	"agentkit/internal/config"
	"agentkit/internal/notify"
	"agentkit/internal/task"
)

// ServedLine is the open line a seat's task with those checks serves, Python's served_line: the
// first free matching line, or the first taken match, edge space aside, else "" for none, however
// few are open.  It names the line by its link, `<what> · written <when>`.  Read under the seat's
// lock, as Python's open_lines reads it, so a rename never moves the plan out from under the read.
func ServedLine(name string, checks []string, exclude map[string]string) (string, error) {
	var opened []string
	if err := notify.Held(context.Background(), name, func(current string) (err error) {
		opened, err = Open(current)
		return err
	}); err != nil {
		return "", err
	}
	wanted := map[string]bool{}
	for _, check := range checks {
		bare, _ := task.SplitOnce(check)
		wanted[strings.TrimFunc(bare, config.Space)] = true
	}
	taken := ""
	for _, line := range opened {
		if written, _ := parse(line); wanted[strings.TrimFunc(written.Check, config.Space)] {
			link := written.link()
			if _, held := exclude[link]; !held {
				return link, nil
			}
			taken = cmp.Or(taken, link)
		}
	}
	return taken, nil
}
