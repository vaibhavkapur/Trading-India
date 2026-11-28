// Package app wires a run together: configuration, clock, environment,
// engine, report and store.
package app

import (
	"context"
	"log/slog"
	"runtime"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/fixture"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/live"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/config"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/engine"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/obs"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/report"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/store"
)

// Name and Version identify the tool in run metadata.
const (
	Name    = "brokerbench"
	Version = "0.1.0"
)

// Options configures Run.
type Options struct {
	ConfigPath string
	// OutDir is the directory under which the run is stored. Empty means the
	// run is not stored.
	OutDir    string
	Overwrite bool
	// Getenv reads the environment (os.Getenv in production).
	Getenv func(string) string
	// Log receives structured logs; nil discards them.
	Log *slog.Logger
	// MetricsAddr, when set, serves /metrics and /healthz during the run.
	MetricsAddr string
}

// Outcome is what a run produced.
type Outcome struct {
	Summary report.Summary
	// Dir is where the run was stored, or "".
	Dir string
	// Metrics is the Prometheus text snapshot taken at the end of the run.
	Metrics []byte
	// Audit is the mock brokers' own record of what they received. It is
	// set for fixture runs and is the independent check on the client's
	// rate limiting.
	Audit map[domain.BrokerID]fixture.Audit
}

// ToolInfo describes this build.
func ToolInfo() domain.ToolInfo {
	return domain.ToolInfo{
		Name: Name, Version: Version, GoVersion: runtime.Version(),
		GOOS: runtime.GOOS, GOARCH: runtime.GOARCH, NumCPU: runtime.NumCPU(),
	}
}

const tsLayout = "2006-01-02T15:04:05.000000000Z07:00"

