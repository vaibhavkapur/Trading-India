package config_test

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/config"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

const runs = "../../fixtures/runs"

func read(t *testing.T, name string) config.Config {
	t.Helper()
	c, err := config.Read(filepath.Join(runs, name+".json"))
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func dur(d time.Duration) domain.Duration { return domain.Duration(d) }

func TestEveryShippedConfigurationLoads(t *testing.T) {
	files, err := filepath.Glob(filepath.Join(runs, "*.json"))
	if err != nil || len(files) < 7 {
		t.Fatalf("run configurations: %v, %v", files, err)
	}
	for _, f := range files {
		r, err := config.Load(f, "")
		if err != nil {
			t.Errorf("%s: %v", f, err)
			continue
		}
		if r.Config.Mode != domain.ModeFixture || !r.Instrument.Synthetic || r.Scenario == nil || len(r.SHA256) != 64 {
			t.Errorf("%s: resolved %+v", f, r.Config)
		}
		if want := strings.TrimSuffix(filepath.Base(f), ".json"); r.Config.RunID != want {
			t.Errorf("%s: run_id %q does not match the file name", f, r.Config.RunID)
		}
	}
}

func TestDefaultsOrderAndDigest(t *testing.T) {
	c := read(t, "baseline")
	c.AuthHaltAfter, c.MaxBudgetUtilization, c.Clock.RequiredMaxOffset = 0, 0, 0
	c.Brokers = []domain.BrokerID{domain.Zerodha, domain.Dhan, domain.Upstox, domain.Groww}
	a, err := config.Resolve(c, runs, "fixture")
	if err != nil {
		t.Fatal(err)
	}
	if a.Config.AuthHaltAfter != config.DefaultAuthHaltAfter || a.Config.MaxBudgetUtilization != config.DefaultMaxBudgetUtilization ||
		a.Config.Clock.RequiredMaxOffset.D() != config.DefaultRequiredMaxOffset {
		t.Fatalf("defaults not applied: %+v", a.Config)
	}
	if got := a.Config.Brokers; got[0] != domain.Dhan || got[3] != domain.Zerodha {
		t.Fatalf("brokers not in canonical order: %v", got)
	}
	if a.Duration() != 44*time.Minute+12500*time.Millisecond {
		t.Fatalf("duration %s", a.Duration())
	}
	if start, ok := a.FixedStart(); !ok || start.Format(time.RFC3339) != "2026-11-27T04:45:00Z" {
		t.Fatalf("fixed start %v %v", start, ok)
	}
	// The digest covers the resolved inputs: the same run gives the same
	// digest however it was written, and any change gives another.
	b, _ := config.Load(filepath.Join(runs, "baseline.json"), "")
	if a.SHA256 != b.SHA256 {
		t.Fatal("equivalent configurations have different digests")
	}
	c.Seed++
	d, err := config.Resolve(c, runs, "")
	if err != nil || d.SHA256 == a.SHA256 {
		t.Fatalf("a different seed must change the digest: %v", err)
	}
	other, _ := config.Load(filepath.Join(runs, "delay-100ms.json"), "")
	if other.SHA256 == a.SHA256 {
		t.Fatal("a different scenario must change the digest")
	}
}

func TestRejections(t *testing.T) {
	cases := []struct {
		name   string
		mode   string
		mutate func(*config.Config)
		want   domain.ErrorCode
		field  string
	}{
		{"schema", "", func(c *config.Config) { c.SchemaVersion = "run_config/v2" }, domain.CodeUnsupportedSchema, "schema_version"},
		{"run id", "", func(c *config.Config) { c.RunID = "../x" }, domain.CodeInvalidInput, "run_id"},
		{"unknown mode", "", func(c *config.Config) { c.Mode = "live" }, domain.CodeInvalidInput, "mode"},
		{"paper mode", "", func(c *config.Config) { c.Mode = domain.ModePaper }, domain.CodeUnsupportedCapability, "mode"},
		{"sandbox mode", "", func(c *config.Config) { c.Mode = domain.ModeSandbox }, domain.CodeUnsupportedCapability, "mode"},
		{"environment asks for live", "live_read_only", func(*config.Config) {}, domain.CodePermissionDenied, "mode"},
		{"live config in fixture environment", "", func(c *config.Config) {
			c.Mode, c.Fixture, c.Live = domain.ModeLiveReadOnly, nil, &config.Live{MaxRequestsPerBroker: 10000}
		}, domain.CodePermissionDenied, "mode"},
		{"live without a cap", "live_read_only", func(c *config.Config) { c.Mode, c.Fixture = domain.ModeLiveReadOnly, nil }, domain.CodeInvalidInput, "live.max_requests_per_broker"},
		{"live with fixture block", "live_read_only", func(c *config.Config) { c.Mode = domain.ModeLiveReadOnly }, domain.CodeInvalidInput, "fixture"},
		{"fixture with live block", "", func(c *config.Config) { c.Live = &config.Live{MaxRequestsPerBroker: 1} }, domain.CodeInvalidInput, "live"},
		{"no fixture block", "", func(c *config.Config) { c.Fixture = nil }, domain.CodeInvalidInput, "fixture"},
		{"no brokers", "", func(c *config.Config) { c.Brokers = nil }, domain.CodeInvalidInput, "brokers"},
		{"unknown broker", "", func(c *config.Config) { c.Brokers = append(c.Brokers, "nse") }, domain.CodeInvalidInput, "brokers"},
		{"duplicate broker", "", func(c *config.Config) { c.Brokers = append(c.Brokers, domain.Dhan) }, domain.CodeInvalidInput, "brokers"},
		{"negative halt", "", func(c *config.Config) { c.AuthHaltAfter = -1 }, domain.CodeInvalidInput, "auth_halt_after"},
		{"utilization above 1", "", func(c *config.Config) { c.MaxBudgetUtilization = 1.5 }, domain.CodeInvalidInput, "max_budget_utilization"},
		{"negative clock bound", "", func(c *config.Config) { d := dur(-time.Millisecond); c.Clock.DeclaredOffsetBound = &d }, domain.CodeInvalidInput, "clock.declared_offset_bound"},
		{"no plans", "", func(c *config.Config) { c.Plans = nil }, domain.CodeInvalidInput, "plans"},
		{"duplicate plan", "", func(c *config.Config) { c.Plans = append(c.Plans, c.Plans[0]) }, domain.CodeInvalidInput, "plans"},
		{"zero window", "", func(c *config.Config) { c.Plans[0].Window.Duration = 0 }, domain.CodeInvalidInput, "plan[rest-full].window.duration"},
		{"stagger too wide", "", func(c *config.Config) { c.Stagger = dur(time.Second) }, domain.CodeInvalidInput, "stagger"},
		{"no instrument master", "", func(c *config.Config) { c.InstrumentMasterFile = "" }, domain.CodeSourceUnavailable, "instrument_master_file"},
		{"unreadable instrument master", "", func(c *config.Config) { c.InstrumentMasterFile = "absent.json" }, domain.CodeSourceUnavailable, "instrument_master_file"},
		{"unknown instrument", "", func(c *config.Config) { c.InstrumentID = "SYN-NSE-EQ-9999" }, domain.CodeInvalidInput, "instrument_id"},
		{"instrument a broker does not list", "", func(c *config.Config) { c.InstrumentID = "SYN-NSE-EQ-0002" }, domain.CodeMissingCapability, ""},
		{"expired instrument record", "", func(c *config.Config) {
			c.InstrumentID, c.Brokers = "SYN-NSE-EQ-0002", []domain.BrokerID{domain.Zerodha}
		}, domain.CodeStaleInput, ""},
		{"no sessions", "", func(c *config.Config) { c.AuthSessionsFile = "" }, domain.CodeSourceUnavailable, "auth_sessions_file"},
		{"session without read scope", "", func(c *config.Config) { c.AuthSessionsFile = "../contracts/auth-sessions-no-scope.json" }, domain.CodePermissionDenied, ""},
		{"session expired before the run", "", func(c *config.Config) { c.Fixture.StartAt = "2036-06-01T04:45:00Z" }, domain.CodeStaleInput, ""},
		{"run before the instrument record", "", func(c *config.Config) { c.Fixture.StartAt = "2025-06-02T04:45:00Z" }, domain.CodeStaleInput, ""},
		{"unknown transport", "", func(c *config.Config) { c.Fixture.Transport = "replay" }, domain.CodeInvalidInput, "fixture.transport"},
		{"simulated without start", "", func(c *config.Config) { c.Fixture.StartAt = "" }, domain.CodeInvalidInput, "fixture.start_at"},
		{"loopback with start", "", func(c *config.Config) { c.Fixture.Transport = "loopback" }, domain.CodeInvalidInput, "fixture.start_at"},
		{"no scenario", "", func(c *config.Config) { c.Fixture.ScenarioFile = "" }, domain.CodeSourceUnavailable, "fixture.scenario_file"},
		{"unreadable scenario", "", func(c *config.Config) { c.Fixture.ScenarioFile = "absent.json" }, domain.CodeSourceUnavailable, ""},
		{"schedule beyond the enforced budget", "", func(c *config.Config) {
			c.Plans[0].Rate = domain.Rate{MaxRequests: 1, Per: dur(1500 * time.Millisecond)}
			c.Stagger = dur(50 * time.Millisecond)
		}, domain.CodeRateBudgetExceeded, "plans"},
	}
	for _, tc := range cases {
		c := read(t, "baseline")
		tc.mutate(&c)
		_, err := config.Resolve(c, runs, tc.mode)
		de, ok := err.(*domain.Error)
		if !ok || de.Code != tc.want || (tc.field != "" && de.Field != tc.field) {
			t.Errorf("%s: got %v, want %s on %q", tc.name, err, tc.want, tc.field)
		}
	}
}

// A live configuration that passes every static check still names only
// verified REST reads; nothing here opens a connection.
func TestLiveConfigurationChecks(t *testing.T) {
	live := func(mutate func(*config.Config)) error {
		c := read(t, "baseline")
		c.Mode, c.Fixture, c.Live = domain.ModeLiveReadOnly, nil, &config.Live{MaxRequestsPerBroker: 2000}
		c.Brokers = []domain.BrokerID{domain.Groww, domain.Upstox, domain.Zerodha}
		c.Plans = c.Plans[:2]
		mutate(&c)
		_, err := config.Resolve(c, runs, "live_read_only")
		return err
	}
	// The fixture master is synthetic, which is fine for validation: the
	// benchmark never claims the identifiers exist at a broker.
	if err := live(func(*config.Config) {}); err != nil {
		t.Fatalf("verified REST reads within the cap: %v", err)
	}
	if err := live(func(c *config.Config) { c.Brokers = append(c.Brokers, domain.Dhan) }); domain.CodeOf(err) != domain.CodeUnverifiedCapability {
		t.Fatalf("unverified broker: %v", err)
	}
	if err := live(func(c *config.Config) { c.Plans = read(t, "baseline").Plans }); domain.CodeOf(err) != domain.CodeUnsupportedCapability {
		t.Fatalf("live stream: %v", err)
	}
	if err := live(func(c *config.Config) { c.Live.MaxRequestsPerBroker = 100 }); domain.CodeOf(err) != domain.CodeRateBudgetExceeded {
		t.Fatalf("plans beyond the request cap: %v", err)
	}
}

func TestFilesAreReadStrictly(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join(runs, "faults.json"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	write := func(body string) string {
		p := filepath.Join(dir, "c.json")
		if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	for name, body := range map[string]string{
		"unknown field":   strings.Replace(string(raw), `"seed"`, `"place_orders": true, "seed"`, 1),
		"trailing data":   string(raw) + "{}",
		"wrong type":      strings.Replace(string(raw), `"seed": 20261127`, `"seed": "x"`, 1),
		"bad duration":    strings.Replace(string(raw), `"stagger": "100ms"`, `"stagger": "fast"`, 1),
		"numeric seconds": strings.Replace(string(raw), `"stagger": "100ms"`, `"stagger": 100`, 1),
	} {
		if _, err := config.Read(write(body)); domain.CodeOf(err) != domain.CodeInvalidInput {
			t.Errorf("%s: got %v, want INVALID_INPUT", name, err)
		}
	}
	if _, err := config.Read(filepath.Join(dir, "absent.json")); domain.CodeOf(err) != domain.CodeSourceUnavailable {
		t.Errorf("missing file: %v", err)
	}
}
