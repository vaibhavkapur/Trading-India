package postgres

import (
	"context"
	"database/sql"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	embeddedpostgres "github.com/fergusstrange/embedded-postgres"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store/storetest"
)

// These tests need a real PostgreSQL server, so they are opt-in and never part
// of the offline suite:
//
//	AUTHGW_TEST_EMBEDDED_POSTGRES=1           download and run a local server
//	AUTHGW_TEST_POSTGRES_DSN=postgres://...   use an existing throwaway database
//
// The tests drop and recreate the authgw_<mode> schemas, which would destroy a
// real gateway's metadata. An external database is therefore used only when
// AUTHGW_TEST_POSTGRES_DESTRUCTIVE=1 is also set.
//
// With neither set, they skip, and the PostgreSQL store must be reported as
// unverified.
var testDSN string

func TestMain(m *testing.M) {
	testDSN = os.Getenv("AUTHGW_TEST_POSTGRES_DSN")
	if testDSN != "" && os.Getenv("AUTHGW_TEST_POSTGRES_DESTRUCTIVE") != "1" {
		fmt.Fprintln(os.Stderr, "AUTHGW_TEST_POSTGRES_DSN is set, but these tests DROP the authgw_<mode> schemas in that database.\n"+
			"Set AUTHGW_TEST_POSTGRES_DESTRUCTIVE=1 to confirm it is a disposable database, or unset the DSN.")
		os.Exit(1)
	}
	var stop func()
	if testDSN == "" && os.Getenv("AUTHGW_TEST_EMBEDDED_POSTGRES") == "1" {
		dsn, stopFn, err := startEmbedded()
		if err != nil {
			fmt.Fprintln(os.Stderr, "embedded PostgreSQL could not start:", err)
			os.Exit(1)
		}
		testDSN, stop = dsn, stopFn
	}
	code := m.Run()
	if stop != nil {
		stop()
	}
	os.Exit(code)
}

func startEmbedded() (string, func(), error) {
	root := os.Getenv("AUTHGW_TEST_EMBEDDED_POSTGRES_DIR")
	if root == "" {
		wd, err := os.Getwd()
		if err != nil {
			return "", nil, err
		}
		root = filepath.Join(wd, ".authgw", "pgtest")
	}
	if err := os.MkdirAll(root, 0o700); err != nil {
		return "", nil, err
	}
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return "", nil, err
	}
	port := uint32(l.Addr().(*net.TCPAddr).Port)
	_ = l.Close()
	// Throwaway credentials for a throwaway loopback server.
	const user, pass, db = "authgw_test", "synthetic-local-test-password", "authgw_test"
	pg := embeddedpostgres.NewDatabase(embeddedpostgres.DefaultConfig().
		Version(embeddedpostgres.V16).
		Port(port).Username(user).Password(pass).Database(db).
		RuntimePath(filepath.Join(root, "runtime")).
		DataPath(filepath.Join(root, "data")).
		BinariesPath(filepath.Join(root, "bin")).
		CachePath(filepath.Join(root, "cache")).
		StartTimeout(90 * time.Second))
	_ = os.RemoveAll(filepath.Join(root, "data"))
	if err := pg.Start(); err != nil {
		return "", nil, err
	}
	dsn := fmt.Sprintf("postgres://%s:%s@127.0.0.1:%d/%s?sslmode=disable", user, pass, port, db)
	return dsn, func() { _ = pg.Stop() }, nil
}

func requireDSN(t *testing.T) string {
	t.Helper()
	if testDSN == "" {
		t.Skip("no PostgreSQL available: set AUTHGW_TEST_POSTGRES_DSN or AUTHGW_TEST_EMBEDDED_POSTGRES=1 (the PostgreSQL store is UNVERIFIED in this run)")
	}
	return testDSN
}

