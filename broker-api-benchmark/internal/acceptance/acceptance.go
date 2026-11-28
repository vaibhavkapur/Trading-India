// Package acceptance holds the executable form of the project's required
// scenarios. The same checks run in the test suite and behind
// "brokerbench verify", which writes them out as the validation report.
package acceptance

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/app"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/config"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Check statuses.
const (
	StatusPass   = "pass"
	StatusFail   = "fail"
	StatusNotRun = "not_run"
)

// File names of the validation report.
const (
	ReportJSON = "validation-report.json"
	ReportMD   = "validation-report.md"
)

// KV is one piece of evidence.
type KV struct {
	Key   string `json:"key"`
	Value string `json:"value"`
}

// Check is the outcome of one requirement.
type Check struct {
	ID          string `json:"id"`
	Requirement string `json:"requirement"`
	// Environment is "simulated", "loopback" or "static".
	Environment string `json:"environment"`
	Status      string `json:"status"`
	// Detail explains a failure or why the check did not run.
	Detail   string `json:"detail,omitempty"`
	Evidence []KV   `json:"evidence"`
}

// LiveStatus records what was done against real brokers.
type LiveStatus struct {
	Status string `json:"status"`
	Reason string `json:"reason"`
}

// Report is the validation report (schema validation_report/v1). It holds
// only check outcomes derived from synthetic runs.
type Report struct {
	SchemaVersion   string          `json:"schema_version"`
	Tool            domain.ToolInfo `json:"tool"`
	DocsCheckedOn   string          `json:"docs_checked_on"`
	LiveBrokerTests LiveStatus      `json:"live_broker_tests"`
	Checks          []Check         `json:"checks"`
}

// Options configures Run.
type Options struct {
	// FixturesDir is the fixtures directory of the repository.
	FixturesDir string
	// Loopback also runs the real-socket checks, which take real time.
	Loopback bool
}

type evidence struct{ kv []KV }

func (e *evidence) add(key string, format string, args ...any) {
	e.kv = append(e.kv, KV{Key: key, Value: fmt.Sprintf(format, args...)})
}

type runner struct {
	ctx      context.Context
	fixtures string
	mu       sync.Mutex
	cache    map[string]*app.Outcome
}

// fixtureEnv pins fixture mode whatever the caller's environment says, so
// verification can never reach a real host.
func fixtureEnv(string) string { return "" }

func (r *runner) configPath(name string) string {
	return filepath.Join(r.fixtures, "runs", name+".json")
}

// fresh executes a run configuration without storing it.
func (r *runner) fresh(name string) (*app.Outcome, error) {
	out, err := app.Run(r.ctx, app.Options{ConfigPath: r.configPath(name), Getenv: fixtureEnv})
	if err != nil {
		return nil, fmt.Errorf("run %s: %w", name, err)
	}
	if !out.Summary.Metadata.Complete {
		return nil, fmt.Errorf("run %s did not complete", name)
	}
	return out, nil
}

// run executes a run configuration once and reuses the outcome.
func (r *runner) run(name string) (*app.Outcome, error) {
	r.mu.Lock()
	out, ok := r.cache[name]
	r.mu.Unlock()
	if ok {
		return out, nil
	}
	out, err := r.fresh(name)
	if err != nil {
		return nil, err
	}
	r.mu.Lock()
	r.cache[name] = out
	r.mu.Unlock()
	return out, nil
}

// resolve loads a run configuration, lets mutate change it and validates it.
func (r *runner) resolve(name, tradingMode string, mutate func(*config.Config)) error {
	c, err := config.Read(r.configPath(name))
	if err != nil {
		return err
	}
	mutate(&c)
	_, err = config.Resolve(c, filepath.Dir(r.configPath(name)), tradingMode)
	return err
}

func wantCode(e *evidence, what string, err error, want domain.ErrorCode) error {
	if got := domain.CodeOf(err); got != want {
		return fmt.Errorf("%s: got %v, want error code %s", what, err, want)
	}
	e.add(what, "rejected with %s", want)
	return nil
}

type spec struct {
	id, requirement, environment string
	fn                           func(*runner, *evidence) error
}