// Run executes the configured run. Cancelling ctx stops it early; the
// partial result is still summarised and stored, marked incomplete.
func Run(ctx context.Context, o Options) (*Outcome, error) {
	cfg, err := config.Load(o.ConfigPath, o.Getenv(config.EnvTradingMode))
	if err != nil {
		return nil, err
	}
	c := cfg.Config
	log := o.Log
	if log == nil {
		log = slog.New(slog.DiscardHandler)
	}
	log = log.With("run_id", c.RunID)

	// Refuse to do the work if the result could not be stored afterwards.
	if o.OutDir != "" && !o.Overwrite && store.Exists(o.OutDir, c.RunID) {
		return nil, domain.EF(domain.CodeRunExists, "run_id", "%s/%s already exists; choose another run_id or pass --overwrite", o.OutDir, c.RunID)
	}

	var (
		clk       clock.Clock
		env       engine.Environment
		fix       *fixture.Env
		forbidden []string
		quality   domain.ClockQuality
	)
	quality.RequiredMaxOffsetNs = c.Clock.RequiredMaxOffset.D().Nanoseconds()
	zero := int64(0)

	if start, ok := cfg.FixedStart(); ok {
		clk = clock.NewVirtual(start)
		quality.MonotonicSource = "virtual"
	} else {
		clk = clock.NewReal()
		q := clock.MeasureQuality(10_000)
		quality.MonotonicSource = "go-runtime-monotonic"
		quality.MonotonicGranularityNs, quality.ReadOverheadNs = &q.GranularityNs, &q.ReadOverheadNs
	}
	start := clk.Now()
	// Effective-dated inputs are checked against the actual start.
	if err := cfg.CheckAt(start); err != nil {
		return nil, err
	}

	switch c.Mode {
	case domain.ModeFixture:
		fix, err = fixture.NewEnv(clk, c.Fixture.Transport, *cfg.Scenario, cfg.Instrument, c.Brokers, start, c.Seed)
		if err != nil {
			return nil, err
		}
		env = fix
		for _, b := range c.Brokers {
			for _, v := range fixture.Credential(b) {
				forbidden = append(forbidden, v.Reveal())
			}
		}
		// The mock stamps its timestamps from the clock the client reads.
		quality.WallSync, quality.WallOffsetBoundNs = domain.WallSyncSameClock, &zero
	case domain.ModeLiveReadOnly:
		var ops []domain.Operation
		for _, p := range c.Plans {
			ops = append(ops, p.Endpoint)
		}
		le, err := live.New(live.Options{Brokers: c.Brokers, Operations: ops, MaxRequestsPerBroker: c.Live.MaxRequestsPerBroker, Getenv: o.Getenv})
		if err != nil {
			return nil, err
		}
		env, forbidden = le, le.Secrets()
		quality.WallSync = domain.WallSyncUnknown
		if b := c.Clock.DeclaredOffsetBound; b != nil {
			bound := b.D().Nanoseconds()
			quality.WallSync, quality.WallOffsetBoundNs = domain.WallSyncOperatorDeclared, &bound
		}
	default:
		return nil, domain.EF(domain.CodeUnsupportedCapability, "mode", "mode %q is not supported", c.Mode)
	}
	defer env.Close()
	quality.AgeComparable = quality.WallOffsetBoundNs != nil && *quality.WallOffsetBoundNs <= quality.RequiredMaxOffsetNs

	metrics := obs.NewMetrics(c.RunID, c.Mode, env.Name())
	if o.MetricsAddr != "" {
		sctx, stop := context.WithCancel(context.Background())
		defer stop()
		addr, err := metrics.Serve(sctx, o.MetricsAddr)
		if err != nil {
			return nil, err
		}
		log.Info("metrics endpoint listening", "addr", addr)
	}

	log.Info("run starting", "mode", c.Mode, "transport", env.Name(), "brokers", len(c.Brokers), "plans", len(c.Plans),
		"duration", cfg.Duration().String(), "config_sha256", cfg.SHA256)
	eng := &engine.Engine{Clock: clk, Env: env, Log: log, Observer: metrics}
	res, err := eng.Run(ctx, cfg.Spec())
	if err != nil {
		return nil, err
	}

	meta := domain.RunMetadata{
		SchemaVersion: domain.SchemaRunMetadata, RunID: c.RunID, Mode: c.Mode, Transport: env.Name(), Seed: c.Seed,
		ConfigSHA256: cfg.SHA256,
		StartedAt:    res.Epoch.UTC().Format(tsLayout), FinishedAt: res.Finished.UTC().Format(tsLayout),
		StartedAtIST:      res.Epoch.In(domain.IST).Format(tsLayout),
		InsideCashSession: domain.InsideCashSession(res.Epoch, res.Finished),
		Complete:          !res.Canceled,
		Tool:              ToolInfo(), Clock: quality, Plans: c.Plans, Instrument: cfg.Instrument,
		MaxBudgetUtilization: c.MaxBudgetUtilization,
	}
	if cfg.Scenario != nil {
		meta.ScenarioID = cfg.Scenario.ID
	}
	if res.Canceled {
		meta.IncompleteReason = "canceled before every slot was due"
	}
	for _, b := range c.Brokers {
		meta.Brokers = append(meta.Brokers, domain.BrokerRunInfo{
			Broker: b, Host: env.BaseURL(b), CredentialSource: env.CredentialSource(), SessionID: cfg.SessionID(b),
		})
	}

	out := &Outcome{Summary: report.Build(meta, res)}
	if out.Metrics, err = metrics.Text(); err != nil {
		return nil, domain.E(domain.CodeInternal, "export metrics: %v", err)
	}
	if fix != nil {
		out.Audit = map[domain.BrokerID]fixture.Audit{}
		for _, b := range c.Brokers {
			out.Audit[b] = fix.Mock(b).Audit()
		}
	}
	if o.OutDir != "" {
		out.Dir, err = store.Save(o.OutDir, store.Files{Summary: out.Summary, Metrics: out.Metrics, Forbidden: forbidden}, o.Overwrite)
		if err != nil {
			return nil, err
		}
	}
	log.Info("run finished", "complete", meta.Complete, "virtual", clk.IsVirtual(),
		"elapsed", res.Finished.Sub(res.Epoch).Round(time.Millisecond).String(), "stored", out.Dir)
	return out, nil
}
