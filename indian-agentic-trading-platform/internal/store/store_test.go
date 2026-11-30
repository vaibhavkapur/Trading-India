package store

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/mode"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/scenario"
)

func TestMigrateSeedAndGuards(t *testing.T) {
	pool := TestDB(t)
	ctx := context.Background()
	sc, err := scenario.Load("../..", "india-demo-v1")
	if err != nil {
		t.Fatal(err)
	}
	if err := Migrate(ctx, pool); err != nil { // idempotent
		t.Fatal(err)
	}
	if err := Seed(ctx, pool, mode.Fixture, sc); err != nil {
		t.Fatal(err)
	}
	if err := Seed(ctx, pool, mode.Fixture, sc); err != nil { // idempotent
		t.Fatal(err)
	}
	var cash int64
	if err := pool.QueryRow(ctx, "SELECT cash_paise FROM ledger.paper_accounts WHERE account_ref='acct_zerodha_main'").Scan(&cash); err != nil || cash != 25000000 {
		t.Fatalf("opening cash %d %v", cash, err)
	}
	// The paper book starts with cash only: broker-read holdings never become paper positions.
	var positions int
	_ = pool.QueryRow(ctx, "SELECT count(*) FROM ledger.paper_positions").Scan(&positions)
	if positions != 0 {
		t.Fatalf("%d paper positions seeded from broker holdings", positions)
	}
	// Read-only accounts never get a paper balance.
	var n int
	_ = pool.QueryRow(ctx, "SELECT count(*) FROM ledger.paper_accounts WHERE account_ref IN ('acct_groww_main','acct_dhan_main')").Scan(&n)
	if n != 0 {
		t.Fatal("read-only account has a paper balance")
	}
	// Cross-mode seeding is refused.
	if err := Seed(ctx, pool, mode.Paper, sc); !errors.Is(err, mode.ErrCrossMode) {
		t.Fatalf("cross-mode seed: %v", err)
	}
	if err := Reset(ctx, pool, mode.Paper); !errors.Is(err, mode.ErrCrossMode) {
		t.Fatalf("cross-mode reset: %v", err)
	}
	// Append-only tables reject edits; unbalanced ledger transactions cannot be stored.
	if _, err := pool.Exec(ctx, `INSERT INTO ledger.ledger_transactions VALUES ('tx1','fixture',100,90,now())`); err == nil {
		t.Fatal("unbalanced ledger transaction stored")
	}
	if _, err := pool.Exec(ctx, `INSERT INTO ledger.ledger_transactions VALUES ('tx1','fixture',100,100,now())`); err != nil {
		t.Fatal(err)
	}
	if _, err := pool.Exec(ctx, `UPDATE ledger.ledger_transactions SET debit_paise=1, credit_paise=1`); err == nil || !strings.Contains(err.Error(), "append-only") {
		t.Fatalf("ledger edit allowed: %v", err)
	}
	if _, err := pool.Exec(ctx, `INSERT INTO reference.quotes (listing_id, broker, ask_paise, received_at, event_id) VALUES ('l','zerodha',0,now(),'e')`); err == nil {
		t.Fatal("zero stored for a missing ask")
	}
}