func specs() []spec {
	return []spec{
		{"delay-100ms-detected", "A synthetic 100 ms delay is detected within tolerance.", "simulated", checkDelay},
		{"throttle-within-budget", "Throttling never exceeds the configured limits.", "simulated", checkThrottle},
		{"missing-timestamp-not-fabricated", "A missing source timestamp is not fabricated.", "simulated", checkMissingTs},
		{"rate-limit-and-auth-classified-separately", "HTTP 429 and authentication errors are classified separately.", "simulated", checkClassification},
		{"equivalent-endpoints-and-sample-sizes", "The report compares equivalent endpoints and records sample sizes.", "simulated", checkEquivalence},
		{"stream-recovery-measured", "Controlled websocket reconnects and failure recovery are measured.", "simulated", checkStreamRecovery},
		{"rerun-is-byte-identical", "A simulated run is deterministic: a rerun yields identical bytes.", "simulated", checkDeterminism},
		{"stored-summary-is-redacted", "Stored summaries contain no credential, header or response body.", "simulated", checkRedaction},
		{"invalid-inputs-rejected", "Invalid, stale, missing and unsupported inputs are rejected with stable error codes.", "static", checkInvalidInputs},
		{"live-access-fails-closed", "Live access and writes are refused unless every gate is open.", "static", checkFailClosed},
		{"loopback-delay-100ms-within-tolerance", "Over real TLS sockets on 127.0.0.1 a 100 ms delay is detected within tolerance and connection phases are measured.", "loopback", checkLoopback},
	}
}

// Run executes every check. A check never panics the report: a failure is
// recorded with its reason.
func Run(ctx context.Context, o Options) Report {
	rep := Report{
		SchemaVersion: domain.SchemaValidationReport, Tool: app.ToolInfo(), DocsCheckedOn: brokers.DocsCheckedOn,
		LiveBrokerTests: LiveStatus{
			Status: "not_performed",
			Reason: "No request was sent to any broker. Every check ran against the synthetic mock. " +
				"Live behaviour of all four brokers is unverified.",
		},
	}
	r := &runner{ctx: ctx, fixtures: o.FixturesDir, cache: map[string]*app.Outcome{}}
	for _, s := range specs() {
		c := Check{ID: s.id, Requirement: s.requirement, Environment: s.environment, Evidence: []KV{}}
		if s.environment == "loopback" && !o.Loopback {
			c.Status, c.Detail = StatusNotRun, "real-socket checks were not requested (--loopback)"
			rep.Checks = append(rep.Checks, c)
			continue
		}
		var e evidence
		if err := s.fn(r, &e); err != nil {
			c.Status, c.Detail = StatusFail, err.Error()
		} else {
			c.Status = StatusPass
		}
		if e.kv != nil {
			c.Evidence = e.kv
		}
		rep.Checks = append(rep.Checks, c)
	}
	return rep
}

// Markdown renders the validation report.
func Markdown(r Report) string {
	var w strings.Builder
	w.WriteString("# Validation report\n\n")
	fmt.Fprintf(&w, "Tool: %s %s (%s, %s/%s). Broker documentation last checked: %s.\n\n",
		r.Tool.Name, r.Tool.Version, r.Tool.GoVersion, r.Tool.GOOS, r.Tool.GOARCH, r.DocsCheckedOn)
	fmt.Fprintf(&w, "**Live broker tests: %s.** %s\n\n", r.LiveBrokerTests.Status, r.LiveBrokerTests.Reason)
	w.WriteString("| Check | Environment | Status | Requirement |\n| --- | --- | --- | --- |\n")
	for _, c := range r.Checks {
		fmt.Fprintf(&w, "| `%s` | %s | %s | %s |\n", c.ID, c.Environment, c.Status, c.Requirement)
	}
	w.WriteString("\n")
	for _, c := range r.Checks {
		fmt.Fprintf(&w, "## `%s`: %s\n\n", c.ID, c.Status)
		if c.Detail != "" {
			w.WriteString(c.Detail + "\n\n")
		}
		for _, kv := range c.Evidence {
			fmt.Fprintf(&w, "- %s: %s\n", kv.Key, kv.Value)
		}
		if len(c.Evidence) > 0 {
			w.WriteString("\n")
		}
	}
	return w.String()
}

// Write stores the validation report as JSON and Markdown.
func Write(dir string, r Report) error {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return domain.E(domain.CodeSourceUnavailable, "%v", err)
	}
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetIndent("", "  ")
	enc.SetEscapeHTML(false)
	if err := enc.Encode(r); err != nil {
		return domain.E(domain.CodeInternal, "%v", err)
	}
	for name, data := range map[string][]byte{ReportJSON: buf.Bytes(), ReportMD: []byte(Markdown(r))} {
		if err := os.WriteFile(filepath.Join(dir, name), data, 0o644); err != nil {
			return domain.E(domain.CodeSourceUnavailable, "%v", err)
		}
	}
	return nil
}
