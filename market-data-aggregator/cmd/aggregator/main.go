// Command aggregator runs the embedded synthetic session without network access.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"trading-india/market-data-aggregator/internal/market"
	"trading-india/market-data-aggregator/internal/replay"
)

func writeReport(path string, v any) error {
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".mda-report-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	enc := json.NewEncoder(f)
	enc.SetIndent("", "  ")
	err = enc.Encode(v)
	if err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	return os.Rename(f.Name(), path)
}
func run(ctx context.Context, args []string, stdout io.Writer) error {
	if mode, ok := os.LookupEnv("TRADING_MODE"); ok && mode != "fixture" {
		return market.Permission
	}
	if len(args) == 0 {
		return market.Invalid
	}
	b, err := replay.Load()
	if err != nil {
		return err
	}
	enc := json.NewEncoder(stdout)
	enc.SetIndent("", "  ")
	switch args[0] {
	case "stream":
		if len(args) != 1 {
			return market.Invalid
		}
		stream := json.NewEncoder(stdout)
		_, err := replay.RunTo(ctx, b, func(e market.Event) error { return stream.Encode(e) })
		return err
	case "demo":
		if len(args) != 1 {
			return market.Invalid
		}
		result, err := replay.Run(ctx, b)
		if err != nil {
			return err
		}
		return enc.Encode(result)
	case "report":
		if len(args) != 2 {
			return market.Invalid
		}
		report, err := replay.ValidateReport(ctx, b)
		if err != nil {
			return err
		}
		return writeReport(args[1], report)
	default:
		return market.Invalid
	}
}
func main() {
	stop, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	ctx, done := context.WithTimeout(stop, 30*time.Second)
	defer done()
	if err := run(ctx, os.Args[1:], os.Stdout); err != nil {
		code := string(market.ErrorCode(err))
		if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
			code = "cancelled"
		}
		fmt.Fprintf(os.Stderr, "{\"job\":\"fixture_replay\",\"status\":\"failed\",\"code\":%q}\n", code)
		os.Exit(1)
	}
}
