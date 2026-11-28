// Package report assembles the validation report that `make report` exports:
// the result of each required scenario, test totals, lint and scan results,
// benchmark numbers with their workload and environment, the demo transcript,
// and the assumptions and unverified items that qualify all of it.
//
// The report contains no secrets. Every value in it comes from the offline
// fixture run.
package report

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/broker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/demo"
)

// Schema versions the validation report.
const Schema = "bag.validation_report/v1"

// RequiredScenarios maps each scenario in plan.md to the test that proves it.
var RequiredScenarios = []struct{ Requirement, Test string }{
	{"Invalid OAuth state rejected", "TestScenario_InvalidOAuthStateRejected"},
	{"Expired token blocks calls", "TestScenario_ExpiredTokenBlocksCalls"},
	{"Tokens never appear in logs or Git", "TestScenario_TokensNeverAppearInLogsOrStorage"},
	{"Tokens never appear in logs or Git (repository half)", "TestScenario_RepositoryHoldsNoSecrets"},
	{"Sandbox token cannot authenticate live requests", "TestScenario_SandboxTokenCannotAuthenticateLive"},
	{"Revocation disables dependent access", "TestScenario_RevocationDisablesDependentAccess"},
}

// Scenario is the recorded result of one required scenario.
type Scenario struct {
	Requirement    string `json:"requirement"`
	Test           string `json:"test"`
	Package        string `json:"package,omitempty"`
	Status         string `json:"status"` // pass, fail or not_run
	Subtests       int    `json:"subtests"`
	SubtestsFailed int    `json:"subtests_failed"`
	// Evidence says what the result was observed against.
	Evidence string `json:"evidence"`
}

// PackageResult is the test total for one package.
type PackageResult struct {
	Package string `json:"package"`
	Status  string `json:"status"`
	Passed  int    `json:"passed"`
	Failed  int    `json:"failed"`
	Skipped int    `json:"skipped"`
}

// Tests summarises a `go test -json` run.
type Tests struct {
	Provided bool            `json:"provided"`
	Command  string          `json:"command,omitempty"`
	Passed   int             `json:"passed"`
	Failed   int             `json:"failed"`
	Skipped  int             `json:"skipped"`
	Packages []PackageResult `json:"packages"`
	// SkippedTests names every skipped test, so a skip cannot pass unnoticed.
	SkippedTests []string `json:"skipped_tests"`
	FailedTests  []string `json:"failed_tests"`
}

// Benchmark is one benchmark result.
type Benchmark struct {
	Name        string  `json:"name"`
	Package     string  `json:"package"`
	Iterations  int64   `json:"iterations"`
	NsPerOp     float64 `json:"ns_per_op"`
	BytesPerOp  *int64  `json:"bytes_per_op"`
	AllocsPerOp *int64  `json:"allocs_per_op"`
}

// Performance is the benchmark evidence with what is needed to read it.
type Performance struct {
	Provided    bool        `json:"provided"`
	Command     string      `json:"command,omitempty"`
	Workload    string      `json:"workload"`
	Seed        string      `json:"seed"`
	Baseline    string      `json:"baseline"`
	Units       string      `json:"units"`
	Environment Environment `json:"environment"`
	Caveat      string      `json:"caveat"`
	Results     []Benchmark `json:"results"`
}

// Environment describes where the numbers were measured.
type Environment struct {
	GoVersion string `json:"go_version"`
	GOOS      string `json:"goos"`
	GOARCH    string `json:"goarch"`
	CPU       string `json:"cpu,omitempty"`
	NumCPU    int    `json:"num_cpu"`
}

// Check is one lint or scan result.
type Check struct {
	Check  string `json:"check"`
	Status string `json:"status"` // pass, fail or skipped
	Detail string `json:"detail,omitempty"`
}

