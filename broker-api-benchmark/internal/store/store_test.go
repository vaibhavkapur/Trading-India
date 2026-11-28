package store_test

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/report"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/store"
)

func summary(id string) report.Summary {
	return report.Summary{
		SchemaVersion: domain.SchemaReport,
		Metadata:      domain.RunMetadata{SchemaVersion: domain.SchemaRunMetadata, RunID: id, Mode: domain.ModeFixture},
		Caveats:       []report.Caveat{{Code: report.CaveatFixtureData, Message: "m"}},
		REST:          []report.RESTPlan{}, Streams: []report.StreamPlan{}, RateUsage: []report.RateUsage{},
	}
}

func TestSaveLoadRoundTrip(t *testing.T) {
	root := t.TempDir()
	in := summary("run-1")
	dir, err := store.Save(root, store.Files{Summary: in, Metrics: []byte("# metrics\n")}, false)
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{store.SummaryFile, store.ReportFile, store.MetricsFile} {
		if st, err := os.Stat(filepath.Join(dir, name)); err != nil || st.Size() == 0 {
			t.Fatalf("%s: %v", name, err)
		}
	}
	out, err := store.Load(dir)
	if err != nil {
		t.Fatal(err)
	}
	a, _ := store.MarshalSummary(in)
	b, _ := store.MarshalSummary(out)
	if !bytes.Equal(a, b) {
		t.Fatal("the summary changed across a save and load")
	}
	if !store.Exists(root, "run-1") || store.Exists(root, "run-2") {
		t.Fatal("Exists is wrong")
	}
}

func TestSaveKeepsAnExistingRun(t *testing.T) {
	root := t.TempDir()
	if _, err := store.Save(root, store.Files{Summary: summary("run-1"), Metrics: []byte("first")}, false); err != nil {
		t.Fatal(err)
	}
	_, err := store.Save(root, store.Files{Summary: summary("run-1"), Metrics: []byte("second")}, false)
	if domain.CodeOf(err) != domain.CodeRunExists {
		t.Fatalf("got %v, want RUN_EXISTS", err)
	}
	if raw, _ := os.ReadFile(filepath.Join(root, "run-1", store.MetricsFile)); string(raw) != "first" {
		t.Fatal("the existing run was modified")
	}
	if _, err := store.Save(root, store.Files{Summary: summary("run-1"), Metrics: []byte("second")}, true); err != nil {
		t.Fatal(err)
	}
	if raw, _ := os.ReadFile(filepath.Join(root, "run-1", store.MetricsFile)); string(raw) != "second" {
		t.Fatal("overwrite did not replace the run")
	}
	// No temporary directory is left behind.
	entries, _ := os.ReadDir(root)
	if len(entries) != 1 {
		t.Fatalf("%d entries in the store, want 1", len(entries))
	}
}

func TestSaveRefusesSecretsAndBadIDs(t *testing.T) {
	root := t.TempDir()
	s := summary("run-1")
	s.Caveats[0].Message = "token fixture-zerodha-access_token leaked"
	_, err := store.Save(root, store.Files{Summary: s, Forbidden: []string{"", "fixture-zerodha-access_token"}}, false)
	if domain.CodeOf(err) != domain.CodeInternal {
		t.Fatalf("got %v, want INTERNAL", err)
	}
	if store.Exists(root, "run-1") {
		t.Fatal("a run containing a secret was written")
	}
	if _, err := store.Save(root, store.Files{Summary: summary("../escape")}, false); domain.CodeOf(err) != domain.CodeInvalidInput {
		t.Fatalf("path traversal in run id: %v", err)
	}
}

func TestLoadRejectsWhatItDoesNotUnderstand(t *testing.T) {
	dir := t.TempDir()
	write := func(body string) {
		if err := os.WriteFile(filepath.Join(dir, store.SummaryFile), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := store.Load(dir); domain.CodeOf(err) != domain.CodeSourceUnavailable {
		t.Fatalf("missing: %v", err)
	}
	write(`{"schema_version":"benchmark_report/v2"}`)
	if _, err := store.Load(dir); domain.CodeOf(err) != domain.CodeUnsupportedSchema {
		t.Fatalf("schema: %v", err)
	}
	write(`{"schema_version":"benchmark_report/v1","surprise":1}`)
	if _, err := store.Load(dir); domain.CodeOf(err) != domain.CodeInvalidInput {
		t.Fatalf("unknown field: %v", err)
	}
	write(`not json`)
	if _, err := store.Load(dir); domain.CodeOf(err) != domain.CodeInvalidInput {
		t.Fatalf("garbage: %v", err)
	}
}
