//go:build linux

package loop

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"agentkit/internal/run"
)

// A terminal following a run parked in its line starts its lander again only landerAgain after
// the look that found the run's driver gone, which started one itself as it left: never sooner,
// however long the follow ran.
func TestAFollowerCountsItsWaitFromTheDriverLeaving(t *testing.T) {
	home := t.TempDir()
	// no user manager: each starts plainly
	for key, value := range map[string]string{"HOME": home, "USERPROFILE": home, "XDG_RUNTIME_DIR": t.TempDir(),
		"AK_TEST_LANDER": filepath.Join(home, "lander")} {
		t.Setenv(key, value)
	}
	began := time.Unix(0, 0)
	at := began // the follow's clock, which only its sleeps move: a lander starts at its look's time
	clock, sleep := followClock, followSleep
	followClock, followSleep = func() time.Time { return at }, func(d time.Duration) { at = at.Add(d) }
	t.Cleanup(func() { followClock, followSleep = clock, sleep })
	dir := filepath.Join(run.Runs(), "fix-api")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := run.Create(dir, run.Fields("state", "waiting", "pid", os.Getpid(), "process_identity", Identity(os.Getpid()),
		"waiting_on", run.Fields("line", ".merge-acme.lock", "joined", 1))); err != nil {
		t.Fatal(err)
	}
	started := filepath.Join(run.Runs(), ".merge-acme.log") // the line's log, which a lander's start opens
	// the look that cleared the driver, and the look before this one
	var left, before time.Time
	Await(dir, func() {
		var err error
		_, unstarted := os.Stat(started)
		switch {
		case left.IsZero() && at.Sub(began) < 2*landerAgain:
			if unstarted == nil {
				t.Fatal("a lander started while the driver lived")
			}
		case left.IsZero():
			left = at
			err = run.Change(dir, func(record *run.Object) error {
				run.SetAll(record, "pid", nil, "process_identity", nil)
				return nil
			})
		case unstarted != nil && at.Sub(left) < 2*landerAgain: // not yet
		case unstarted != nil:
			t.Fatal("no lander started after the driver left")
		case before.Sub(left) < landerAgain:
			t.Fatal("a lander started as the driver left")
		default:
			err = run.Change(dir, func(record *run.Object) error {
				record.Set("state", "done")
				record.Delete("waiting_on")
				return nil
			})
		}
		before = at
		if err != nil {
			t.Fatal(err)
		}
	})
	for range 1000 { // the lander runs apart, on no clock of the test's
		if data, _ := os.ReadFile(os.Getenv("AK_TEST_LANDER")); len(data) > 0 {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("no lander started")
}
