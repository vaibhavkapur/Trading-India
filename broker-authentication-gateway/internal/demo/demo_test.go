package demo

import (
	"bytes"
	"context"
	"encoding/json"
	"testing"
)

// TestDemoPassesAndIsReproducible runs the demo twice. Every step must match
// its expectation and both runs must produce byte-identical reports.
func TestDemoPassesAndIsReproducible(t *testing.T) {
	run := func() ([]byte, string) {
		var out bytes.Buffer
		rep, err := Run(context.Background(), &out)
		if err != nil {
			t.Fatalf("demo: %v\n%s", err, out.String())
		}
		if !rep.Passed {
			t.Fatalf("demo steps failed:\n%s", out.String())
		}
		failures := 0
		for _, s := range rep.Steps {
			if s.Kind == "failure" {
				failures++
			}
		}
		if failures < 5 {
			t.Fatalf("demo shows %d failure cases, want at least 5", failures)
		}
		if rep.LeakCheck.Findings != 0 || rep.LeakCheck.SecretsChecked < 20 || rep.LeakCheck.FilesScanned < 3 {
			t.Fatalf("leak check = %+v", rep.LeakCheck)
		}
		raw, err := json.Marshal(rep)
		if err != nil {
			t.Fatal(err)
		}
		return raw, out.String()
	}
	a, textA := run()
	b, textB := run()
	if !bytes.Equal(a, b) || textA != textB {
		t.Fatal("two demo runs produced different reports; the demo must be deterministic")
	}
}
