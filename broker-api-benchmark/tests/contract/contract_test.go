// Package contract_test pins what other programs and people rely on: the
// JSON shape of the public contracts, the error codes, the capability
// matrix, the fixture documents, the exported metrics and the dashboards
// built on them. A change here must be deliberate.
package contract_test

import (
	"context"
	"encoding/json"
	"flag"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"sort"
	"strings"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/fixture"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/live"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/app"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/config"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/obs"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/report"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/store"
)

var update = flag.Bool("update", false, "rewrite the golden contract shapes")

const root = "../.."

func fixtureMode(string) string { return "" }

// jsonKeys lists the JSON field names of a struct type, embedded structs
// flattened, in declaration order.
func jsonKeys(t reflect.Type) []string {
	var out []string
	for i := 0; i < t.NumField(); i++ {
		f := t.Field(i)
		tag := f.Tag.Get("json")
		if f.Anonymous && tag == "" {
			out = append(out, jsonKeys(f.Type)...)
			continue
		}
		name, opts, _ := strings.Cut(tag, ",")
		if name == "" || name == "-" {
			name = "!untagged:" + f.Name
		}
		if opts != "" {
			name += " (" + opts + ")"
		}
		out = append(out, name)
	}
	return out
}

// The four contracts the plan names, the documents built from them, and the
// two contracts consumed from other services.
func TestContractShapes(t *testing.T) {
	types := map[string]any{
		"ProbePlan": domain.ProbePlan{}, "ProbePlan.rate": domain.Rate{}, "ProbePlan.window": domain.Window{}, "ProbePlan.stream": domain.StreamPlan{},
		"Sample": domain.Sample{}, "Sample.phases": domain.Phases{},
		"RunMetadata": domain.RunMetadata{}, "RunMetadata.clock": domain.ClockQuality{}, "RunMetadata.tool": domain.ToolInfo{}, "RunMetadata.brokers[]": domain.BrokerRunInfo{},
		"PercentileSummary": domain.PercentileSummary{}, "PercentileSummary.p50": domain.QuantileEstimate{},
		"Coverage":        domain.Coverage{},
		"BenchmarkReport": report.Summary{}, "BenchmarkReport.rest[].brokers[]": report.RESTBroker{}, "BenchmarkReport.streams[].brokers[]": report.StreamBroker{},
		"RunComparison": report.Comparison{}, "RunComparison.rows[]": report.ComparisonRow{},
		"RunConfig":        config.Config{},
		"InstrumentRef":    domain.InstrumentRef{},
		"AuthSession":      domain.AuthSession{},
		"CapabilityMatrix": brokers.CapabilityMatrix{}, "CapabilityMatrix.brokers[].operations[]": brokers.OperationCapability{},
	}
	got := map[string][]string{}
	for name, v := range types {
		got[name] = jsonKeys(reflect.TypeOf(v))
		for _, k := range got[name] {
			if strings.HasPrefix(k, "!untagged:") {
				t.Errorf("%s: field %s has no JSON name", name, k)
			}
		}
	}
	path := filepath.Join("testdata", "contract-shapes.golden.json")
	raw, _ := json.MarshalIndent(got, "", "  ")
	raw = append(raw, '\n')
	if *update {
		if err := os.WriteFile(path, raw, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("%v (create it with: go test ./tests/contract -update)", err)
	}
	if string(want) != string(raw) {
		t.Fatalf("a contract changed shape. If that is intended, bump its schema version and run: go test ./tests/contract -update\n%s", raw)
	}
}

func TestStableIdentifiers(t *testing.T) {
	for got, want := range map[string]string{
		domain.SchemaProbePlan: "probe_plan/v1", domain.SchemaSample: "sample/v1", domain.SchemaRunMetadata: "run_metadata/v1",
		domain.SchemaPercentileSummary: "percentile_summary/v1", domain.SchemaReport: "benchmark_report/v1",
		domain.SchemaComparison: "run_comparison/v1", domain.SchemaRunConfig: "run_config/v1", domain.SchemaFaultScript: "fault_script/v1",
		domain.SchemaInstrumentMaster: "instrument_master/v1", domain.SchemaAuthSessions: "auth_sessions/v1",
		domain.SchemaValidationReport: "validation_report/v1", domain.SchemaCapabilityMatrix: "capability_matrix/v1",

		string(domain.CodeInvalidInput): "INVALID_INPUT", string(domain.CodeUnsupportedSchema): "UNSUPPORTED_SCHEMA_VERSION",
		string(domain.CodeUnsupportedCapability): "UNSUPPORTED_CAPABILITY", string(domain.CodeMissingCapability): "MISSING_CAPABILITY",
		string(domain.CodeUnverifiedCapability): "UNVERIFIED_CAPABILITY", string(domain.CodeStaleInput): "STALE_INPUT",
		string(domain.CodePermissionDenied): "PERMISSION_DENIED", string(domain.CodeSourceUnavailable): "SOURCE_UNAVAILABLE",
		string(domain.CodeRateBudgetExceeded): "RATE_BUDGET_EXCEEDED", string(domain.CodeWriteBlocked): "WRITE_BLOCKED",
		string(domain.CodeHostNotAllowed): "HOST_NOT_ALLOWED", string(domain.CodeRunExists): "RUN_EXISTS", string(domain.CodeInternal): "INTERNAL",

		string(domain.StatusOK): "ok", string(domain.StatusNoData): "no_data", string(domain.StatusRateLimited): "rate_limited",
		string(domain.StatusAuthError): "auth_error", string(domain.StatusPermissionDenied): "permission_denied",
		string(domain.StatusClientError): "client_error", string(domain.StatusServerError): "server_error", string(domain.StatusTimeout): "timeout",
		string(domain.StatusNetworkError): "network_error", string(domain.StatusMalformedResponse): "malformed_response", string(domain.StatusCanceled): "canceled",

		string(domain.ModeFixture): "fixture", string(domain.ModePaper): "paper", string(domain.ModeSandbox): "sandbox", string(domain.ModeLiveReadOnly): "live_read_only",
		string(domain.OpQuoteLTP): "quote_ltp", string(domain.OpQuoteFull): "quote_full", string(domain.OpWSTicks): "ws_ticks",
		config.EnvTradingMode: "TRADING_MODE", live.ConsentEnv: "BROKERBENCH_LIVE_CONSENT",
	} {
		if got != want {
			t.Errorf("identifier changed: %q, want %q", got, want)
		}
	}
}

// The capability matrix is the dated statement of what may be used where.
func TestCapabilityMatrix(t *testing.T) {
	m := brokers.Matrix()
	if m.SchemaVersion != domain.SchemaCapabilityMatrix || m.DocsCheckedOn != "2026-11-28" || len(m.Brokers) != 4 {
		t.Fatalf("matrix header %+v", m)
	}
	date := regexp.MustCompile(`^\d{4}-\d{2}-\d{2}$`)
	liveBrokers := map[domain.BrokerID]bool{}
	for _, b := range m.Brokers {
		if !strings.HasPrefix(b.LiveBaseURL, "https://") || len(b.CredentialFields) == 0 || len(b.InstrumentKeys) == 0 {
			t.Errorf("%s profile %+v", b.Broker, b.Profile)
		}
		if len(b.Operations) != 3 {
			t.Fatalf("%s lists %d operations", b.Broker, len(b.Operations))
		}
		for _, e := range b.Endpoints {
			// Reads only. Dhan's documented quote endpoints are POST requests
			// that carry the instrument list in the body; they change nothing.
			wantMethod := "GET"
			if b.Broker == domain.Dhan {
				wantMethod = "POST"
			}
			if e.Method != wantMethod {
				t.Errorf("%s %s uses %s", b.Broker, e.Operation, e.Method)
			}
			for _, word := range []string{"order", "place", "modify", "cancel", "fund", "withdraw", "payout", "gtt", "position", "holding", "margin", "user", "profile"} {
				if strings.Contains(strings.ToLower(e.Path), word) {
					t.Errorf("%s endpoint %s touches %q; only market-data reads are allowed", b.Broker, e.Path, word)
				}
			}
			if e.Verification.SourceURL == "" || !strings.HasPrefix(e.Verification.SourceURL, "https://") {
				t.Errorf("%s %s has no documentation URL", b.Broker, e.Operation)
			}
			if e.Verification.OK() && !date.MatchString(e.Verification.CheckedOn) {
				t.Errorf("%s %s is called verified without a date", b.Broker, e.Operation)
			}
			// A timestamp kind always comes with its field and resolution.
			if (e.SourceTs == domain.SourceTsNone) != (e.SourceTsField == "") || (e.SourceTs == domain.SourceTsNone) != (e.SourceTsResolution == 0) {
				t.Errorf("%s %s source timestamp description is inconsistent: %+v", b.Broker, e.Operation, e)
			}
		}
		for _, g := range b.RateGroups {
			if len(g.Budgets) == 0 {
				t.Errorf("%s rate group %s has no budget", b.Broker, g.Name)
			}
			for _, bud := range g.Budgets {
				if bud.MaxRequests < 1 || bud.Window <= 0 {
					t.Errorf("%s rate group %s budget %+v", b.Broker, g.Name, bud)
				}
			}
		}
		for _, c := range b.Operations {
			if !c.Fixture {
				t.Errorf("%s %s is not available in fixtures", b.Broker, c.Operation)
			}
			if !c.LiveReadOnly && c.Reason == "" {
				t.Errorf("%s %s is refused live without a reason", b.Broker, c.Operation)
			}
			if c.Operation.IsStream() && c.LiveReadOnly {
				t.Errorf("%s: no live stream decoder exists", b.Broker)
			}
			if c.LiveReadOnly {
				liveBrokers[b.Broker] = true
				if !c.Verification.OK() {
					t.Errorf("%s %s is allowed live but unverified", b.Broker, c.Operation)
				}
			}
			if err := brokers.CheckLive(b.Profile, c.Operation); (err == nil) != c.LiveReadOnly {
				t.Errorf("%s %s: matrix and CheckLive disagree: %v", b.Broker, c.Operation, err)
			}
		}
	}
	// Dhan's documentation could not be read; it stays fixture-only.
	if liveBrokers[domain.Dhan] || !liveBrokers[domain.Zerodha] || !liveBrokers[domain.Upstox] || !liveBrokers[domain.Groww] {
		t.Errorf("brokers allowed live: %v", liveBrokers)
	}
}

func readJSON(t *testing.T, path string, v any) {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	dec := json.NewDecoder(strings.NewReader(string(raw)))
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		t.Fatalf("%s: %v", path, err)
	}
}

