package report

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

const pkgGW = "github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway"
const pkgScan = "github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/secretscan"

func ev(action, pkg, test string) string {
	b, _ := json.Marshal(map[string]string{"Action": action, "Package": pkg, "Test": test})
	return string(b)
}

// testJSON builds `go test -json` output in which every required scenario
// has the given result.
func testJSON(result func(test string) string) string {
	var lines []string
	lines = append(lines, `{"Action":"start","Package":"`+pkgGW+`"}`, "not json at all", `{"Action":"output","Package":"`+pkgGW+`","Output":"x"}`)
	for _, rs := range RequiredScenarios {
		pkg := pkgGW
		if rs.Test == "TestScenario_RepositoryHoldsNoSecrets" {
			pkg = pkgScan
		}
		lines = append(lines, ev("run", pkg, rs.Test), ev("pass", pkg, rs.Test+"/first"), ev("pass", pkg, rs.Test+"/second"))
		if r := result(rs.Test); r != "" {
			if r == "fail" {
				lines = append(lines, ev("fail", pkg, rs.Test+"/third"))
			}
			lines = append(lines, ev(r, pkg, rs.Test))
		}
	}
	lines = append(lines, ev("pass", pkgGW, "TestOther"), ev("skip", pkgGW, "TestSkipped"), ev("pass", pkgGW, ""), ev("pass", pkgScan, ""),
		ev("skip", "github.com/vaibhavkapur/trading-india/broker-authentication-gateway/fixtures", ""))
	return strings.Join(lines, "\n") + "\n"
}

const benchText = `goos: darwin
goarch: arm64
pkg: github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway
cpu: Synthetic CPU
BenchmarkAccessDecision-10       	     200	      5358 ns/op	   21614 B/op	      48 allocs/op
BenchmarkNoMem-10    	     200	       206.9 ns/op
PASS
ok  	github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway	6.128s
`

const lintOK = `{"check":"gofmt","status":"pass"}
{"check":"govulncheck","status":"skipped","detail":"not installed"}
`

type files struct{ tests, bench, lint, pg string }

