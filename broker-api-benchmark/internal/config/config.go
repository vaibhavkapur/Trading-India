// Package config loads and validates a run configuration. Everything that can
// be rejected before a request is sent is rejected here, with a stable error
// code.
package config

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/fixture"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/engine"
)

// Defaults applied to omitted fields.
const (
	DefaultAuthHaltAfter        = 3
	DefaultMaxBudgetUtilization = 0.5
	DefaultRequiredMaxOffset    = 50 * time.Millisecond
)

// EnvTradingMode selects the execution mode; unset means fixture.
const EnvTradingMode = "TRADING_MODE"

// Clock holds the clock-quality requirements of a run.
type Clock struct {
	// RequiredMaxOffset is the largest offset between the local wall clock
	// and the source clocks under which ages are called comparable.
	RequiredMaxOffset domain.Duration `json:"required_max_offset,omitempty"`
	// DeclaredOffsetBound is the operator's statement of how well the local
	// clock is synchronised (for example from chrony). Omit when unknown.
	DeclaredOffsetBound *domain.Duration `json:"declared_offset_bound,omitempty"`
}

// Fixture selects the synthetic environment.
type Fixture struct {
	// Transport is "simulated" or "loopback".
	Transport    string `json:"transport"`
	ScenarioFile string `json:"scenario_file"`
	// StartAt is the virtual start time (RFC 3339) of a simulated run. It is
	// required for "simulated" and not allowed for "loopback".
	StartAt string `json:"start_at,omitempty"`
}

// Live holds the limits of a live read-only run.
type Live struct {
	// MaxRequestsPerBroker is a hard cap on requests to one broker; the run
	// aborts rather than exceed it.
	MaxRequestsPerBroker int `json:"max_requests_per_broker"`
}

// Config is the run configuration document (schema run_config/v1).
type Config struct {
	SchemaVersion        string             `json:"schema_version"`
	RunID                string             `json:"run_id"`
	Mode                 domain.Mode        `json:"mode"`
	Seed                 uint64             `json:"seed"`
	Brokers              []domain.BrokerID  `json:"brokers"`
	InstrumentID         string             `json:"instrument_id"`
	InstrumentMasterFile string             `json:"instrument_master_file"`
	AuthSessionsFile     string             `json:"auth_sessions_file"`
	Stagger              domain.Duration    `json:"stagger"`
	AuthHaltAfter        int                `json:"auth_halt_after,omitempty"`
	MaxBudgetUtilization float64            `json:"max_budget_utilization,omitempty"`
	Clock                Clock              `json:"clock"`
	Fixture              *Fixture           `json:"fixture,omitempty"`
	Live                 *Live              `json:"live,omitempty"`
	Plans                []domain.ProbePlan `json:"plans"`
}

// Resolved is a validated configuration with its inputs loaded.
type Resolved struct {
	Config     Config
	Instrument domain.InstrumentRef
	Sessions   domain.AuthSessions
	// Scenario is set for fixture runs.
	Scenario *fixture.Scenario
	// SHA256 identifies the configuration together with the inputs it
	// resolved to, so two runs with the same digest did the same thing.
	SHA256 string
}

func readStrict(path, field string, v any) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return domain.EF(domain.CodeSourceUnavailable, field, "%v", err)
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		return domain.EF(domain.CodeInvalidInput, field, "%s: %v", path, err)
	}
	if dec.More() {
		return domain.EF(domain.CodeInvalidInput, field, "%s: unexpected data after the document", path)
	}
	return nil
}

// Load reads a configuration file and everything it refers to. Relative
// paths are resolved against the directory of the configuration file.
// tradingMode is the value of TRADING_MODE ("" means fixture).
func Load(path, tradingMode string) (*Resolved, error) {
	c, err := Read(path)
	if err != nil {
		return nil, err
	}
	return Resolve(c, filepath.Dir(path), tradingMode)
}

// Read decodes a configuration file without validating it.
func Read(path string) (Config, error) {
	var c Config
	err := readStrict(path, "config", &c)
	return c, err
}