// Fixtures are synthetic and say so.
func TestFixturesAreSyntheticAndWellFormed(t *testing.T) {
	var master domain.InstrumentMaster
	readJSON(t, filepath.Join(root, "fixtures/contracts/instrument-master.json"), &master)
	if err := master.Validate(); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(master.Source, "synthetic") {
		t.Errorf("instrument master source %q does not say it is synthetic", master.Source)
	}
	for _, in := range master.Instruments {
		if !in.Synthetic || !strings.HasPrefix(in.InstrumentID, "SYN-") || !strings.HasPrefix(in.Symbol, "SYNTH") {
			t.Errorf("instrument %s (%s) is not marked synthetic", in.InstrumentID, in.Symbol)
		}
	}
	for _, name := range []string{"auth-sessions.json", "auth-sessions-no-scope.json"} {
		var sessions domain.AuthSessions
		readJSON(t, filepath.Join(root, "fixtures/contracts", name), &sessions)
		if err := sessions.Validate(); err != nil {
			t.Errorf("%s: %v", name, err)
		}
		if !strings.Contains(sessions.Source, "synthetic") {
			t.Errorf("%s source does not say it is synthetic", name)
		}
		for _, s := range sessions.Sessions {
			if !strings.HasPrefix(s.SessionID, "fixture-") {
				t.Errorf("%s: session id %q", name, s.SessionID)
			}
		}
	}
	scenarios, _ := filepath.Glob(filepath.Join(root, "fixtures/scenarios/*.json"))
	if len(scenarios) < 5 {
		t.Fatalf("scenarios: %v", scenarios)
	}
	for _, p := range scenarios {
		sc, err := fixture.LoadScenario(p)
		if err != nil {
			t.Errorf("%s: %v", p, err)
			continue
		}
		if want := strings.TrimSuffix(filepath.Base(p), ".json"); sc.ID != want || sc.Description == "" {
			t.Errorf("%s: id %q", p, sc.ID)
		}
	}
	// The mock's credentials are public placeholders.
	for _, b := range domain.AllBrokers() {
		for field, v := range fixture.Credential(b) {
			if want := "fixture-" + string(b) + "-" + field; v.Reveal() != want {
				t.Errorf("fixture credential %s/%s", b, field)
			}
		}
	}
}

