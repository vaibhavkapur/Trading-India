// Package store owns the flagship's PostgreSQL database: connection, migrations and scenario seeding.
package store

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"net/url"
	"os"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/mode"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/scenario"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/migrations"
)

// DSN builds the connection string for a mode. Each mode has its own database.
func DSN(m mode.Mode) (string, error) {
	if v := os.Getenv("IATP_PG_DSN"); v != "" {
		return v, nil
	}
	pw := os.Getenv("IATP_PG_PASSWORD")
	if pw == "" {
		return "", errors.New("store: IATP_PG_PASSWORD is not set (run `make up`, which generates .run/secrets.env)")
	}
	port := os.Getenv("IATP_PG_PORT")
	if port == "" {
		port = "55432"
	}
	return fmt.Sprintf("postgres://iatp:%s@127.0.0.1:%s/iatp_%s?sslmode=disable", url.QueryEscape(pw), port, m), nil
}

// Open connects and verifies the connection.
func Open(ctx context.Context, dsn string) (*pgxpool.Pool, error) {
	cfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		return nil, err
	}
	cfg.MaxConns = 32
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("store: cannot reach PostgreSQL: %w", err)
	}
	return pool, nil
}

// EnsureDatabase creates the mode's database if it does not exist yet.
func EnsureDatabase(ctx context.Context, dsn string) error {
	u, err := url.Parse(dsn)
	if err != nil {
		return err
	}
	name := strings.TrimPrefix(u.Path, "/")
	admin := *u
	admin.Path = "/postgres"
	conn, err := pgx.Connect(ctx, admin.String())
	if err != nil {
		return fmt.Errorf("store: cannot reach PostgreSQL: %w", err)
	}
	defer conn.Close(ctx)
	var exists bool
	if err := conn.QueryRow(ctx, "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname=$1)", name).Scan(&exists); err != nil {
		return err
	}
	if !exists {
		if _, err := conn.Exec(ctx, "CREATE DATABASE "+pgx.Identifier{name}.Sanitize()); err != nil {
			return err
		}
	}
	return nil
}

// Migrate applies every embedded migration that has not been applied.
func Migrate(ctx context.Context, pool *pgxpool.Pool) error {
	if _, err := pool.Exec(ctx, `CREATE TABLE IF NOT EXISTS public.schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())`); err != nil {
		return err
	}
	names, err := fs.Glob(migrations.FS, "*.sql")
	if err != nil {
		return err
	}
	sort.Strings(names)
	for _, n := range names {
		var done bool
		if err := pool.QueryRow(ctx, "SELECT EXISTS (SELECT 1 FROM public.schema_migrations WHERE name=$1)", n).Scan(&done); err != nil {
			return err
		}
		if done {
			continue
		}
		sql, err := migrations.FS.ReadFile(n)
		if err != nil {
			return err
		}
		tx, err := pool.Begin(ctx)
		if err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, string(sql)); err != nil {
			_ = tx.Rollback(ctx)
			return fmt.Errorf("migration %s: %w", n, err)
		}
		if _, err := tx.Exec(ctx, "INSERT INTO public.schema_migrations (name) VALUES ($1)", n); err != nil {
			_ = tx.Rollback(ctx)
			return err
		}
		if err := tx.Commit(ctx); err != nil {
			return err
		}
	}
	return nil
}

