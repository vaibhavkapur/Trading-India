// Command authgateway is the broker authentication gateway.
//
// This binary has no third-party dependencies and stores metadata in files.
// For PostgreSQL, build postgres/cmd/authgateway-pg.
package main

import (
	"context"
	"os"
	"os/signal"
	"syscall"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/cli"
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	code := cli.Run(ctx, os.Args[1:], cli.Env{Environ: os.Environ(), Stdin: os.Stdin, Stdout: os.Stdout, Stderr: os.Stderr})
	stop()
	os.Exit(code)
}