func TestExamplesValidate(t *testing.T) {
	if _, err := config.Load(filepath.Join(root, "examples/quick-fixture-run.json"), ""); err != nil {
		t.Errorf("quick-fixture-run: %v", err)
	}
	// The live example names files only its operator has. With the synthetic
	// contracts substituted it must pass every static check, and it must be
	// refused unless TRADING_MODE agrees. Nothing is sent.
	c, err := config.Read(filepath.Join(root, "examples/live-read-only.example.json"))
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(c.InstrumentMasterFile, "local/") || !strings.HasPrefix(c.AuthSessionsFile, "local/") {
		t.Errorf("the live example must read operator inputs from examples/local/, which is ignored by git")
	}
	c.InstrumentID = "SYN-NSE-EQ-0001"
	c.InstrumentMasterFile, c.AuthSessionsFile = "../fixtures/contracts/instrument-master.json", "../fixtures/contracts/auth-sessions.json"
	dir := filepath.Join(root, "examples")
	if _, err := config.Resolve(c, dir, ""); domain.CodeOf(err) != domain.CodePermissionDenied {
		t.Errorf("live example in the default environment: %v", err)
	}
	r, err := config.Resolve(c, dir, "live_read_only")
	if err != nil {
		t.Fatalf("live example: %v", err)
	}
	for _, b := range r.Config.Brokers {
		if b == domain.Dhan {
			t.Error("the live example names an unverified broker")
		}
	}
	if r.Config.MaxBudgetUtilization > 0.5 || r.Config.Live.MaxRequestsPerBroker > 1000 {
		t.Errorf("the live example is not conservative: %+v", r.Config)
	}
}