// Resolve validates c and loads its inputs relative to dir.
func Resolve(c Config, dir, tradingMode string) (*Resolved, error) {
	if c.SchemaVersion != domain.SchemaRunConfig {
		return nil, domain.EF(domain.CodeUnsupportedSchema, "schema_version", "got %q, want %q", c.SchemaVersion, domain.SchemaRunConfig)
	}
	if !domain.ValidID(c.RunID) {
		return nil, domain.EF(domain.CodeInvalidInput, "run_id", "%q is not a valid identifier", c.RunID)
	}
	if err := checkMode(c, tradingMode); err != nil {
		return nil, err
	}

	// Brokers: known, unique, in canonical order.
	if len(c.Brokers) == 0 {
		return nil, domain.EF(domain.CodeInvalidInput, "brokers", "at least one broker is required")
	}
	seen := map[domain.BrokerID]bool{}
	for _, b := range c.Brokers {
		if !b.Valid() {
			return nil, domain.EF(domain.CodeInvalidInput, "brokers", "unknown broker %q", b)
		}
		if seen[b] {
			return nil, domain.EF(domain.CodeInvalidInput, "brokers", "broker %q is listed twice", b)
		}
		seen[b] = true
	}
	c.Brokers = domain.SortBrokers(c.Brokers)

	if c.AuthHaltAfter == 0 {
		c.AuthHaltAfter = DefaultAuthHaltAfter
	}
	if c.AuthHaltAfter < 1 {
		return nil, domain.EF(domain.CodeInvalidInput, "auth_halt_after", "must be at least 1")
	}
	if c.MaxBudgetUtilization == 0 {
		c.MaxBudgetUtilization = DefaultMaxBudgetUtilization
	}
	if !(c.MaxBudgetUtilization > 0 && c.MaxBudgetUtilization <= 1) {
		return nil, domain.EF(domain.CodeInvalidInput, "max_budget_utilization", "must be in (0, 1]")
	}
	if c.Clock.RequiredMaxOffset == 0 {
		c.Clock.RequiredMaxOffset = domain.Duration(DefaultRequiredMaxOffset)
	}
	if c.Clock.RequiredMaxOffset < 0 {
		return nil, domain.EF(domain.CodeInvalidInput, "clock.required_max_offset", "must be positive")
	}
	if b := c.Clock.DeclaredOffsetBound; b != nil && *b < 0 {
		return nil, domain.EF(domain.CodeInvalidInput, "clock.declared_offset_bound", "must not be negative")
	}

	// Plans.
	if len(c.Plans) == 0 {
		return nil, domain.EF(domain.CodeInvalidInput, "plans", "at least one plan is required")
	}
	ids := map[string]bool{}
	for _, p := range c.Plans {
		if err := p.Validate(); err != nil {
			return nil, err
		}
		if ids[p.ID] {
			return nil, domain.EF(domain.CodeInvalidInput, "plans", "plan id %q is used twice", p.ID)
		}
		ids[p.ID] = true
		// All brokers of a slot must be probed close together, or the slot
		// no longer pairs observations of the same moment.
		if c.Stagger < 0 || c.Stagger.D()*time.Duration(len(c.Brokers)-1) >= p.Rate.Interval()/2 {
			return nil, domain.EF(domain.CodeInvalidInput, "stagger",
				"stagger %s across %d brokers must stay below half the %s slot interval of plan %s",
				c.Stagger.D(), len(c.Brokers), p.Rate.Interval(), p.ID)
		}
	}

	r := &Resolved{Config: c}

	// Instrument master (contract consumed from the instrument-master service).
	if c.InstrumentMasterFile == "" {
		return nil, domain.EF(domain.CodeSourceUnavailable, "instrument_master_file", "required")
	}
	var master domain.InstrumentMaster
	if err := readStrict(resolve(dir, c.InstrumentMasterFile), "instrument_master_file", &master); err != nil {
		return nil, err
	}
	if err := master.Validate(); err != nil {
		return nil, err
	}
	inst, err := master.Find(c.InstrumentID)
	if err != nil {
		return nil, err
	}
	r.Instrument = inst
	for _, b := range c.Brokers {
		keys, err := inst.KeysFor(b)
		if err != nil {
			return nil, err
		}
		a, _ := brokers.Get(b)
		for _, k := range a.Profile().InstrumentKeys {
			if keys[k] == "" {
				return nil, domain.EF(domain.CodeMissingCapability, "instrument_id", "instrument %s lacks identifier %q for broker %s", inst.InstrumentID, k, b)
			}
		}
		for _, p := range c.Plans {
			if p.Endpoint.IsStream() {
				continue
			}
			if _, err := a.Profile().Endpoint(p.Endpoint); err != nil {
				return nil, err
			}
		}
	}
	if c.Mode == domain.ModeFixture && !inst.Synthetic {
		return nil, domain.EF(domain.CodeInvalidInput, "instrument_id", "fixture runs accept synthetic instruments only; %s is not marked synthetic", inst.InstrumentID)
	}

	// Auth sessions (contract consumed from the authentication gateway).
	if c.AuthSessionsFile == "" {
		return nil, domain.EF(domain.CodeSourceUnavailable, "auth_sessions_file", "required")
	}
	if err := readStrict(resolve(dir, c.AuthSessionsFile), "auth_sessions_file", &r.Sessions); err != nil {
		return nil, err
	}
	if err := r.Sessions.Validate(); err != nil {
		return nil, err
	}

	switch c.Mode {
	case domain.ModeFixture:
		if err := r.resolveFixture(dir); err != nil {
			return nil, err
		}
	case domain.ModeLiveReadOnly:
		if err := r.checkLive(); err != nil {
			return nil, err
		}
	}

	// The schedule must fit the enforced budgets before anything is sent.
	if err := engine.Preflight(r.Spec()); err != nil {
		return nil, err
	}
	// A simulated run has a fixed start, so effective dates can be checked now.
	if start, ok := r.FixedStart(); ok {
		if err := r.CheckAt(start); err != nil {
			return nil, err
		}
	}

	digest, err := json.Marshal(struct {
		Config     Config               `json:"config"`
		Instrument domain.InstrumentRef `json:"instrument"`
		Sessions   domain.AuthSessions  `json:"sessions"`
		Scenario   *fixture.Scenario    `json:"scenario"`
	}{r.Config, r.Instrument, r.Sessions, r.Scenario})
	if err != nil {
		return nil, domain.E(domain.CodeInternal, "%v", err)
	}
	sum := sha256.Sum256(digest)
	r.SHA256 = hex.EncodeToString(sum[:])
	return r, nil
}