// Seed loads identities, grants and opening paper balances from the scenario.
// It is idempotent and refuses to run against a database seeded for another
// mode or scenario.
func Seed(ctx context.Context, pool *pgxpool.Pool, m mode.Mode, sc *scenario.Scenario) error {
	if !m.AllowsSimulatedOrders() {
		return fmt.Errorf("store: mode %s cannot seed virtual balances", m)
	}
	tx, err := pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback(ctx)
	var curMode, curScenario string
	err = tx.QueryRow(ctx, "SELECT mode, scenario_hash FROM operations.platform").Scan(&curMode, &curScenario)
	switch {
	case errors.Is(err, pgx.ErrNoRows):
	case err != nil:
		return err
	case curMode != string(m):
		return fmt.Errorf("%w: database holds %s data", mode.ErrCrossMode, curMode)
	case curScenario != sc.Manifest.ManifestHash:
		return fmt.Errorf("store: database was seeded from scenario %s; reset it explicitly before loading %s", curScenario, sc.Manifest.ManifestHash)
	default:
		return tx.Commit(ctx) // already seeded
	}
	if _, err := tx.Exec(ctx, `INSERT INTO operations.platform (mode, scenario_id, scenario_hash, virtual_now, policy_revision, fee_revision)
		VALUES ($1,$2,$3,$4,$5,$6)`, string(m), sc.Manifest.ScenarioID, sc.Manifest.ManifestHash, sc.Manifest.VirtualClock.Start,
		sc.Policy.Risk.Revision, sc.Policy.Fees.Revision); err != nil {
		return err
	}
	for _, w := range sc.Accounts.Workspaces {
		if _, err := tx.Exec(ctx, "INSERT INTO identity.workspaces VALUES ($1,$2)", w.WorkspaceID, w.Name); err != nil {
			return err
		}
	}
	for _, u := range sc.Accounts.Users {
		if _, err := tx.Exec(ctx, "INSERT INTO identity.users VALUES ($1,$2,$3,$4)", u.UserID, u.WorkspaceID, u.DisplayName, u.Roles); err != nil {
			return err
		}
	}
	for _, a := range sc.Accounts.Accounts {
		if _, err := tx.Exec(ctx, "INSERT INTO identity.accounts VALUES ($1,$2,$3,$4,$5,$6)", a.AccountRef, a.WorkspaceID, a.Broker, a.Alias, string(m), a.PaperExecution); err != nil {
			return err
		}
		if !a.PaperExecution {
			continue
		}
		// Opening virtual cash. This is a scenario value; a real holding or balance can never reach this table.
		if _, err := tx.Exec(ctx, "INSERT INTO ledger.paper_accounts (account_ref, mode, cash_paise, as_of) VALUES ($1,$2,$3,$4)",
			a.AccountRef, string(m), a.OpeningCashPaise, sc.Manifest.VirtualClock.Start); err != nil {
			return err
		}
		// The paper platform's account format has no opening positions, so the paper book starts with cash
		// only. Scenario holdings stay in the broker-read namespace and can never be sold through the paper path.
	}
	for _, g := range sc.Accounts.Grants {
		if err := m.Check(g.Mode); err != nil {
			return fmt.Errorf("grant %s: %w", g.GrantID, err)
		}
		if _, err := tx.Exec(ctx, `INSERT INTO identity.grants (grant_id, grant_version, workspace_id, owner_id, account_ref, mode, capabilities, issued_at, expires_at, revoked_at)
			VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)`, g.GrantID, g.GrantVersion, g.WorkspaceID, g.OwnerID, g.AccountRef, g.Mode, g.Capabilities,
			g.IssuedAt, g.ExpiresAt, g.RevokedAt); err != nil {
			return err
		}
	}
	return tx.Commit(ctx)
}

// Reset drops all flagship data in this mode's database. It is only ever
// called from the explicit, confirmed `make reset-fixture` path and refuses
// any database whose platform row is not this mode.
func Reset(ctx context.Context, pool *pgxpool.Pool, m mode.Mode) error {
	var cur string
	err := pool.QueryRow(ctx, "SELECT mode FROM operations.platform").Scan(&cur)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) && !strings.Contains(err.Error(), "does not exist") {
		return err
	}
	if cur != "" && cur != string(m) {
		return fmt.Errorf("%w: refusing to reset a %s database from a %s process", mode.ErrCrossMode, cur, m)
	}
	_, err = pool.Exec(ctx, `DROP SCHEMA IF EXISTS identity, reference, workflow, ledger, analytics, operations CASCADE; DROP TABLE IF EXISTS public.schema_migrations`)
	return err
}

// TestDB creates an isolated database for one test, migrated and empty, and
// drops it afterwards. The test is skipped (reported as skipped, not passed)
// when no PostgreSQL is reachable.
func TestDB(t *testing.T) *pgxpool.Pool {
	t.Helper()
	base, err := DSN(mode.Fixture)
	if err != nil {
		t.Skipf("PostgreSQL not configured: %v", err)
	}
	u, _ := url.Parse(base)
	admin := *u
	admin.Path = "/postgres"
	ctx := context.Background()
	conn, err := pgx.Connect(ctx, admin.String())
	if err != nil {
		t.Skipf("PostgreSQL not reachable: %v", err)
	}
	b := make([]byte, 6)
	_, _ = rand.Read(b)
	name := "iatp_test_" + hex.EncodeToString(b)
	if _, err := conn.Exec(ctx, "CREATE DATABASE "+name); err != nil {
		conn.Close(ctx)
		t.Fatalf("create test database: %v", err)
	}
	conn.Close(ctx)
	u.Path = "/" + name
	pool, err := Open(ctx, u.String())
	if err != nil {
		t.Fatal(err)
	}
	if err := Migrate(ctx, pool); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		pool.Close()
		c, err := pgx.Connect(context.Background(), admin.String())
		if err == nil {
			_, _ = c.Exec(context.Background(), "DROP DATABASE IF EXISTS "+name+" WITH (FORCE)")
			c.Close(context.Background())
		}
	})
	return pool
}