// walk visits every key and string in a decoded JSON document.
func walk(v any, path string, visit func(path, key string, value any)) {
	switch x := v.(type) {
	case map[string]any:
		for k, val := range x {
			visit(path, k, val)
			walk(val, path+"."+k, visit)
		}
	case []any:
		for _, val := range x {
			walk(val, path+"[]", visit)
		}
	}
}

// The stored summary is the redacted record of a run: unknown stays null and
// nothing that identifies an account or carries a payload is in it.
func TestStoredSummaryContract(t *testing.T) {
	out, err := app.Run(context.Background(), app.Options{ConfigPath: filepath.Join(root, "fixtures/runs/missing-timestamps.json"), Getenv: fixtureMode})
	if err != nil {
		t.Fatal(err)
	}
	raw, err := store.MarshalSummary(out.Summary)
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	var top []string
	for k := range doc {
		top = append(top, k)
	}
	sort.Strings(top)
	if got := strings.Join(top, ","); got != "assumptions,caveats,metadata,rate_usage,rest,schema_version,streams" {
		t.Fatalf("top-level keys %s", got)
	}
	forbidden := regexp.MustCompile(`(?i)(token|secret|authorization|password|cookie|api_?key|header|body|payload|client_id|account|pan|email|phone|samples)$`)
	nulls := 0
	walk(doc, "", func(path, key string, value any) {
		// Instrument identifiers such as Kite's instrument_token are public
		// exchange references, not credentials.
		if forbidden.MatchString(key) && !strings.Contains(path, ".broker_keys") {
			t.Errorf("stored summary has key %s.%s", path, key)
		}
		if value == nil {
			nulls++
		}
	})
	// The dhan endpoint lost every timestamp: its age is null, not zero.
	if nulls == 0 {
		t.Error("no null in a run with unknown values")
	}
	for _, p := range out.Summary.REST {
		for _, b := range p.Brokers {
			if b.Broker == domain.Dhan && p.Plan.Endpoint == domain.OpQuoteFull {
				if age := b.Metric(domain.MetricQuoteAge); age.Count != 0 || age.P50.ValueNs != nil || age.MeanNs != nil {
					t.Errorf("dhan quote age %+v", age)
				}
			}
		}
	}
	// Every summary names its schema and every percentile block does too.
	if !strings.Contains(string(raw), `"schema_version": "percentile_summary/v1"`) || !strings.Contains(string(raw), `"schema_version": "run_metadata/v1"`) ||
		!strings.Contains(string(raw), `"schema_version": "probe_plan/v1"`) {
		t.Error("nested documents must carry their schema versions")
	}
	// Timestamps are stored in UTC; the IST rendering is separate.
	m := out.Summary.Metadata
	if !strings.HasSuffix(m.StartedAt, "Z") || !strings.HasSuffix(m.FinishedAt, "Z") || !strings.HasSuffix(m.StartedAtIST, "+05:30") {
		t.Errorf("timestamps %s %s %s", m.StartedAt, m.FinishedAt, m.StartedAtIST)
	}
}

