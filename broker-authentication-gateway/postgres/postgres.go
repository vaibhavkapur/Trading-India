// Package postgres links a PostgreSQL driver to the gateway's SQL metadata
// store. It lives in its own Go module so that the core gateway keeps zero
// third-party dependencies: only builds that want PostgreSQL pay for the
// driver.
//
// PostgreSQL holds metadata only (accounts, login sessions, token metadata,
// handles, capability snapshots, audit). Tokens stay in the encrypted vault.
package postgres

import (
	"context"
	"database/sql"
	"time"

	_ "github.com/jackc/pgx/v5/stdlib" // registers the "pgx" database/sql driver

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
)

// Open connects to PostgreSQL and returns the metadata store for one mode.
// The DSN is a credential: it is never logged, and connection errors are
// reported without it.
func Open(ctx context.Context, dsn string, mode contract.Mode) (store.Store, error) {
	if dsn == "" {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "postgres: a DSN is required")
	}
	db, err := sql.Open("pgx", dsn)
	if err != nil {
		// The driver's parse error can echo the DSN; do not pass it on.
		return nil, contract.Errorf(contract.CodeConfigInvalid, "postgres: the DSN could not be parsed")
	}
	db.SetMaxOpenConns(8)
	db.SetMaxIdleConns(4)
	db.SetConnMaxIdleTime(5 * time.Minute)
	pingCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	if err := db.PingContext(pingCtx); err != nil {
		_ = db.Close()
		return nil, contract.Errorf(contract.CodeSourceUnavailable, "postgres: could not connect to the database").AsRetryable()
	}
	s, err := store.OpenSQL(ctx, db, mode)
	if err != nil {
		_ = db.Close()
		return nil, err
	}
	return s, nil
}