func build(t *testing.T, f files) (Validation, Result, string) {
	t.Helper()
	dir := t.TempDir()
	in := Inputs{OutDir: filepath.Join(dir, "out")}
	put := func(name, content string) string {
		if content == "" {
			return ""
		}
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	in.TestJSON, in.BenchText, in.LintJSON, in.PostgresTestJSON = put("tests.json", f.tests), put("bench.txt", f.bench), put("lint.jsonl", f.lint), put("pg.json", f.pg)
	res, err := Build(context.Background(), in)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(filepath.Join(in.OutDir, "validation-report.json"))
	if err != nil {
		t.Fatal(err)
	}
	var v Validation
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	md, err := os.ReadFile(filepath.Join(in.OutDir, "validation-report.md"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(in.OutDir, "demo-transcript.txt")); err != nil {
		t.Fatal(err)
	}
	if len(res.Files) != 3 || res.Overall != v.Overall {
		t.Fatalf("result = %+v", res)
	}
	return v, res, string(md)
}

func allPass(string) string { return "pass" }

func TestReportPass(t *testing.T) {
	v, _, md := build(t, files{tests: testJSON(allPass), bench: benchText, lint: lintOK})
	if v.Overall != "pass" || v.SchemaVersion != Schema {
		t.Fatalf("overall = %s (%s)", v.Overall, v.OverallReason)
	}
	if len(v.Scenarios) != len(RequiredScenarios) {
		t.Fatalf("%d scenarios", len(v.Scenarios))
	}
	for _, s := range v.Scenarios {
		if s.Status != "pass" || s.Subtests != 2 || s.SubtestsFailed != 0 || s.Package == "" || s.Evidence == "" {
			t.Errorf("scenario = %+v", s)
		}
	}
	// Totals count subtests; package-level events are not tests.
	wantPassed := len(RequiredScenarios)*3 + 1
	if v.Tests.Passed != wantPassed || v.Tests.Failed != 0 || v.Tests.Skipped != 1 || len(v.Tests.Packages) != 3 {
		t.Fatalf("tests = %+v", v.Tests)
	}
	if fmt.Sprint(v.Tests.SkippedTests) != "["+pkgGW+" TestSkipped]" {
		t.Errorf("skipped tests = %v; a skip must be named", v.Tests.SkippedTests)
	}
	for _, p := range v.Tests.Packages {
		if strings.HasSuffix(p.Package, "/fixtures") && p.Status != "no test files" {
			t.Errorf("package without tests reported as %q", p.Status)
		}
	}
	if len(v.Performance.Results) != 2 || !v.Performance.Provided || v.Performance.Environment.CPU != "Synthetic CPU" {
		t.Fatalf("performance = %+v", v.Performance)
	}
	b0, b1 := v.Performance.Results[0], v.Performance.Results[1]
	if b0.Name != "BenchmarkAccessDecision" || b0.Iterations != 200 || b0.NsPerOp != 5358 || b0.BytesPerOp == nil || *b0.BytesPerOp != 21614 || *b0.AllocsPerOp != 48 || !strings.HasSuffix(b0.Package, "/gateway") {
		t.Errorf("benchmark = %+v", b0)
	}
	if b1.NsPerOp != 206.9 || b1.BytesPerOp != nil || b1.AllocsPerOp != nil {
		t.Errorf("a benchmark without memory figures must report them as null, not zero: %+v", b1)
	}
	// Performance evidence carries what is needed to read it.
	p := v.Performance
	for name, field := range map[string]string{"workload": p.Workload, "seed": p.Seed, "baseline": p.Baseline, "units": p.Units, "caveat": p.Caveat, "go": p.Environment.GoVersion, "os": p.Environment.GOOS} {
		if field == "" {
			t.Errorf("performance %s is empty", name)
		}
	}
	if len(v.Checks) != 2 || v.Checks[1].Status != "skipped" {
		t.Fatalf("checks = %+v", v.Checks)
	}
	if !v.Demo.Passed || len(v.Demo.Steps) < 10 || v.Demo.LeakCheck.Findings != 0 {
		t.Fatalf("demo = passed %v, %d steps", v.Demo.Passed, len(v.Demo.Steps))
	}
	if len(v.Assumptions) == 0 || len(v.Unverified) == 0 || len(v.ScopeLimits) == 0 {
		t.Fatal("assumptions, unverified items and scope limits are all required")
	}
	// A pass never claims more than was checked.
	if v.Postgres.Status != "not_run" || !strings.Contains(v.OverallReason, "PostgreSQL store was not exercised") || !strings.Contains(v.OverallReason, "nothing was verified against a live broker") {
		t.Errorf("overall reason overstates the result: %q (postgres %+v)", v.OverallReason, v.Postgres)
	}
	for _, want := range []string{"**Overall: pass.**", "Nothing was verified against a live broker", "## Not verified", "## Scope limits", "## Assumptions",
		"skipped | not installed", "`TestScenario_InvalidOAuthStateRejected`", "Status: **not_run**", "Skipped tests:", "n/a"} {
		if !strings.Contains(md, want) {
			t.Errorf("markdown report lacks %q", want)
		}
	}
}

func TestReportVerdicts(t *testing.T) {
	failOne := func(test string) string {
		if test == "TestScenario_ExpiredTokenBlocksCalls" {
			return "fail"
		}
		return "pass"
	}
	missingOne := func(test string) string {
		if test == "TestScenario_SandboxTokenCannotAuthenticateLive" {
			return ""
		}
		return "pass"
	}
	skipOne := func(test string) string {
		if test == "TestScenario_RevocationDisablesDependentAccess" {
			return "skip"
		}
		return "pass"
	}
	pgPass := ev("pass", "x/postgres", "TestPostgresStoreConformance") + "\n" + ev("pass", "x/postgres", "") + "\n"
	pgSkip := ev("skip", "x/postgres", "TestPostgresStoreConformance") + "\n" + ev("pass", "x/postgres", "TestOpenDoesNotLeakTheDSN") + "\n"
	pgFail := ev("fail", "x/postgres", "TestPostgresStoreConformance") + "\n"
	cases := []struct {
		name     string
		f        files
		overall  string
		reason   string
		pgStatus string
	}{
		{"nothing supplied", files{}, "incomplete", "no test results supplied", "not_run"},
		{"no lint", files{tests: testJSON(allPass), bench: benchText}, "incomplete", "no lint or scan results supplied", "not_run"},
		{"no bench", files{tests: testJSON(allPass), lint: lintOK}, "incomplete", "no benchmark results supplied", "not_run"},
		{"empty bench output", files{tests: testJSON(allPass), lint: lintOK, bench: "PASS\n"}, "incomplete", "no benchmark results supplied", "not_run"},
		{"scenario failed", files{tests: testJSON(failOne), bench: benchText, lint: lintOK}, "fail", "scenario failed: Expired token blocks calls", "not_run"},
		{"scenario missing", files{tests: testJSON(missingOne), bench: benchText, lint: lintOK}, "incomplete", "scenario not run: Sandbox token cannot authenticate live requests", "not_run"},
		{"scenario skipped", files{tests: testJSON(skipOne), bench: benchText, lint: lintOK}, "fail", "scenario skipped: Revocation disables dependent access", "not_run"},
		{"lint failed", files{tests: testJSON(allPass), bench: benchText, lint: lintOK + `{"check":"secretscan","status":"fail","detail":"1 finding"}` + "\n"}, "fail", "check failed: secretscan", "not_run"},
		{"postgres verified", files{tests: testJSON(allPass), bench: benchText, lint: lintOK, pg: pgPass}, "pass", "passed offline", "verified"},
		{"postgres skipped", files{tests: testJSON(allPass), bench: benchText, lint: lintOK, pg: pgSkip}, "pass", "PostgreSQL store was not exercised", "not_run"},
		{"postgres failed", files{tests: testJSON(allPass), bench: benchText, lint: lintOK, pg: pgFail}, "fail", "PostgreSQL store tests failed", "failed"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			v, _, md := build(t, c.f)
			if v.Overall != c.overall || !strings.Contains(v.OverallReason, c.reason) {
				t.Fatalf("overall = %s (%s), want %s containing %q", v.Overall, v.OverallReason, c.overall, c.reason)
			}
			if v.Postgres.Status != c.pgStatus {
				t.Fatalf("postgres status = %s, want %s", v.Postgres.Status, c.pgStatus)
			}
			if !strings.Contains(md, "**Overall: "+c.overall+".**") {
				t.Error("markdown verdict differs from the JSON verdict")
			}
			if c.pgStatus == "verified" && strings.Contains(v.OverallReason, "not exercised") {
				t.Error("a verified PostgreSQL run is reported as not exercised")
			}
		})
	}
	// A failed scenario also counts its failed subtest.
	v, _, _ := build(t, files{tests: testJSON(failOne), bench: benchText, lint: lintOK})
	for _, s := range v.Scenarios {
		if s.Test == "TestScenario_ExpiredTokenBlocksCalls" && (s.Status != "fail" || s.Subtests != 3 || s.SubtestsFailed != 1) {
			t.Errorf("failed scenario = %+v", s)
		}
	}
	if v.Tests.Failed != 2 || len(v.Tests.FailedTests) != 2 {
		t.Errorf("failed tests = %v", v.Tests.FailedTests)
	}
}

func TestReportInputErrors(t *testing.T) {
	dir := t.TempDir()
	for _, in := range []Inputs{
		{OutDir: dir, TestJSON: filepath.Join(dir, "absent.json")},
		{OutDir: dir, BenchText: filepath.Join(dir, "absent.txt")},
		{OutDir: dir, LintJSON: filepath.Join(dir, "absent.jsonl")},
		{OutDir: dir, PostgresTestJSON: filepath.Join(dir, "absent.json")},
	} {
		_, err := Build(context.Background(), in)
		if !contract.IsCode(err, contract.CodeInvalidInput) {
			t.Errorf("missing input file: %v", err)
		}
		if err != nil && strings.Contains(err.Error(), dir) {
			t.Errorf("error exposes a filesystem path: %v", err)
		}
	}
}

// Every scenario in plan.md maps to a test that exists under that exact name.
func TestRequiredScenariosExist(t *testing.T) {
	root := filepath.Join("..", "..")
	var src strings.Builder
	for _, dir := range []string{"gateway", filepath.Join("internal", "secretscan")} {
		entries, err := os.ReadDir(filepath.Join(root, dir))
		if err != nil {
			t.Fatal(err)
		}
		for _, e := range entries {
			if strings.HasSuffix(e.Name(), "_test.go") {
				b, _ := os.ReadFile(filepath.Join(root, dir, e.Name()))
				src.Write(b)
			}
		}
	}
	plan, err := os.ReadFile(filepath.Join(root, "plan.md"))
	if err != nil {
		t.Fatal(err)
	}
	for _, rs := range RequiredScenarios {
		if !strings.Contains(src.String(), "func "+rs.Test+"(t *testing.T)") {
			t.Errorf("no test named %s", rs.Test)
		}
	}
	for _, want := range []string{"Invalid OAuth state rejected", "Expired token blocks calls", "Tokens never appear in logs or Git", "Sandbox token cannot authenticate live requests", "Revocation disables dependent access"} {
		if !strings.Contains(string(plan), want) {
			t.Errorf("plan.md no longer lists the scenario %q", want)
		}
		found := false
		for _, rs := range RequiredScenarios {
			if rs.Requirement == want {
				found = true
			}
		}
		if !found {
			t.Errorf("scenario %q from plan.md has no entry in RequiredScenarios", want)
		}
	}
}

func TestMarkdownCells(t *testing.T) {
	if got := cell("a|b\nc"); got != `a\|b c` {
		t.Fatalf("cell = %q", got)
	}
}