// PostgresStore records whether the optional PostgreSQL metadata store was
// exercised in this run. Its tests need a real server, so they are opt-in and
// separate from the offline suite.
type PostgresStore struct {
	// Status is "verified" (tests ran and passed against a real server),
	// "failed", or "not_run" (no results supplied, or the tests skipped).
	Status  string `json:"status"`
	Command string `json:"command,omitempty"`
	Passed  int    `json:"passed"`
	Failed  int    `json:"failed"`
	Skipped int    `json:"skipped"`
	Detail  string `json:"detail"`
}

// Validation is the exported report.
type Validation struct {
	SchemaVersion string        `json:"schema_version"`
	Project       string        `json:"project"`
	GeneratedAt   time.Time     `json:"generated_at"`
	Overall       string        `json:"overall"` // pass, fail or incomplete
	OverallReason string        `json:"overall_reason"`
	DocsCheckedOn string        `json:"broker_docs_checked_on"`
	Scenarios     []Scenario    `json:"required_scenarios"`
	Tests         Tests         `json:"tests"`
	Checks        []Check       `json:"lint_and_scans"`
	Performance   Performance   `json:"performance"`
	Postgres      PostgresStore `json:"postgres_store"`
	Demo          demo.Report   `json:"demo"`
	Assumptions   []string      `json:"assumptions"`
	Unverified    []string      `json:"unverified"`
	ScopeLimits   []string      `json:"scope_limits"`
}

// Assumptions that qualify every result. docs/assumptions.md gives the
// sources and detail.
var Assumptions = []string{
	"Broker authorization flows, token lifetimes, sandbox scope and static-IP rules are as documented by each broker on " + broker.DocsCheckedOn + ". Brokers change these; recheck before relying on them.",
	"Indian brokers do not issue fine-grained OAuth scopes. The scopes here are defined and enforced by the gateway by classifying each outbound request; they are not broker-side permissions.",
	"Where a broker's response states no expiry, the documented daily cut-off is used. A timestamp with no zone is read as IST. Every source can only shorten a token's trusted life.",
	"Dhan redirects with only its own tokenId and no caller state, so a Dhan callback is bound by the gateway's browser cookie alone.",
	"The gateway is single-user and listens on loopback. It is not designed to be exposed to a network or shared between users.",
	"Anyone who can read both the vault file and its key can read the stored tokens. The key file's protection is the operating system's file permissions.",
	"An imported token is taken on the user's word: nothing is sent to the broker at import. The first time the broker rejects it the gateway expires it. Run a capability refresh after importing to find out at once.",
	"The stack and contracts follow plan.md's recommendations, which the plan itself labels as recommendations rather than confirmed requirements.",
}

// Unverified lists what has not been checked.
var Unverified = []string{
	"No flow has been run against a live broker or a real account. Every result here comes from the offline synthetic fixture broker, which was written from the brokers' public documentation.",
	"Dhan: the documentation site could not be rendered when checked, so the consent flow was confirmed from the official DhanHQ-py client source. The field names of the /v2/profile and /v2/ip/getIP responses are unverified.",
	"Upstox and Groww: whether a static IP is required for order APIs was not confirmed from their documentation and is reported as unknown.",
	"Groww: documentation is inconsistent about MCX support; no MCX capability is asserted.",
	"Rate limits: in sandbox and live_read_only the gateway caps each broker at 3 requests per second (burst 5) across its own calls and consumers' calls. That is a conservative overall ceiling, not a model of each broker's per-endpoint limits, which were not all verified; a consumer must still respect those. The limiter is unit-tested but has never paced real broker traffic.",
	"Dependency vulnerability scanning (govulncheck) and third-party linters run only if installed; the report's checks section shows which ran. The core module has no third-party dependencies; the optional postgres module depends on pgx, which is not scanned unless govulncheck is installed.",
	"Sandbox and live_read_only modes: their host allowlists, mode separation and write blocking are tested against a stub transport. Neither mode has ever opened a real connection to a broker.",
	"Platforms: the suite, demo and report were run on one machine (the environment recorded under performance). The GitHub Actions workflow for this project has not been executed.",
	"The PostgreSQL store is verified only when its opt-in tests are run; see the PostgreSQL section of this report for whether they were in this run. Those tests use an embedded PostgreSQL 16; no other version and no managed service was tried.",
	"Browser behaviour: the redirect login was driven by tests and by curl with a cookie jar, not by a real browser against a real broker. The login cookie relies on SameSite=Lax cookies being sent on the broker's top-level redirect back to the loopback address.",
}

