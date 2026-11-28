// Command authgateway-pg is the gateway CLI with the PostgreSQL metadata
// store linked in. Set AUTHGW_STORE=postgres and AUTHGW_POSTGRES_DSN.
package main

import (
	"context"
	"os"
	"os/signal"
	"syscall"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/cli"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/postgres"
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	code := cli.Run(ctx, os.Args[1:], cli.Env{
		Environ: os.Environ(), Stdin: os.Stdin, Stdout: os.Stdout, Stderr: os.Stderr,
		Hooks: cli.Hooks{OpenPostgres: postgres.Open},
	})
	stop()
	os.Exit(code)
}
