package contract_test

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"trading-india/trading-terminal/internal/adapters"
	"trading-india/trading-terminal/internal/config"
	"trading-india/trading-terminal/internal/domain"
	"trading-india/trading-terminal/internal/observability"
	"trading-india/trading-terminal/internal/services"
	"trading-india/trading-terminal/internal/store"
)

func TestContractSchemaVersionsAndUnknownPreservation(t *testing.T) {
	cfg := config.DefaultConfig()
	fp, err := adapters.NewFixtureProvider()
	if err != nil {
		t.Fatal(err)
	}
	st := store.NewMemoryStore()
	svc := services.NewTerminalService(cfg, fp, fp, adapters.NewPaperAndSandboxExecutor(false, cfg.UpstoxSandboxBaseURL, cfg.UpstoxHostAllowlist), st, observability.NewRegistry(nil))
	ctx := context.Background()

	// Verify acc-dhan-01 preserves null unknown margins instead of coercing them to 0.
	pfDhan, err := svc.GetPortfolio(ctx, "acc-dhan-01")
	if err != nil {
		t.Fatal(err)
	}
	if pfDhan.SchemaVersion != domain.SchemaVersionV1 {
		t.Fatalf("expected schema_version v1, got %q", pfDhan.SchemaVersion)
	}
	if pfDhan.AvailableMarginPaise != nil || pfDhan.UsedMarginPaise != nil {
		t.Fatalf("expected unknown margins to remain nil, got avail=%v used=%v", pfDhan.AvailableMarginPaise, pfDhan.UsedMarginPaise)
	}
	// Failing closed when margin is unknown on a preview.
	prevDhan, err := svc.PreviewOrder(ctx, domain.OrderTicket{
		AccountID:       "acc-dhan-01",
		InstrumentID:    "NSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        1,
		LimitPricePaise: domain.Int64Ptr(12550),
		ExecutionMode:   domain.ModePaper,
	}, "contract-dhan-margin")
	if err != nil {
		t.Fatal(err)
	}
	if prevDhan.ApprovalEligible {
		t.Fatal("expected preview on account with unknown margin to fail closed")
	}

	// Verify BSE:CASH:NOQUOTE preserves nil LTP and UNKNOWN freshness.
	quotes, _, err := svc.GetQuotesForAccount(ctx, "acc-zerodha-01")
	if err != nil {
		t.Fatal(err)
	}
	foundUnknown := false
	for _, q := range quotes {
		if q.InstrumentID == "BSE:CASH:NOQUOTE" {
			foundUnknown = true
			if q.LastTradedPricePaise != nil || q.Freshness != domain.FreshnessUnknown || q.PriceDependentActionsEnabled {
				t.Fatalf("expected unknown price preserved and disabled, got %+v", q)
			}
		}
	}
	if !foundUnknown {
		t.Fatal("expected BSE:CASH:NOQUOTE in zerodha watchlist")
	}
}

func TestUnsupportedBrokerSandboxCapabilityContract(t *testing.T) {
	cfg := config.DefaultConfig()
	cfg.UpstoxSandboxEnabled = true
	fp, err := adapters.NewFixtureProvider()
	if err != nil {
		t.Fatal(err)
	}
	st := store.NewMemoryStore()
	exec := adapters.NewPaperAndSandboxExecutor(true, cfg.UpstoxSandboxBaseURL, cfg.UpstoxHostAllowlist)
	svc := services.NewTerminalService(cfg, fp, fp, exec, st, observability.NewRegistry(nil))
	ctx := context.Background()

	// Non-Upstox brokers must explicitly return UNSUPPORTED_CAPABILITY in sandbox mode.
	for _, acctID := range []string{"acc-zerodha-01", "acc-groww-01", "acc-dhan-01"} {
		prev, err := svc.PreviewOrder(ctx, domain.OrderTicket{
			AccountID:       acctID,
			InstrumentID:    "NSE:CASH:FIXCO",
			Side:            "BUY",
			OrderType:       "LIMIT",
			Product:         "CNC",
			Quantity:        5,
			LimitPricePaise: domain.Int64Ptr(12550),
			ExecutionMode:   domain.ModeSandbox,
		}, "contract-sbx-"+acctID)
		if err != nil {
			t.Fatal(err)
		}
		if prev.ApprovalEligible {
			t.Fatalf("expected sandbox preview on %s to be blocked", acctID)
		}
		if len(prev.BlockingErrors) == 0 || prev.BlockingErrors[0].Code != domain.ErrUnsupportedCapability {
			t.Fatalf("expected UNSUPPORTED_CAPABILITY for %s, got %+v", acctID, prev.BlockingErrors)
		}
	}

	// Upstox with UPSTOX_SANDBOX_ENABLED=true succeeds cleanly in offline sandbox mode.
	upPrev, err := svc.PreviewOrder(ctx, domain.OrderTicket{
		AccountID:       "acc-upstox-01",
		InstrumentID:    "NSE:CASH:FIXCO",
		Side:            "BUY",
		OrderType:       "LIMIT",
		Product:         "CNC",
		Quantity:        5,
		LimitPricePaise: domain.Int64Ptr(12550),
		ExecutionMode:   domain.ModeSandbox,
	}, "contract-sbx-upstox")
	if err != nil {
		t.Fatal(err)
	}
	if !upPrev.ApprovalEligible {
		t.Fatalf("expected Upstox sandbox preview eligible, blocking=%+v", upPrev.BlockingErrors)
	}
	rcpt, err := svc.ApprovePreview(ctx, upPrev.PreviewID, "acc-upstox-01", "tester", "contract-sbx-upstox")
	if err != nil {
		t.Fatal(err)
	}
	ord, err := svc.SubmitOrder(ctx, rcpt.ReceiptID, upPrev.Ticket, "contract-sbx-upstox")
	if err != nil {
		t.Fatal(err)
	}
	if ord.SandboxEndpoint != "https://api-sandbox.upstox.com/v2/order/place" || !ord.PaperOnly {
		t.Fatalf("unexpected Upstox sandbox order record: %+v", ord)
	}
}