var (
	seriesRe = regexp.MustCompile(`(?m)^(brokerbench_[a-z_]+?)(_bucket|_sum|_count)?\{([^}]*)\}`)
	labelRe  = regexp.MustCompile(`([a-z_]+)="`)
	metricRe = regexp.MustCompile(`brokerbench_[a-z_]+`)
	byRe     = regexp.MustCompile(`by \(([^)]*)\)`)
	selRe    = regexp.MustCompile(`\{([^}]*)\}`)
)

// exportedLabels runs fixture scenarios and returns, for every metric that
// was exported, the label names it carried.
func exportedLabels(t *testing.T) map[string]map[string]bool {
	t.Helper()
	labels := map[string]map[string]bool{}
	for _, name := range []string{"faults", "ws-reconnect", "missing-timestamps"} {
		out, err := app.Run(context.Background(), app.Options{ConfigPath: filepath.Join(root, "fixtures/runs", name+".json"), Getenv: fixtureMode})
		if err != nil {
			t.Fatal(err)
		}
		for _, m := range seriesRe.FindAllStringSubmatch(string(out.Metrics), -1) {
			if labels[m[1]] == nil {
				labels[m[1]] = map[string]bool{}
			}
			for _, l := range labelRe.FindAllStringSubmatch(m[3], -1) {
				labels[m[1]][l[1]] = true
			}
		}
	}
	return labels
}

func base(metric string) string {
	for _, suffix := range []string{"_bucket", "_sum", "_count"} {
		if s := strings.TrimSuffix(metric, suffix); s != metric && !strings.HasSuffix(metric, "_total") {
			return s
		}
	}
	return metric
}

// The dashboard may only query series, and group by labels, that a run
// actually exports.
func TestDashboardMatchesExportedMetrics(t *testing.T) {
	labels := exportedLabels(t)
	known := map[string]bool{}
	for _, n := range obs.MetricNames() {
		known[n] = true
		if labels[n] == nil {
			t.Errorf("metric %s is declared but no fixture run exported it", n)
		}
	}
	for n := range labels {
		if !known[n] {
			t.Errorf("metric %s is exported but not declared in obs.MetricNames", n)
		}
	}

	var dash struct {
		UID        string `json:"uid"`
		Templating struct {
			List []struct {
				Definition string `json:"definition"`
			} `json:"list"`
		} `json:"templating"`
		Panels []struct {
			Title       string `json:"title"`
			Description string `json:"description"`
			Datasource  struct {
				UID string `json:"uid"`
			} `json:"datasource"`
			Targets []struct {
				Expr string `json:"expr"`
			} `json:"targets"`
		} `json:"panels"`
	}
	raw, err := os.ReadFile(filepath.Join(root, "deploy/grafana/dashboards/brokerbench.json"))
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, &dash); err != nil {
		t.Fatal(err)
	}
	ds, err := os.ReadFile(filepath.Join(root, "deploy/grafana/provisioning/datasources/prometheus.yml"))
	if err != nil {
		t.Fatal(err)
	}
	used := map[string]bool{}
	check := func(where, expr string) {
		names := metricRe.FindAllString(expr, -1)
		if len(names) == 0 {
			t.Errorf("%s: query %q uses no benchmark metric", where, expr)
		}
		allowed := map[string]bool{"le": true}
		for _, n := range names {
			b := base(n)
			if !known[b] {
				t.Errorf("%s: unknown metric %s", where, n)
			}
			used[b] = true
			for l := range labels[b] {
				allowed[l] = true
			}
		}
		for _, m := range byRe.FindAllStringSubmatch(expr, -1) {
			for _, l := range strings.Split(m[1], ",") {
				if l = strings.TrimSpace(l); !allowed[l] {
					t.Errorf("%s: groups by label %q, which the metric does not carry", where, l)
				}
			}
		}
		for _, m := range selRe.FindAllStringSubmatch(expr, -1) {
			for _, l := range labelRe.FindAllStringSubmatch(strings.ReplaceAll(m[1], "=~", "="), -1) {
				if !allowed[l[1]] {
					t.Errorf("%s: selects on label %q, which the metric does not carry", where, l[1])
				}
			}
		}
	}
	for _, p := range dash.Panels {
		if p.Description == "" || len(p.Targets) == 0 {
			t.Errorf("panel %q needs a description and a query", p.Title)
		}
		if !strings.Contains(string(ds), "uid: "+p.Datasource.UID) {
			t.Errorf("panel %q uses datasource %q, which is not provisioned", p.Title, p.Datasource.UID)
		}
		for _, target := range p.Targets {
			check("panel "+p.Title, target.Expr)
		}
	}
	for _, v := range dash.Templating.List {
		check("variable", v.Definition)
	}
	for n := range known {
		if !used[n] {
			t.Errorf("metric %s appears on no dashboard panel", n)
		}
	}
}

