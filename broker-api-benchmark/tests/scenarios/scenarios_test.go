// Package scenarios_test runs the project's required scenarios as automated
// assertions. The checks themselves live in internal/acceptance so that
// "brokerbench verify" writes the same results into the validation report.
package scenarios_test

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/acceptance"
)

const fixtures = "../../fixtures"

// required lists the checks that must pass offline. The first five are the
// scenarios the project plan names; the rest cover its shared gates.
var required = []string{
	"delay-100ms-detected",
	"throttle-within-budget",
	"missing-timestamp-not-fabricated",
	"rate-limit-and-auth-classified-separately",
	"equivalent-endpoints-and-sample-sizes",
	"stream-recovery-measured",
	"rerun-is-byte-identical",
	"stored-summary-is-redacted",
	"invalid-inputs-rejected",
	"live-access-fails-closed",
}

func index(r acceptance.Report) map[string]acceptance.Check {
	m := map[string]acceptance.Check{}
	for _, c := range r.Checks {
		m[c.ID] = c
	}
	return m
}

func TestRequiredScenarios(t *testing.T) {
	rep := acceptance.Run(context.Background(), acceptance.Options{FixturesDir: fixtures})
	checks := index(rep)
	for _, id := range required {
		t.Run(id, func(t *testing.T) {
			c, ok := checks[id]
			if !ok {
				t.Fatal("the check does not exist")
			}
			if c.Status != acceptance.StatusPass {
				t.Fatalf("%s: %s", c.Status, c.Detail)
			}
			if len(c.Evidence) == 0 {
				t.Fatal("a passing check must record its evidence")
			}
		})
	}
	// The real-socket check is not part of the offline suite and says so.
	if c := checks["loopback-delay-100ms-within-tolerance"]; c.Status != acceptance.StatusNotRun || c.Detail == "" {
		t.Errorf("loopback check: %+v", c)
	}
	if len(rep.Checks) != len(required)+1 {
		t.Errorf("%d checks in the report, %d accounted for here", len(rep.Checks), len(required)+1)
	}
	// The report never claims that a broker was contacted.
	if rep.LiveBrokerTests.Status != "not_performed" || !strings.Contains(acceptance.Markdown(rep), "Live broker tests: not_performed") {
		t.Errorf("live broker tests: %+v", rep.LiveBrokerTests)
	}
}

// copyFixtures copies the fixtures and rewrites one file.
func copyFixtures(t *testing.T, file string, rewrite func(string) string) string {
	t.Helper()
	dst := t.TempDir()
	if err := os.CopyFS(dst, os.DirFS(fixtures)); err != nil {
		t.Fatal(err)
	}
	p := filepath.Join(dst, file)
	raw, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	out := rewrite(string(raw))
	if out == string(raw) {
		t.Fatalf("the rewrite of %s changed nothing", file)
	}
	if err := os.WriteFile(p, []byte(out), 0o600); err != nil {
		t.Fatal(err)
	}
	return dst
}

func replaceWith(t *testing.T, source, id string) func(string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(fixtures, "scenarios", source+".json"))
	if err != nil {
		t.Fatal(err)
	}
	return func(string) string {
		return strings.Replace(string(raw), `"id": "`+source+`"`, `"id": "`+id+`"`, 1)
	}
}

// The checks are only evidence if they can fail. Each case breaks the
// fixture a check depends on and expects exactly that check to report it.
func TestChecksFailWhenTheBehaviourIsAbsent(t *testing.T) {
	cases := []struct {
		name, file, check string
		rewrite           func(string) string
	}{
		{"no delay injected", "scenarios/delay-100ms.json", "delay-100ms-detected", replaceWith(t, "baseline", "delay-100ms")},
		{"delay of 103 ms is outside the tolerance", "scenarios/delay-100ms.json", "delay-100ms-detected",
			func(s string) string { return strings.Replace(s, `"delay": "100ms"`, `"delay": "103ms"`, 1) }},
		{"timestamps never missing", "scenarios/missing-timestamps.json", "missing-timestamp-not-fabricated", replaceWith(t, "baseline", "missing-timestamps")},
		{"no 429 and no auth failure", "scenarios/faults.json", "rate-limit-and-auth-classified-separately", replaceWith(t, "baseline", "faults")},
		{"stream never drops", "scenarios/ws-reconnect.json", "stream-recovery-measured", replaceWith(t, "baseline", "ws-reconnect")},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			dir := copyFixtures(t, tc.file, tc.rewrite)
			checks := index(acceptance.Run(context.Background(), acceptance.Options{FixturesDir: dir}))
			if c := checks[tc.check]; c.Status != acceptance.StatusFail || c.Detail == "" {
				t.Fatalf("%s reported %q; it must fail when %s", tc.check, c.Status, tc.name)
			}
			// Unrelated checks keep passing: the failure is specific.
			if c := checks["invalid-inputs-rejected"]; c.Status != acceptance.StatusPass {
				t.Fatalf("unrelated check failed: %s", c.Detail)
			}
		})
	}
}
