// Command brokerbench measures read-endpoint latency, quote freshness and
// stream recovery across brokers. It runs against synthetic fixtures unless
// live read-only access is explicitly enabled.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/acceptance"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/app"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/config"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/obs"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/report"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/store"
)

const usage = `brokerbench - broker API performance benchmark (read-only)

Usage:
  brokerbench validate     --config FILE
  brokerbench run          --config FILE [--out DIR] [--overwrite] [--metrics-addr HOST:PORT] [--log-level LEVEL]
  brokerbench report       --run DIR [--format md|json|assumptions]
  brokerbench compare      --baseline DIR --candidate DIR [--format md|json]
  brokerbench capabilities
  brokerbench verify       --fixtures DIR --out DIR [--loopback]
  brokerbench version

Exit status: 0 success, 1 the command ran and failed, 2 the input was rejected.
TRADING_MODE defaults to "fixture"; nothing leaves this machine in that mode.
`

// Exit codes.
const (
	exitOK      = 0
	exitFailed  = 1
	exitInvalid = 2
)

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	if len(args) == 0 {
		fmt.Fprint(stderr, usage)
		return exitInvalid
	}
	var err error
	switch cmd, rest := args[0], args[1:]; cmd {
	case "validate":
		err = cmdValidate(rest, stdout)
	case "run":
		err = cmdRun(rest, stdout, stderr)
	case "report":
		err = cmdReport(rest, stdout)
	case "compare":
		err = cmdCompare(rest, stdout)
	case "capabilities":
		err = writeJSON(stdout, brokers.Matrix())
	case "verify":
		err = cmdVerify(rest, stdout)
	case "version":
		err = writeJSON(stdout, app.ToolInfo())
	case "help", "-h", "--help":
		fmt.Fprint(stdout, usage)
	default:
		err = domain.EF(domain.CodeInvalidInput, "command", "unknown command %q", cmd)
	}
	if err == nil {
		return exitOK
	}
	fmt.Fprintln(stderr, "error:", err)
	var failed *checksFailed
	switch {
	case errors.As(err, &failed):
		return exitFailed
	case domain.CodeOf(err) == domain.CodeInternal || domain.CodeOf(err) == "":
		return exitFailed
	}
	return exitInvalid
}