func TestTypeScriptGoContractParity(t *testing.T) {
	tsPath := filepath.Join("..", "..", "web", "src", "contracts.ts")
	raw, err := os.ReadFile(tsPath)
	if err != nil {
		t.Fatalf("read contracts.ts: %v", err)
	}
	content := string(raw)
	requiredInterfaces := []string{
		"export interface Watchlist",
		"export interface QuoteView",
		"export interface PortfolioView",
		"export interface OrderTicket",
		"export interface RiskPreview",
		"export interface ApprovalReceipt",
		"export interface OrderBlotterEntry",
		"export interface AuditEvent",
		"export interface SnapshotPayload",
		"price_dependent_actions_enabled",
		"LIVE_WRITE_UNAVAILABLE",
		"PREVIEW_TERMS_MUTATED",
	}
	for _, token := range requiredInterfaces {
		if !strings.Contains(content, token) {
			t.Errorf("web/src/contracts.ts missing required contract symbol %q", token)
		}
	}
}

// Pure-Go in-process database/sql/driver spy verifying PostgresStore SQL operations offline.
var registerSpyOnce sync.Once

type spyPGState struct {
	mu       sync.Mutex
	previews map[string]string
	receipts map[string]struct {
		payload string
		used    bool
	}
	orders map[string]string
	audits []string
}

var globalSpy = &spyPGState{
	previews: make(map[string]string),
	receipts: make(map[string]struct {
		payload string
		used    bool
	}),
	orders: make(map[string]string),
}

type spyDriver struct{}

func (d *spyDriver) Open(name string) (driver.Conn, error) { return &spyConn{}, nil }

type spyConn struct{}

func (c *spyConn) Prepare(query string) (driver.Stmt, error) { return nil, driver.ErrSkip }
func (c *spyConn) Close() error                              { return nil }
func (c *spyConn) Begin() (driver.Tx, error)                 { return nil, driver.ErrSkip }

func (c *spyConn) ExecContext(_ context.Context, query string, args []driver.NamedValue) (driver.Result, error) {
	globalSpy.mu.Lock()
	defer globalSpy.mu.Unlock()
	switch {
	case strings.Contains(query, "CREATE TABLE"):
		return driver.RowsAffected(0), nil
	case strings.Contains(query, "INSERT INTO terminal_risk_previews"):
		globalSpy.previews[args[0].Value.(string)] = args[3].Value.(string)
		return driver.RowsAffected(1), nil
	case strings.Contains(query, "INSERT INTO terminal_approval_receipts"):
		globalSpy.receipts[args[0].Value.(string)] = struct {
			payload string
			used    bool
		}{payload: args[6].Value.(string), used: args[5].Value.(bool)}
		return driver.RowsAffected(1), nil
	case strings.Contains(query, "UPDATE terminal_approval_receipts SET used = TRUE"):
		id := args[0].Value.(string)
		rec, ok := globalSpy.receipts[id]
		if !ok || rec.used {
			return driver.RowsAffected(0), nil
		}
		rec.used = true
		globalSpy.receipts[id] = rec
		return driver.RowsAffected(1), nil
	case strings.Contains(query, "INSERT INTO terminal_blotter_orders"):
		globalSpy.orders[args[0].Value.(string)] = args[5].Value.(string)
		return driver.RowsAffected(1), nil
	case strings.Contains(query, "TRUNCATE TABLE"):
		globalSpy.previews = map[string]string{}
		globalSpy.receipts = map[string]struct {
			payload string
			used    bool
		}{}
		globalSpy.orders = map[string]string{}
		globalSpy.audits = nil
		return driver.RowsAffected(0), nil
	}
	return driver.RowsAffected(0), nil
}

