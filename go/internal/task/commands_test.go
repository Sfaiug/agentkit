package task

import (
	"slices"
	"testing"
)

func TestARunWithoutALandingRunsItsLinesEachRoundAndTheSuiteNowhere(t *testing.T) {
	got := RoundCommands([]string{"a", "b  # once", "  the suite  ", "the  suite", "the suite  # once"}, "the suite", false)
	if want := []string{"a", "b", "the  suite"}; !slices.Equal(got, want) {
		t.Fatalf("got %v", got)
	}
}

func TestALandingRunsTheDeclaredSuiteOnce(t *testing.T) {
	suite := "make test 2>&1 | tee log"
	spaced := "make  test  2>&1  |  tee  log"
	got := RoundCommands([]string{
		"a",
		"  " + suite + "  ",
		spaced,
		suite + "  # once",
		"other  # once",
	}, suite, true)
	if want := []string{"a", spaced, "other  # once", suite + "  # once"}; !slices.Equal(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
	every, once := Group(got)
	if !slices.Equal(every, []string{"a", spaced}) || !slices.Equal(once, []string{"other", suite}) {
		t.Fatalf("every %v once %v", every, once)
	}
	if plain := RoundCommands([]string{"a"}, "", true); !slices.Equal(plain, []string{"a"}) {
		t.Fatalf("got %v", plain)
	}
}

func TestAPartOfTheSuitesCommandStaysInEveryRound(t *testing.T) {
	for suite, part := range map[string]string{
		"git ls-files --error-unmatch tests/test_api.py | xargs python3": "git ls-files --error-unmatch tests/test_api.py",
		"sh check.sh 2>&1 --all":         "sh check.sh",
		"cd server && npm test":          "cd server",
		"scripts/test.sh 2>&1 | tee LOG": "scripts/test.sh",
	} {
		got := RoundCommands([]string{"a", part}, suite, true)
		if want := []string{"a", part, suite + "  # once"}; !slices.Equal(got, want) {
			t.Errorf("%q: got %v, want %v", suite, got, want)
		}
	}
}

func TestIsSuiteMatchesExactEdgeSpaceAside(t *testing.T) {
	suite := "sh 'full  suite.sh'"
	for _, match := range []string{suite, "  " + suite + "  ", "\t" + suite + "\n"} {
		if !IsSuite(match, suite) {
			t.Errorf("IsSuite(%q, %q) = false, want true", match, suite)
		}
	}
	for _, other := range []string{"sh 'full suite.sh'", "sh 'full  suite.sh' api", ""} {
		if IsSuite(other, suite) {
			t.Errorf("IsSuite(%q, %q) = true, want false", other, suite)
		}
	}
	if IsSuite(suite, "") || IsSuite(suite, "   ") {
		t.Error("empty suite must match nothing")
	}
}