func dropSchemas(t *testing.T, dsn string) {
	t.Helper()
	db, err := sql.Open("pgx", dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	for _, m := range contract.Modes() {
		if _, err := db.Exec(`DROP SCHEMA IF EXISTS authgw_` + string(m) + ` CASCADE`); err != nil {
			t.Fatalf("drop schema: %v", err)
		}
	}
}

func open(t *testing.T, dsn string, mode contract.Mode) store.Store {
	t.Helper()
	s, err := Open(context.Background(), dsn, mode)
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	t.Cleanup(func() { _ = s.Close() })
	return s
}

func TestPostgresStoreConformance(t *testing.T) {
	dsn := requireDSN(t)
	storetest.Run(t, func(t *testing.T) store.Store {
		dropSchemas(t, dsn)
		return open(t, dsn, storetest.Mode)
	})
}

func TestPostgresStoreSurvivesRestart(t *testing.T) {
	dsn := requireDSN(t)
	dropSchemas(t, dsn)
	storetest.RunPersistence(t,
		func(t *testing.T) store.Store { return open(t, dsn, storetest.Mode) },
		func(t *testing.T, old store.Store) store.Store {
			if err := old.Close(); err != nil {
				t.Fatal(err)
			}
			return open(t, dsn, storetest.Mode)
		})
}

// Opening twice must be safe: migrations run once, under a lock, and two
// gateways starting together do not race each other into an error.
func TestPostgresMigrationsAreIdempotentAndConcurrent(t *testing.T) {
	dsn := requireDSN(t)
	dropSchemas(t, dsn)
	errs := make(chan error, 6)
	for i := 0; i < 6; i++ {
		go func() {
			s, err := Open(context.Background(), dsn, contract.ModePaper)
			if err == nil {
				err = s.Close()
			}
			errs <- err
		}()
	}
	for i := 0; i < 6; i++ {
		if err := <-errs; err != nil {
			t.Fatalf("concurrent open: %v", err)
		}
	}
}

// Modes share a database but never a table.
func TestPostgresModesAreSeparate(t *testing.T) {
	dsn := requireDSN(t)
	dropSchemas(t, dsn)
	ctx := context.Background()
	sandbox := open(t, dsn, contract.ModeSandbox)
	live := open(t, dsn, contract.ModeLiveReadOnly)
	acct := contract.BrokerAccountRef{
		SchemaVersion: contract.SchemaBrokerAccountRef, ID: contract.AccountID(contract.BrokerUpstox, contract.ModeSandbox, "main"),
		Broker: contract.BrokerUpstox, Mode: contract.ModeSandbox, Label: "main", CreatedAt: time.Now().UTC(),
	}
	if err := sandbox.PutAccount(ctx, acct); err != nil {
		t.Fatal(err)
	}
	if _, err := live.GetAccount(ctx, acct.ID); err != store.ErrNotFound {
		t.Fatalf("a sandbox account is visible from the live_read_only store: %v", err)
	}
	list, err := live.ListAccounts(ctx)
	if err != nil || len(list) != 0 {
		t.Fatalf("live_read_only store lists %d accounts, %v", len(list), err)
	}
	if err := live.PutAccount(ctx, acct); !contract.IsCode(err, contract.CodeModeMismatch) {
		t.Fatalf("a sandbox account was written into the live_read_only store: %v", err)
	}
}

func TestOpenDoesNotLeakTheDSN(t *testing.T) {
	const secret = "synthetic-dsn-password-do-not-print"
	for _, dsn := range []string{
		"postgres://user:" + secret + "@127.0.0.1:1/db?sslmode=disable&connect_timeout=2", // nothing listens on port 1
		"postgres://user:" + secret + "@127.0.0.1:1/db?sslmode=not-a-mode",
		"://" + secret,
	} {
		_, err := Open(context.Background(), dsn, contract.ModeFixture)
		if err == nil {
			t.Fatalf("Open(%q) succeeded", strings.ReplaceAll(dsn, secret, "***"))
		}
		if strings.Contains(err.Error(), secret) || strings.Contains(fmt.Sprintf("%+v", err), secret) {
			t.Fatalf("the error exposes the DSN password: %v", err)
		}
	}
	if _, err := Open(context.Background(), "", contract.ModeFixture); !contract.IsCode(err, contract.CodeConfigInvalid) {
		t.Fatalf("empty DSN: %v", err)
	}
}