func (c *spyConn) QueryContext(_ context.Context, query string, args []driver.NamedValue) (driver.Rows, error) {
	globalSpy.mu.Lock()
	defer globalSpy.mu.Unlock()
	switch {
	case strings.Contains(query, "FROM terminal_risk_previews"):
		val, ok := globalSpy.previews[args[0].Value.(string)]
		if !ok {
			return &spyRows{cols: []string{"payload"}}, nil
		}
		return &spyRows{cols: []string{"payload"}, data: [][]driver.Value{{val}}}, nil
	case strings.Contains(query, "FROM terminal_approval_receipts"):
		rec, ok := globalSpy.receipts[args[0].Value.(string)]
		if !ok {
			return &spyRows{cols: []string{"payload", "used"}}, nil
		}
		return &spyRows{cols: []string{"payload", "used"}, data: [][]driver.Value{{rec.payload, rec.used}}}, nil
	case strings.Contains(query, "INSERT INTO terminal_audit_events"):
		globalSpy.audits = append(globalSpy.audits, args[7].Value.(string))
		return &spyRows{cols: []string{"sequence"}, data: [][]driver.Value{{int64(len(globalSpy.audits))}}}, nil
	case strings.Contains(query, "FROM terminal_blotter_orders WHERE account_id"):
		var rows [][]driver.Value
		for _, v := range globalSpy.orders {
			var o domain.OrderBlotterEntry
			_ = json.Unmarshal([]byte(v), &o)
			if o.AccountID == args[0].Value.(string) {
				rows = append(rows, []driver.Value{v})
			}
		}
		return &spyRows{cols: []string{"payload"}, data: rows}, nil
	}
	return &spyRows{cols: []string{"payload"}}, nil
}

type spyRows struct {
	cols []string
	data [][]driver.Value
	idx  int
}

func (r *spyRows) Columns() []string { return r.cols }
func (r *spyRows) Close() error      { return nil }
func (r *spyRows) Next(dest []driver.Value) error {
	if r.idx >= len(r.data) {
		return io.EOF
	}
	copy(dest, r.data[r.idx])
	r.idx++
	return nil
}

func TestPostgresStoreContractOffline(t *testing.T) {
	registerSpyOnce.Do(func() {
		sql.Register("spy_postgres", &spyDriver{})
	})
	db, err := sql.Open("spy_postgres", "memory")
	if err != nil {
		t.Fatal(err)
	}
	ps, err := store.NewPostgresStore(db)
	if err != nil {
		t.Fatal(err)
	}
	defer ps.Close()
	ctx := context.Background()
	if err := ps.InitSchema(ctx); err != nil {
		t.Fatal(err)
	}
	if err := ps.Reset(ctx); err != nil {
		t.Fatal(err)
	}

	prev := domain.RiskPreview{SchemaVersion: "v1", PreviewID: "prv-pg-1", AccountID: "acc-zerodha-01", TicketHash: "abc"}
	if err := ps.SavePreview(ctx, prev); err != nil {
		t.Fatal(err)
	}
	gotPrev, err := ps.GetPreview(ctx, "prv-pg-1")
	if err != nil || gotPrev.PreviewID != "prv-pg-1" {
		t.Fatalf("unexpected GetPreview result: %+v err=%v", gotPrev, err)
	}
	rcpt := domain.ApprovalReceipt{SchemaVersion: "v1", ReceiptID: "rcpt-pg-1", PreviewID: "prv-pg-1", AccountID: "acc-zerodha-01", TicketHash: "abc", PreviewDigest: "sig"}
	if err := ps.SaveReceipt(ctx, rcpt); err != nil {
		t.Fatal(err)
	}
	if err := ps.MarkReceiptUsed(ctx, "rcpt-pg-1"); err != nil {
		t.Fatal(err)
	}
	if err := ps.MarkReceiptUsed(ctx, "rcpt-pg-1"); err == nil {
		t.Fatal("expected second MarkReceiptUsed to fail with APPROVAL_ALREADY_USED")
	}
	ev, err := ps.AppendAudit(ctx, domain.AuditEvent{EventID: "aud-1", AccountID: "acc-zerodha-01", Action: "TEST", Outcome: "ALLOWED"})
	if err != nil || ev.Sequence != 1 {
		t.Fatalf("unexpected AppendAudit result: %+v err=%v", ev, err)
	}
}