// ScopeLimits lists what the project deliberately does not do.
var ScopeLimits = []string{
	"No production trading. There is no live execution mode; live_read_only can never hold, grant or forward a write.",
	"No funds transfers, withdrawals or payouts. No such endpoint is classified, so any such request is denied.",
	"No automation of password, PIN, OTP or TOTP entry. Brokers' TOTP-based token endpoints are documented and deliberately not implemented.",
	"No change to broker settings. Static-IP configuration is read or attested, never written.",
	"No real holdings, account identifiers, contract notes or licensed market data in the repository; fixtures are synthetic.",
	"Public CI and the demo are offline. Any check against a real broker is opt-in, separate from CI, and not part of this report.",
}

// Inputs are the files the report is built from.
type Inputs struct {
	OutDir    string
	TestJSON  string
	BenchText string
	LintJSON  string
	// PostgresTestJSON is `go test -json` output from the postgres module,
	// when its opt-in tests were run.
	PostgresTestJSON string
}

// Result names what was written.
type Result struct {
	Files   []string
	Overall string
}

type testEvent struct {
	Action  string `json:"Action"`
	Package string `json:"Package"`
	Test    string `json:"Test"`
}

func parseTests(r io.Reader) (Tests, map[string]Scenario) {
	t := Tests{Provided: true, SkippedTests: []string{}, FailedTests: []string{}}
	pkgs := map[string]*PackageResult{}
	scen := map[string]Scenario{}
	want := map[string]bool{}
	for _, rs := range RequiredScenarios {
		want[rs.Test] = true
	}
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 1<<20), 16<<20)
	for sc.Scan() {
		var ev testEvent
		if json.Unmarshal(sc.Bytes(), &ev) != nil || ev.Package == "" {
			continue
		}
		p := pkgs[ev.Package]
		if p == nil {
			p = &PackageResult{Package: ev.Package, Status: "unknown"}
			pkgs[ev.Package] = p
		}
		if ev.Action != "pass" && ev.Action != "fail" && ev.Action != "skip" {
			continue
		}
		if ev.Test == "" {
			p.Status = ev.Action
			continue
		}
		top, _, isSub := strings.Cut(ev.Test, "/")
		if want[top] {
			s := scen[top]
			s.Package = ev.Package
			if isSub {
				s.Subtests++
				if ev.Action == "fail" {
					s.SubtestsFailed++
				}
			} else {
				s.Status = ev.Action
			}
			scen[top] = s
		}
		switch ev.Action {
		case "pass":
			p.Passed++
			t.Passed++
		case "fail":
			p.Failed++
			t.Failed++
			t.FailedTests = append(t.FailedTests, ev.Package+" "+ev.Test)
		case "skip":
			p.Skipped++
			t.Skipped++
			t.SkippedTests = append(t.SkippedTests, ev.Package+" "+ev.Test)
		}
	}
	for _, p := range pkgs {
		if p.Status == "skip" {
			p.Status = "no test files"
		}
		t.Packages = append(t.Packages, *p)
	}
	sort.Slice(t.Packages, func(i, j int) bool { return t.Packages[i].Package < t.Packages[j].Package })
	sort.Strings(t.SkippedTests)
	sort.Strings(t.FailedTests)
	return t, scen
}

var benchRE = regexp.MustCompile(`^(Benchmark\S+?)(?:-\d+)?\s+(\d+)\s+([\d.]+) ns/op(?:\s+(\d+) B/op)?(?:\s+(\d+) allocs/op)?`)