func resolve(dir, p string) string {
	if filepath.IsAbs(p) {
		return p
	}
	return filepath.Join(dir, p)
}

// checkMode fails closed: the configuration and TRADING_MODE must agree, so a
// live configuration never runs because of a forgotten environment, and a
// live environment never upgrades a fixture configuration.
func checkMode(c Config, tradingMode string) error {
	if tradingMode == "" {
		tradingMode = string(domain.ModeFixture)
	}
	switch c.Mode {
	case domain.ModeFixture:
		if c.Live != nil {
			return domain.EF(domain.CodeInvalidInput, "live", "not allowed in fixture mode")
		}
		if c.Fixture == nil {
			return domain.EF(domain.CodeInvalidInput, "fixture", "required in fixture mode")
		}
	case domain.ModePaper, domain.ModeSandbox:
		return domain.EF(domain.CodeUnsupportedCapability, "mode",
			"mode %q is not supported: this benchmark places no orders, and no broker market-data sandbox is implemented", c.Mode)
	case domain.ModeLiveReadOnly:
		if c.Fixture != nil {
			return domain.EF(domain.CodeInvalidInput, "fixture", "not allowed in live_read_only mode")
		}
		if c.Live == nil || c.Live.MaxRequestsPerBroker < 1 {
			return domain.EF(domain.CodeInvalidInput, "live.max_requests_per_broker", "a positive request cap is required in live_read_only mode")
		}
	default:
		return domain.EF(domain.CodeInvalidInput, "mode", "unknown mode %q", c.Mode)
	}
	if string(c.Mode) != tradingMode {
		return domain.EF(domain.CodePermissionDenied, "mode",
			"the configuration asks for mode %q but %s is %q; both must agree", c.Mode, EnvTradingMode, tradingMode)
	}
	return nil
}