func newFlags(name string) *flag.FlagSet {
	fs := flag.NewFlagSet(name, flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	return fs
}

func parse(fs *flag.FlagSet, args []string) error {
	if err := fs.Parse(args); err != nil {
		return domain.EF(domain.CodeInvalidInput, "flags", "%v", err)
	}
	if fs.NArg() > 0 {
		return domain.EF(domain.CodeInvalidInput, "flags", "unexpected argument %q", fs.Arg(0))
	}
	return nil
}

func need(name, v string) error {
	if v == "" {
		return domain.EF(domain.CodeInvalidInput, "--"+name, "required")
	}
	return nil
}

func writeJSON(w io.Writer, v any) error {
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	enc.SetEscapeHTML(false)
	return enc.Encode(v)
}

func cmdValidate(args []string, stdout io.Writer) error {
	fs := newFlags("validate")
	path := fs.String("config", "", "run configuration file")
	if err := parse(fs, args); err != nil {
		return err
	}
	if err := need("config", *path); err != nil {
		return err
	}
	cfg, err := config.Load(*path, os.Getenv(config.EnvTradingMode))
	if err != nil {
		return err
	}
	type planInfo struct {
		ID       string           `json:"id"`
		Endpoint domain.Operation `json:"endpoint"`
		Slots    int              `json:"slots_per_broker"`
		Interval string           `json:"interval"`
	}
	out := struct {
		Valid        bool              `json:"valid"`
		RunID        string            `json:"run_id"`
		Mode         domain.Mode       `json:"mode"`
		ConfigSHA256 string            `json:"config_sha256"`
		Brokers      []domain.BrokerID `json:"brokers"`
		Duration     string            `json:"duration"`
		Plans        []planInfo        `json:"plans"`
	}{Valid: true, RunID: cfg.Config.RunID, Mode: cfg.Config.Mode, ConfigSHA256: cfg.SHA256, Brokers: cfg.Config.Brokers, Duration: cfg.Duration().String()}
	for _, p := range cfg.Config.Plans {
		out.Plans = append(out.Plans, planInfo{ID: p.ID, Endpoint: p.Endpoint, Slots: p.Slots(), Interval: p.Rate.Interval().String()})
	}
	return writeJSON(stdout, out)
}

func cmdRun(args []string, stdout, stderr io.Writer) error {
	fs := newFlags("run")
	path := fs.String("config", "", "run configuration file")
	out := fs.String("out", "", "directory under which the run is stored")
	overwrite := fs.Bool("overwrite", false, "replace a stored run with the same run_id")
	metricsAddr := fs.String("metrics-addr", "", "serve /metrics and /healthz on this address during the run")
	level := fs.String("log-level", "warn", "debug, info, warn or error")
	if err := parse(fs, args); err != nil {
		return err
	}
	if err := need("config", *path); err != nil {
		return err
	}
	var lv slog.Level
	if err := lv.UnmarshalText([]byte(*level)); err != nil {
		return domain.EF(domain.CodeInvalidInput, "--log-level", "%v", err)
	}
	log := obs.NewLogger(stderr, lv)

	// The first interrupt stops the run and stores what was measured; a
	// second one terminates the process.
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	res, err := app.Run(ctx, app.Options{
		ConfigPath: *path, OutDir: *out, Overwrite: *overwrite, Getenv: os.Getenv, Log: log, MetricsAddr: *metricsAddr,
	})
	if err != nil {
		return err
	}
	if res.Dir == "" {
		_, err = io.WriteString(stdout, report.Markdown(res.Summary))
		return err
	}
	m := res.Summary.Metadata
	return writeJSON(stdout, struct {
		RunID    string `json:"run_id"`
		Complete bool   `json:"complete"`
		Caveats  int    `json:"caveats"`
		Summary  string `json:"summary"`
		Report   string `json:"report"`
		Metrics  string `json:"metrics"`
	}{m.RunID, m.Complete, len(res.Summary.Caveats),
		filepath.Join(res.Dir, store.SummaryFile), filepath.Join(res.Dir, store.ReportFile), filepath.Join(res.Dir, store.MetricsFile)})
}

func format(v string) error {
	if v != "md" && v != "json" {
		return domain.EF(domain.CodeInvalidInput, "--format", "must be md or json")
	}
	return nil
}

func cmdReport(args []string, stdout io.Writer) error {
	fs := newFlags("report")
	dir := fs.String("run", "", "stored run directory")
	f := fs.String("format", "md", "md, json or assumptions")
	if err := parse(fs, args); err != nil {
		return err
	}
	if *f != "assumptions" {
		if err := format(*f); err != nil {
			return err
		}
	}
	if err := need("run", *dir); err != nil {
		return err
	}
	s, err := store.Load(*dir)
	if err != nil {
		return err
	}
	if *f == "assumptions" {
		// The assumptions and caveats a reader needs to interpret the run,
		// without the measurements.
		return writeJSON(stdout, struct {
			SchemaVersion string              `json:"schema_version"`
			RunID         string              `json:"run_id"`
			Mode          domain.Mode         `json:"mode"`
			Transport     string              `json:"transport"`
			Caveats       []report.Caveat     `json:"caveats"`
			Assumptions   []report.Assumption `json:"assumptions"`
		}{"run_assumptions/v1", s.Metadata.RunID, s.Metadata.Mode, s.Metadata.Transport, s.Caveats, s.Assumptions})
	}
	if *f == "json" {
		raw, err := store.MarshalSummary(s)
		if err != nil {
			return err
		}
		_, err = stdout.Write(raw)
		return err
	}
	_, err = io.WriteString(stdout, report.Markdown(s))
	return err
}

func cmdCompare(args []string, stdout io.Writer) error {
	fs := newFlags("compare")
	base := fs.String("baseline", "", "stored baseline run directory")
	cand := fs.String("candidate", "", "stored candidate run directory")
	f := fs.String("format", "md", "md or json")
	if err := parse(fs, args); err != nil {
		return err
	}
	if err := errors.Join(need("baseline", *base), need("candidate", *cand), format(*f)); err != nil {
		return err
	}
	b, err := store.Load(*base)
	if err != nil {
		return err
	}
	c, err := store.Load(*cand)
	if err != nil {
		return err
	}
	cmp, err := report.Compare(b, c)
	if err != nil {
		return err
	}
	if *f == "json" {
		return writeJSON(stdout, cmp)
	}
	_, err = io.WriteString(stdout, report.CompareMarkdown(cmp))
	return err
}

// checksFailed is returned when verification ran and a check did not pass.
type checksFailed struct{ n int }

func (e *checksFailed) Error() string { return fmt.Sprintf("%d verification check(s) failed", e.n) }

func cmdVerify(args []string, stdout io.Writer) error {
	fs := newFlags("verify")
	fixtures := fs.String("fixtures", "", "fixtures directory")
	out := fs.String("out", "", "directory for the validation report")
	loopback := fs.Bool("loopback", false, "also run the real-socket checks on 127.0.0.1 (takes about 15 s)")
	if err := parse(fs, args); err != nil {
		return err
	}
	if err := errors.Join(need("fixtures", *fixtures), need("out", *out)); err != nil {
		return err
	}
	rep := acceptance.Run(context.Background(), acceptance.Options{FixturesDir: *fixtures, Loopback: *loopback})
	if err := acceptance.Write(*out, rep); err != nil {
		return err
	}
	failed := 0
	for _, c := range rep.Checks {
		fmt.Fprintf(stdout, "%-8s %s\n", c.Status, c.ID)
		if c.Status == acceptance.StatusFail {
			failed++
		}
	}
	fmt.Fprintf(stdout, "validation report: %s\n", filepath.Join(*out, acceptance.ReportJSON))
	if failed > 0 {
		return &checksFailed{failed}
	}
	return nil
}