func parseBench(r io.Reader) ([]Benchmark, string) {
	var out []Benchmark
	pkg, cpu := "", ""
	sc := bufio.NewScanner(r)
	for sc.Scan() {
		line := sc.Text()
		if v, ok := strings.CutPrefix(line, "pkg: "); ok {
			pkg = v
			continue
		}
		if v, ok := strings.CutPrefix(line, "cpu: "); ok {
			cpu = v
			continue
		}
		m := benchRE.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		b := Benchmark{Name: m[1], Package: pkg}
		b.Iterations, _ = strconv.ParseInt(m[2], 10, 64)
		b.NsPerOp, _ = strconv.ParseFloat(m[3], 64)
		if m[4] != "" {
			v, _ := strconv.ParseInt(m[4], 10, 64)
			b.BytesPerOp = &v
		}
		if m[5] != "" {
			v, _ := strconv.ParseInt(m[5], 10, 64)
			b.AllocsPerOp = &v
		}
		out = append(out, b)
	}
	return out, cpu
}

func parseChecks(r io.Reader) []Check {
	var out []Check
	sc := bufio.NewScanner(r)
	for sc.Scan() {
		var c Check
		if json.Unmarshal(sc.Bytes(), &c) == nil && c.Check != "" {
			out = append(out, c)
		}
	}
	return out
}