func (r *Resolved) resolveFixture(dir string) error {
	f := r.Config.Fixture
	switch f.Transport {
	case fixture.TransportSimulated:
		if _, err := time.Parse(time.RFC3339, f.StartAt); err != nil {
			return domain.EF(domain.CodeInvalidInput, "fixture.start_at", "the simulated transport needs an RFC 3339 start time")
		}
	case fixture.TransportLoopback:
		if f.StartAt != "" {
			return domain.EF(domain.CodeInvalidInput, "fixture.start_at", "not allowed for the loopback transport, which runs in real time")
		}
	default:
		return domain.EF(domain.CodeInvalidInput, "fixture.transport", "unknown fixture transport %q", f.Transport)
	}
	if f.ScenarioFile == "" {
		return domain.EF(domain.CodeSourceUnavailable, "fixture.scenario_file", "required")
	}
	sc, err := fixture.LoadScenario(resolve(dir, f.ScenarioFile))
	if err != nil {
		return err
	}
	needStream := false
	for _, p := range r.Config.Plans {
		needStream = needStream || p.Endpoint.IsStream()
	}
	for _, b := range r.Config.Brokers {
		s, ok := sc.Brokers[b]
		if !ok {
			return domain.EF(domain.CodeInvalidInput, "fixture.scenario_file", "scenario %s has no script for broker %s", sc.ID, b)
		}
		if needStream && s.Stream.TickInterval == 0 {
			return domain.EF(domain.CodeMissingCapability, "fixture.scenario_file", "scenario %s scripts no tick stream for broker %s", sc.ID, b)
		}
	}
	r.Scenario = &sc
	return nil
}

// checkLive refuses anything that is not a documented, verified REST read.
func (r *Resolved) checkLive() error {
	var total int
	for _, p := range r.Config.Plans {
		for _, b := range r.Config.Brokers {
			a, _ := brokers.Get(b)
			if err := brokers.CheckLive(a.Profile(), p.Endpoint); err != nil {
				return err
			}
		}
		total += p.Slots()
	}
	if total > r.Config.Live.MaxRequestsPerBroker {
		return domain.EF(domain.CodeRateBudgetExceeded, "live.max_requests_per_broker",
			"the plans schedule %d requests per broker; the cap is %d", total, r.Config.Live.MaxRequestsPerBroker)
	}
	return nil
}

// Spec is the engine specification of the run.
func (r *Resolved) Spec() engine.Spec {
	c := r.Config
	return engine.Spec{
		RunID: c.RunID, Seed: c.Seed, Brokers: c.Brokers, Plans: c.Plans, Instrument: r.Instrument,
		Stagger: c.Stagger.D(), AuthHaltAfter: c.AuthHaltAfter, BudgetUtilization: c.MaxBudgetUtilization,
	}
}

// Duration is how long the run takes: the latest end of any plan.
func (r *Resolved) Duration() time.Duration {
	var d time.Duration
	for _, p := range r.Config.Plans {
		d = max(d, p.Phase.D()+p.Window.Warmup.D()+p.Window.Duration.D())
	}
	return d
}

// FixedStart returns the virtual start time of a simulated run.
func (r *Resolved) FixedStart() (time.Time, bool) {
	f := r.Config.Fixture
	if f == nil || f.Transport != fixture.TransportSimulated {
		return time.Time{}, false
	}
	t, err := time.Parse(time.RFC3339, f.StartAt)
	return t.UTC(), err == nil
}

// CheckAt verifies the effective-dated inputs for a run starting at start:
// the instrument record must cover the trading date and every broker must
// have a session that is valid for the whole run and grants read access.
func (r *Resolved) CheckAt(start time.Time) error {
	if err := r.Instrument.EffectiveAt(start); err != nil {
		return err
	}
	end := start.Add(r.Duration())
	for _, b := range r.Config.Brokers {
		if _, err := r.Sessions.UsableFor(b, start, end); err != nil {
			return err
		}
	}
	return nil
}

// SessionID returns the session identifier of a broker, for run metadata.
func (r *Resolved) SessionID(b domain.BrokerID) string {
	for _, s := range r.Sessions.Sessions {
		if s.Broker == b {
			return s.SessionID
		}
	}
	return ""
}
