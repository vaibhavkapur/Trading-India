package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const fixtures = "../../fixtures"

func cfg(name string) string { return filepath.Join(fixtures, "runs", name+".json") }

func exec(t *testing.T, args ...string) (code int, stdout, stderr string) {
	t.Helper()
	var o, e bytes.Buffer
	code = run(args, &o, &e)
	return code, o.String(), e.String()
}

func TestRunReportCompare(t *testing.T) {
	t.Setenv("TRADING_MODE", "")
	out := t.TempDir()

	code, stdout, stderr := exec(t, "validate", "--config", cfg("faults"))
	if code != exitOK || !strings.Contains(stdout, `"valid": true`) || !strings.Contains(stdout, `"slots_per_broker": 124`) {
		t.Fatalf("validate: %d %s %s", code, stdout, stderr)
	}

	var first struct {
		RunID    string `json:"run_id"`
		Complete bool   `json:"complete"`
		Summary  string `json:"summary"`
		Report   string `json:"report"`
		Metrics  string `json:"metrics"`
	}
	code, stdout, stderr = exec(t, "run", "--config", cfg("faults"), "--out", out, "--log-level", "info")
	if code != exitOK {
		t.Fatalf("run: %d %s", code, stderr)
	}
	// The log explains every gap in the results by run, plan, broker and
	// slot, with the two failure classes told apart.
	for _, want := range []string{
		`"msg":"rate limited; backing off","run_id":"faults","correlation_id":"faults/rest-full/upstox/`,
		`"msg":"broker halted: failing closed","run_id":"faults","correlation_id":"faults/rest-full/groww/`,
		`"status":"auth_error"`, `"status":"rate_limited"`, `"status":"timeout"`, `"status":"malformed_response"`, `"status":"server_error"`,
	} {
		if !strings.Contains(stderr, want) {
			t.Errorf("log lacks %s", want)
		}
	}
	if err := json.Unmarshal([]byte(stdout), &first); err != nil || first.RunID != "faults" || !first.Complete {
		t.Fatalf("run output %q: %v", stdout, err)
	}
	for _, p := range []string{first.Summary, first.Report, first.Metrics} {
		if st, err := os.Stat(p); err != nil || st.Size() == 0 {
			t.Fatalf("%s: %v", p, err)
		}
	}
	// No credential value appears in the log or the stored summary.
	summary, _ := os.ReadFile(first.Summary)
	for _, text := range []string{stderr, string(summary)} {
		if strings.Contains(text, "fixture-token") || strings.Contains(text, "Bearer ") {
			t.Fatal("a credential value was written")
		}
	}

	// A stored run is never replaced silently.
	if code, _, stderr = exec(t, "run", "--config", cfg("faults"), "--out", out); code != exitInvalid || !strings.Contains(stderr, "RUN_EXISTS") {
		t.Fatalf("second run: %d %s", code, stderr)
	}
	if code, _, stderr = exec(t, "run", "--config", cfg("faults"), "--out", out, "--overwrite"); code != exitOK {
		t.Fatalf("overwrite: %d %s", code, stderr)
	}
	again, _ := os.ReadFile(first.Summary)
	if !bytes.Equal(summary, again) {
		t.Fatal("the same configuration produced a different summary")
	}

	dir := filepath.Join(out, "faults")
	code, stdout, _ = exec(t, "report", "--run", dir)
	if code != exitOK || !strings.Contains(stdout, "# Broker API benchmark") || !strings.Contains(stdout, "rate_limited") {
		t.Fatalf("report: %d", code)
	}
	code, stdout, _ = exec(t, "report", "--run", dir, "--format", "json")
	if code != exitOK || !bytes.Equal([]byte(stdout), summary) {
		t.Fatalf("report --format json must reproduce the stored summary (exit %d)", code)
	}

	code, stdout, _ = exec(t, "report", "--run", dir, "--format", "assumptions")
	if code != exitOK || !strings.Contains(stdout, `"schema_version": "run_assumptions/v1"`) || !strings.Contains(stdout, `"id": "dhan-endpoint-quote_full"`) ||
		!strings.Contains(stdout, `"verification": "unverified"`) || !strings.Contains(stdout, `"code": "FIXTURE_DATA"`) {
		t.Fatalf("report --format assumptions: %d %s", code, stdout)
	}

	if code, _, stderr = exec(t, "run", "--config", cfg("missing-timestamps"), "--out", out); code != exitOK {
		t.Fatalf("second scenario: %d %s", code, stderr)
	}
	code, stdout, _ = exec(t, "compare", "--baseline", dir, "--candidate", filepath.Join(out, "missing-timestamps"), "--format", "json")
	if code != exitOK || !strings.Contains(stdout, `"schema_version": "run_comparison/v1"`) || !strings.Contains(stdout, `"scenario"`) {
		t.Fatalf("compare: %d %s", code, stdout)
	}
	code, stdout, _ = exec(t, "compare", "--baseline", dir, "--candidate", dir)
	if code != exitOK || !strings.Contains(stdout, "no_significant_change") || strings.Contains(stdout, "| increase |") {
		t.Fatalf("compare with itself: %d %s", code, stdout)
	}

	// Without --out the report goes to standard output and nothing is stored.
	code, stdout, _ = exec(t, "run", "--config", cfg("ws-reconnect"))
	if code != exitOK || !strings.Contains(stdout, "Stream") {
		t.Fatalf("run to stdout: %d", code)
	}
	if _, err := os.Stat(filepath.Join(out, "ws-reconnect")); err == nil {
		t.Fatal("a run was stored without --out")
	}
}