// Build runs the demo, reads the supplied result files and writes the report.
func Build(ctx context.Context, in Inputs) (Result, error) {
	if in.OutDir == "" {
		in.OutDir = "reports"
	}
	if err := os.MkdirAll(in.OutDir, 0o755); err != nil {
		return Result{}, contract.Errorf(contract.CodeInvalidInput, "cannot create the report directory")
	}
	v := Validation{
		SchemaVersion: Schema, Project: "broker-authentication-gateway", GeneratedAt: time.Now().UTC().Truncate(time.Second),
		DocsCheckedOn: broker.DocsCheckedOn, Assumptions: Assumptions, Unverified: Unverified, ScopeLimits: ScopeLimits,
		Checks: []Check{},
		Tests:  Tests{Packages: []PackageResult{}, SkippedTests: []string{}, FailedTests: []string{}},
		Performance: Performance{
			Workload: "One fixture-mode gateway with one account, one active token and one handle, on the file store and the encrypted file vault, against the in-memory synthetic broker. AccessDecision is one permitted decision (handle lookup, consumer and mode match, token status and expiry, host allowlist, endpoint classification, scope check, vault decryption of the credential); nothing is sent. AccessDenied is a request outside the handle's scopes, refused before decryption and audited. ConsumerRoundTrip adds request signing and the in-memory broker's response. LoginRoundTrip is a whole redirect login (start, consent, callback, token exchange, fsynced vault and metadata writes); each iteration adds one superseded token record to the state file. VaultGet opens and VaultPut seals one 39-byte payload with AES-256-GCM in a vault holding 8 records; Put includes the atomic, fsynced rewrite of the vault file.",
			Seed:     "Fixture data seed bag-fixture-seed-20261128; fixed fixture clock starting 2026-11-30T04:00:00Z.",
			Baseline: "None. This is the first measurement; there is no earlier version to compare against and no target was set in plan.md.",
			Units:    "ns_per_op is wall-clock nanoseconds per operation; bytes_per_op and allocs_per_op are heap bytes and allocations per operation, as reported by `go test -bench -benchmem`.",
			Environment: Environment{
				GoVersion: runtime.Version(), GOOS: runtime.GOOS, GOARCH: runtime.GOARCH, NumCPU: runtime.NumCPU(),
			},
			Caveat:  "Single short run on a developer machine with an in-memory broker. The numbers show the gateway's own overhead only; real broker latency is network-bound and far larger. Do not read them as throughput claims.",
			Results: []Benchmark{},
		},
	}

	var transcript bytes.Buffer
	rep, err := demo.Run(ctx, &transcript)
	if err != nil {
		return Result{}, fmt.Errorf("demo: %w", err)
	}
	v.Demo = rep

	scen := map[string]Scenario{}
	if in.TestJSON != "" {
		f, err := os.Open(in.TestJSON)
		if err != nil {
			return Result{}, contract.Errorf(contract.CodeInvalidInput, "cannot read the test results file")
		}
		v.Tests, scen = parseTests(f)
		f.Close()
		v.Tests.Command = "go test -race -count=1 -json ./..."
	}
	for _, rs := range RequiredScenarios {
		s := scen[rs.Test]
		s.Requirement, s.Test = rs.Requirement, rs.Test
		if s.Status == "" {
			s.Status = "not_run"
		}
		s.Evidence = "Automated assertion against the offline synthetic fixture broker. Not verified against a live broker."
		if rs.Test == "TestScenario_RepositoryHoldsNoSecrets" {
			s.Evidence = "Automated secret scan of every file in the project directory."
		}
		v.Scenarios = append(v.Scenarios, s)
	}
	if in.BenchText != "" {
		f, err := os.Open(in.BenchText)
		if err != nil {
			return Result{}, contract.Errorf(contract.CodeInvalidInput, "cannot read the benchmark results file")
		}
		var cpu string
		v.Performance.Results, cpu = parseBench(f)
		f.Close()
		v.Performance.Provided = len(v.Performance.Results) > 0
		v.Performance.Environment.CPU = cpu
		v.Performance.Command = "go test -run '^$' -bench . -benchmem -benchtime 200x ./gateway/ ./internal/vault/"
		if v.Performance.Results == nil {
			v.Performance.Results = []Benchmark{}
		}
	}
	if in.LintJSON != "" {
		f, err := os.Open(in.LintJSON)
		if err != nil {
			return Result{}, contract.Errorf(contract.CodeInvalidInput, "cannot read the lint results file")
		}
		v.Checks = parseChecks(f)
		f.Close()
		if v.Checks == nil {
			v.Checks = []Check{}
		}
	}

	v.Postgres = PostgresStore{Status: "not_run", Detail: "The PostgreSQL store's tests were not run for this report. They need a real server and are opt-in: see docs/runbook.md. Treat the PostgreSQL store as unverified in this run."}
	if in.PostgresTestJSON != "" {
		f, err := os.Open(in.PostgresTestJSON)
		if err != nil {
			return Result{}, contract.Errorf(contract.CodeInvalidInput, "cannot read the PostgreSQL test results file")
		}
		pt, _ := parseTests(f)
		f.Close()
		v.Postgres.Command = "AUTHGW_TEST_EMBEDDED_POSTGRES=1 go test -count=1 -json ./... (in postgres/)"
		v.Postgres.Passed, v.Postgres.Failed, v.Postgres.Skipped = pt.Passed, pt.Failed, pt.Skipped
		switch {
		case pt.Failed > 0:
			v.Postgres.Status, v.Postgres.Detail = "failed", "PostgreSQL store tests failed: "+strings.Join(pt.FailedTests, ", ")
		case pt.Skipped > 0 || pt.Passed == 0:
			v.Postgres.Detail = "The PostgreSQL store's tests were started without a server and skipped. Treat the PostgreSQL store as unverified in this run."
		default:
			v.Postgres.Status = "verified"
			v.Postgres.Detail = "The store conformance suite, restart, concurrent migration, mode separation and an end-to-end gateway run passed against a real local PostgreSQL server. No hosted or production database was used."
		}
	}

	// Overall verdict. Anything missing makes the report incomplete rather
	// than a pass.
	var fails, gaps []string
	if !rep.Passed {
		fails = append(fails, "demo steps did not match expectations")
	}
	for _, s := range v.Scenarios {
		switch s.Status {
		case "pass":
		case "not_run":
			gaps = append(gaps, "scenario not run: "+s.Requirement)
		case "skip":
			fails = append(fails, "scenario skipped: "+s.Requirement)
		default:
			fails = append(fails, "scenario failed: "+s.Requirement)
		}
	}
	if v.Tests.Failed > 0 {
		fails = append(fails, fmt.Sprintf("%d test(s) failed", v.Tests.Failed))
	}
	for _, c := range v.Checks {
		if c.Status == "fail" {
			fails = append(fails, "check failed: "+c.Check)
		}
	}
	if v.Postgres.Status == "failed" {
		fails = append(fails, "PostgreSQL store tests failed")
	}
	if !v.Tests.Provided {
		gaps = append(gaps, "no test results supplied")
	}
	if len(v.Checks) == 0 {
		gaps = append(gaps, "no lint or scan results supplied")
	}
	if !v.Performance.Provided {
		gaps = append(gaps, "no benchmark results supplied")
	}
	switch {
	case len(fails) > 0:
		v.Overall, v.OverallReason = "fail", strings.Join(fails, "; ")
	case len(gaps) > 0:
		v.Overall, v.OverallReason = "incomplete", strings.Join(gaps, "; ")
	default:
		v.Overall = "pass"
		v.OverallReason = "All required scenarios, tests, checks that were installed, and demo steps passed offline. Skipped checks are listed; nothing was verified against a live broker."
		if v.Postgres.Status == "verified" {
			v.OverallReason += " The optional PostgreSQL store's tests also passed against a local PostgreSQL server."
		} else {
			v.OverallReason += " The optional PostgreSQL store was not exercised in this run."
		}
	}

	res := Result{Overall: v.Overall}
	write := func(name string, data []byte) error {
		p := filepath.Join(in.OutDir, name)
		res.Files = append(res.Files, p)
		return os.WriteFile(p, data, 0o644)
	}
	raw, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return res, err
	}
	if err := write("validation-report.json", append(raw, '\n')); err != nil {
		return res, err
	}
	if err := write("validation-report.md", []byte(Markdown(v))); err != nil {
		return res, err
	}
	if err := write("demo-transcript.txt", transcript.Bytes()); err != nil {
		return res, err
	}
	return res, nil
}

