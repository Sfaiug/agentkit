package cli

import (
	"context"
	"slices"
	"strings"
	"sync"
	"unicode"
	"unicode/utf8"

	"agentkit/internal/config"
	"agentkit/internal/machines"
	"agentkit/internal/menu"
	"agentkit/internal/seat"
	"agentkit/internal/terminal"
)

// menuMachines is `Machines` on `c` (menu.config_machines), from the tick's records alone: a row
// for every machine ak may use, this one first, Enter opening its work but on this one's.  Last,
// `+ add a machine` takes an ssh address, with the line that makes a new machine ready under its
// field, and adds the machine once it answers, else says why not (machines.Ask, machines.Add);
// Esc while it is asked goes back, nothing written.  A read of config.toml that fails closes it
// and a machine's page over it, what it returns saying why for `c` to show under its rows, as
// Python's config.Error brings the owner back; false hands it to Python.
func menuMachines(keyboard *terminal.Keyboard, painter *terminal.Painter) (string, bool) {
	join := sync.OnceValues(machines.JoinLine) // made as the field first opens: it makes ak's key
	add := menu.PageRow{Label: "+ add a machine", Field: func(typed string) string {
		name := strings.TrimFunc(typed, config.Space)
		if name == "" {
			return ""
		}
		why, err := waitAdapter("config · machines", "asking "+name, nil, keyboard, painter, func(ctx context.Context) (string, error) {
			return machines.Ask(ctx, name), nil
		})
		if err != nil || why != "" {
			return why // gone back, or it did not answer: nothing written
		}
		return saved(machines.Add(name, seat.KeepConfigEfforts))
	}, Placeholder: "its ssh address: a Host of ~/.ssh/config, a host name or user@host",
		Around: func(s terminal.Screen) []string {
			line, err := join()
			words := "Run this on a new Linux machine, then type above the address it prints:"
			if err != nil {
				words = "The line that makes a new machine ready cannot be made: " + config.PyError(err)
			}
			lines := []string{""}
			for _, part := range terminal.Wrap(words, s.LayoutWidth()-4) {
				lines = append(lines, s.Styled("    "+part, "dim"))
			}
			if err != nil {
				return lines
			}
			return append(lines, s.Unbroken("    "+line)...)
		}}
	var why error // the read of config.toml that failed
	if configPage("machines", "", func() ([]menu.PageRow, bool) {
		known := machines.Known()
		names := make([]string, len(known))
		for i, machine := range known {
			names[i] = machine.Name
		}
		var rows []menu.PageRow
		for _, machine := range known {
			var work []string
			if work, why = machine.Work(); why != nil {
				return nil, false
			}
			label := machineLabel(machine.Name, names)
			row := menu.PageRow{
				Key:   machine.Name,
				Label: label,
				Marks: []menu.PageMark{
					{Word: "runs", On: slices.Contains(work, "turns")},
					{Word: "tests", On: slices.Contains(work, "tests")},
				},
				Value: machine.Overview(),
			}
			if machine.Name != machines.Here {
				name := machine.Name
				row.Open = func() bool { return menuMachineWork(name, label, &why, keyboard, painter) }
			}
			rows = append(rows, row)
		}
		why = config.Check() // last, so a file breaking under the reads above closes it too
		return append(rows, add), why == nil
	}, keyboard, painter) {
		return "", true
	}
	if why != nil {
		return why.Error(), true
	}
	return "", false
}

// machineLabel is how `config · machines` names `name` among the listed `names` (menu.machine_label):
// the part after the last `@`, cut at its first `.` where that part begins with a letter, or `name`
// itself where two listed machines would show the same short name.
func machineLabel(name string, names []string) string {
	short := func(listed string) string {
		host := listed
		if at := strings.LastIndexByte(listed, '@'); at >= 0 {
			host = listed[at+1:]
		}
		if host == "" {
			return listed
		}
		if r, _ := utf8.DecodeRuneInString(host); unicode.IsLetter(r) {
			host, _, _ = strings.Cut(host, ".")
		}
		return host
	}
	shown := short(name)
	seen := map[string]struct{}{}
	count := 0
	for _, other := range names {
		if _, ok := seen[other]; ok {
			continue
		}
		seen[other] = struct{}{}
		if short(other) == shown {
			count++
			if count > 1 {
				return name
			}
		}
	}
	return shown
}

// menuMachineWork is `config · machines · <label>`: a mark for each work a machine may take,
// Space flipping it, saved at once, but builds and reviews on a Mac.  Each draw and each flip reads
// the machine afresh, as a probe may land while the page is open, and one of config.toml that
// fails closes it, `why` saying so, as on Machines' own page.
func menuMachineWork(name, label string, why *error, keyboard *terminal.Keyboard, painter *terminal.Painter) bool {
	return configPage("machines · "+label, "", func() ([]menu.PageRow, bool) {
		work, err := machines.Named(name).Work()
		if err == nil {
			err = config.Check() // last, as on Machines' page
		}
		if *why = err; err != nil {
			return nil, false
		}
		var rows []menu.PageRow
		for _, mark := range [][2]string{{"turns", "builds and reviews"}, {"tests", "tests"}} {
			on, value := slices.Contains(work, mark[0]), "off"
			if on {
				value = "on"
			}
			rows = append(rows, menu.PageRow{Label: mark[1], Value: value, On: on, Flip: func() string { return flipWork(name, mark[0]) }})
		}
		return rows, true
	}, keyboard, painter)
}

// flipWork saves the machine's marks with `word` flipped, refusing, nothing written, marks it
// could not take as saved (menu.config_machines' flip).  Marks that cannot be read Save refuses.
func flipWork(name, word string) string {
	machine := machines.Named(name)
	work, _ := machine.Work()
	flipped := slices.DeleteFunc([]string{"turns", "tests"}, func(each string) bool {
		return slices.Contains(work, each) == (each == word)
	})
	if !slices.Equal(machine.Takes(flipped), flipped) {
		return "this machine cannot build or review"
	}
	return saved(machine.Save(flipped, seat.KeepConfigEfforts))
}

// saved is what a page says of a save, Python's menu._saved: nothing where it held.
func saved(err error) string {
	if err != nil {
		return "config: " + config.PyError(err)
	}
	return ""
}