func TestInformationalCommands(t *testing.T) {
	code, stdout, _ := exec(t, "capabilities")
	var matrix struct {
		SchemaVersion string           `json:"schema_version"`
		Brokers       []map[string]any `json:"brokers"`
	}
	if err := json.Unmarshal([]byte(stdout), &matrix); code != exitOK || err != nil || len(matrix.Brokers) != 4 || matrix.SchemaVersion != "capability_matrix/v1" {
		t.Fatalf("capabilities: %d %v", code, err)
	}
	code, stdout, _ = exec(t, "version")
	if code != exitOK || !strings.Contains(stdout, `"name": "brokerbench"`) {
		t.Fatalf("version: %d %s", code, stdout)
	}
	if code, stdout, _ = exec(t, "help"); code != exitOK || !strings.Contains(stdout, "Usage:") {
		t.Fatalf("help: %d", code)
	}
}

func TestRejectedInputExitsWith2(t *testing.T) {
	t.Setenv("TRADING_MODE", "")
	for _, args := range [][]string{
		{},
		{"trade"},
		{"run"},
		{"run", "--config", cfg("faults"), "--log-level", "loud"},
		{"run", "--config", cfg("faults"), "extra"},
		{"run", "--config", "absent.json"},
		{"run", "--place-order"},
		{"validate"},
		{"report"},
		{"report", "--run", t.TempDir()},
		{"report", "--run", "x", "--format", "pdf"},
		{"compare", "--baseline", "x"},
		{"verify", "--fixtures", fixtures},
	} {
		if code, _, stderr := exec(t, args...); code != exitInvalid || stderr == "" {
			t.Errorf("%v: exit %d, stderr %q", args, code, stderr)
		}
	}
}

// The environment alone never switches a fixture configuration to live
// access, and a fixture run needs no environment at all.
func TestTradingModeMustAgreeWithTheConfiguration(t *testing.T) {
	t.Setenv("TRADING_MODE", "live_read_only")
	code, _, stderr := exec(t, "run", "--config", cfg("faults"))
	if code != exitInvalid || !strings.Contains(stderr, "PERMISSION_DENIED") {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	t.Setenv("TRADING_MODE", "fixture")
	if code, _, stderr = exec(t, "validate", "--config", cfg("faults")); code != exitOK {
		t.Fatalf("exit %d: %s", code, stderr)
	}
}

func TestVerifyWritesTheValidationReport(t *testing.T) {
	out := t.TempDir()
	code, stdout, stderr := exec(t, "verify", "--fixtures", fixtures, "--out", out)
	if code != exitOK || strings.HasPrefix(stdout, "fail ") || strings.Contains(stdout, "\nfail ") {
		t.Fatalf("verify: %d\n%s\n%s", code, stdout, stderr)
	}
	raw, err := os.ReadFile(filepath.Join(out, "validation-report.json"))
	if err != nil || !strings.Contains(string(raw), `"status": "not_performed"`) {
		t.Fatalf("the report must state that live broker tests were not performed: %v", err)
	}
	if _, err := os.Stat(filepath.Join(out, "validation-report.md")); err != nil {
		t.Fatal(err)
	}
	// A missing fixture directory makes checks fail, which is exit status 1.
	if code, _, _ = exec(t, "verify", "--fixtures", t.TempDir(), "--out", t.TempDir()); code != exitFailed {
		t.Fatalf("verify without fixtures: exit %d, want %d", code, exitFailed)
	}
}