// Markdown renders the report for people.
func Markdown(v Validation) string {
	var b strings.Builder
	fmt.Fprintf(&b, "# Validation report: broker authentication gateway\n\n")
	fmt.Fprintf(&b, "Generated %s by `make report`. Machine-readable copy: `validation-report.json` (schema `%s`).\n\n", v.GeneratedAt.Format(time.RFC3339), v.SchemaVersion)
	fmt.Fprintf(&b, "**Overall: %s.** %s\n\n", v.Overall, v.OverallReason)
	fmt.Fprintf(&b, "Everything below was observed offline against the synthetic fixture broker. Nothing was verified against a live broker or a real account. Broker documentation was last read on %s.\n\n", v.DocsCheckedOn)

	fmt.Fprintf(&b, "## Required scenarios\n\n| Scenario | Result | Subtests | Test |\n|---|---|---|---|\n")
	for _, s := range v.Scenarios {
		sub := fmt.Sprintf("%d", s.Subtests)
		if s.SubtestsFailed > 0 {
			sub = fmt.Sprintf("%d (%d failed)", s.Subtests, s.SubtestsFailed)
		}
		fmt.Fprintf(&b, "| %s | %s | %s | `%s` |\n", s.Requirement, s.Status, sub, s.Test)
	}

	fmt.Fprintf(&b, "\n## Tests\n\n")
	if !v.Tests.Provided {
		fmt.Fprintf(&b, "No test results were supplied to this report.\n")
	} else {
		fmt.Fprintf(&b, "`%s`: %d passed, %d failed, %d skipped (counts include subtests).\n\n| Package | Result | Passed | Failed | Skipped |\n|---|---|---|---|---|\n", v.Tests.Command, v.Tests.Passed, v.Tests.Failed, v.Tests.Skipped)
		for _, p := range v.Tests.Packages {
			fmt.Fprintf(&b, "| `%s` | %s | %d | %d | %d |\n", strings.TrimPrefix(p.Package, "github.com/vaibhavkapur/trading-india/"), p.Status, p.Passed, p.Failed, p.Skipped)
		}
		if len(v.Tests.SkippedTests) > 0 {
			fmt.Fprintf(&b, "\nSkipped tests:\n\n")
			for _, s := range v.Tests.SkippedTests {
				fmt.Fprintf(&b, "- `%s`\n", s)
			}
		}
	}

	fmt.Fprintf(&b, "\n## Lint and scans\n\n")
	if len(v.Checks) == 0 {
		fmt.Fprintf(&b, "No lint results were supplied to this report.\n")
	} else {
		fmt.Fprintf(&b, "| Check | Result | Detail |\n|---|---|---|\n")
		for _, c := range v.Checks {
			fmt.Fprintf(&b, "| %s | %s | %s |\n", cell(c.Check), c.Status, cell(c.Detail))
		}
	}

	p := v.Performance
	fmt.Fprintf(&b, "\n## Performance evidence\n\n")
	if !p.Provided {
		fmt.Fprintf(&b, "No benchmark results were supplied to this report.\n")
	} else {
		fmt.Fprintf(&b, "| Benchmark | Iterations | ns/op | B/op | allocs/op |\n|---|---|---|---|---|\n")
		opt := func(v *int64) string {
			if v == nil {
				return "n/a"
			}
			return strconv.FormatInt(*v, 10)
		}
		for _, r := range p.Results {
			fmt.Fprintf(&b, "| `%s` | %d | %.0f | %s | %s |\n", r.Name, r.Iterations, r.NsPerOp, opt(r.BytesPerOp), opt(r.AllocsPerOp))
		}
		fmt.Fprintf(&b, "\n- Command: `%s`\n- Workload: %s\n- Seed: %s\n- Baseline: %s\n- Units: %s\n- Environment: %s, %s/%s, %d CPUs, %s\n- Caveat: %s\n",
			p.Command, p.Workload, p.Seed, p.Baseline, p.Units, p.Environment.GoVersion, p.Environment.GOOS, p.Environment.GOARCH, p.Environment.NumCPU, p.Environment.CPU, p.Caveat)
	}

	fmt.Fprintf(&b, "\n## PostgreSQL store (optional)\n\nStatus: **%s**. %s\n", v.Postgres.Status, v.Postgres.Detail)
	if v.Postgres.Command != "" {
		fmt.Fprintf(&b, "\n`%s`: %d passed, %d failed, %d skipped.\n", v.Postgres.Command, v.Postgres.Passed, v.Postgres.Failed, v.Postgres.Skipped)
	}

	fmt.Fprintf(&b, "\n## Demo\n\n%d steps, %d of them failure cases; all matched: %t. Full transcript: `demo-transcript.txt`.\n\n| # | Kind | Step | Observed | Match |\n|---|---|---|---|---|\n", len(v.Demo.Steps), countFailures(v.Demo.Steps), v.Demo.Passed)
	for _, s := range v.Demo.Steps {
		fmt.Fprintf(&b, "| %d | %s | %s | %s | %t |\n", s.N, s.Kind, cell(s.Title), cell(s.Observed), s.Pass)
	}
	fmt.Fprintf(&b, "\nLeak check: %d secrets searched for in %d files and %d bytes of debug logs; %d findings.\n",
		v.Demo.LeakCheck.SecretsChecked, v.Demo.LeakCheck.FilesScanned, v.Demo.LeakCheck.LogBytes, v.Demo.LeakCheck.Findings)

	list := func(title string, items []string) {
		fmt.Fprintf(&b, "\n## %s\n\n", title)
		for _, it := range items {
			fmt.Fprintf(&b, "- %s\n", it)
		}
	}
	list("Assumptions", v.Assumptions)
	list("Not verified", v.Unverified)
	list("Scope limits", v.ScopeLimits)
	return b.String()
}

// cell makes text safe for a Markdown table cell.
func cell(s string) string {
	return strings.NewReplacer("|", "\\|", "\n", " ", "\r", "").Replace(s)
}

func countFailures(steps []demo.Step) int {
	n := 0
	for _, s := range steps {
		if s.Kind == "failure" {
			n++
		}
	}
	return n
}