// The optional dashboard stack listens on loopback and scrapes only the
// benchmark itself.
func TestDeploymentIsLocalOnly(t *testing.T) {
	compose, err := os.ReadFile(filepath.Join(root, "deploy/docker-compose.yml"))
	if err != nil {
		t.Fatal(err)
	}
	ports := regexp.MustCompile(`(?m)^\s*-\s*"([^"]*:\d+:\d+|\d+:\d+)"`).FindAllStringSubmatch(string(compose), -1)
	if len(ports) != 2 {
		t.Fatalf("published ports: %v", ports)
	}
	for _, p := range ports {
		if !strings.HasPrefix(p[1], "127.0.0.1:") {
			t.Errorf("port %s is published beyond loopback", p[1])
		}
	}
	for _, m := range regexp.MustCompile(`(?m)^\s*image:\s*(\S+)`).FindAllStringSubmatch(string(compose), -1) {
		if tag := m[1][strings.LastIndex(m[1], ":")+1:]; !strings.Contains(m[1], ":") || tag == "latest" {
			t.Errorf("image %s is not pinned", m[1])
		}
	}
	if !strings.Contains(string(compose), "UNVERIFIED") {
		t.Error("the compose file must say that it was not exercised")
	}
	prom, err := os.ReadFile(filepath.Join(root, "deploy/prometheus/prometheus.yml"))
	if err != nil {
		t.Fatal(err)
	}
	targets := regexp.MustCompile(`(?m)^\s*-\s*([a-z0-9.\-]+:\d+)\s*$`).FindAllStringSubmatch(string(prom), -1)
	if len(targets) != 1 || targets[0][1] != "host.docker.internal:9464" {
		t.Errorf("scrape targets %v", targets)
	}
}

// .env.example names exactly the variables the program reads, without values.
func TestEnvExampleNamesWhatTheProgramReads(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join(root, ".env.example"))
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]string{}
	for _, line := range strings.Split(string(raw), "\n") {
		if line = strings.TrimSpace(line); line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		name, value, ok := strings.Cut(line, "=")
		if !ok {
			t.Fatalf("line %q", line)
		}
		got[name] = value
	}
	want := map[string]string{config.EnvTradingMode: "fixture", live.ConsentEnv: ""}
	for _, b := range domain.AllBrokers() {
		a, _ := brokers.Get(b)
		for _, f := range a.Profile().CredentialFields {
			want[live.CredentialEnv(b, f)] = ""
		}
	}
	if !reflect.DeepEqual(got, want) {
		t.Errorf(".env.example holds %v, the program reads %v", got, want)
	}
}
