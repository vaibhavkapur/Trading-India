// Command monitor replays a bounded, local synthetic quote feed.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"sort"
	"time"

	"trading-india/nse-bse-price-monitor/internal/monitor"
)

func openInput(path string) (*os.File, error) {
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() {
		return nil, monitor.Unavailable
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, monitor.Unavailable
	}
	info, err = f.Stat()
	if err != nil || !info.Mode().IsRegular() {
		f.Close()
		return nil, monitor.Unavailable
	}
	return f, nil
}
func export(path string, b []byte) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), ".monitor-*")
	if err != nil {
		return monitor.Unavailable
	}
	defer os.Remove(tmp.Name())
	_, err = tmp.Write(b)
	closeErr := tmp.Close()
	if err != nil || closeErr != nil || os.Rename(tmp.Name(), path) != nil {
		return monitor.Unavailable
	}
	return nil
}
func metrics(r *monitor.Report, elapsed time.Duration) []byte {
	var b []byte
	b = fmt.Appendf(b, "monitor_jobs_total{status=%q} 1\nmonitor_job_duration_seconds %f\nmonitor_quote_rows %d\nmonitor_aligned_pairs %d\nmonitor_positive_net_directions %d\n", r.Status, elapsed.Seconds(), r.Stats.Rows, r.Stats.Joins, r.Stats.PositiveNet)
	for _, v := range []string{"NSE", "BSE"} {
		s := r.Stats.Venues[v]
		b = fmt.Appendf(b, "monitor_received_quotes{venue=%q} %d\nmonitor_accepted_quotes{venue=%q} %d\n", v, s.Rows, v, s.Accepted)
		if s.MaxAgeMS != nil {
			b = fmt.Appendf(b, "monitor_max_age_milliseconds{venue=%q} %d\n", v, *s.MaxAgeMS)
		}
	}
	codes := make([]string, 0, len(r.Stats.Codes))
	for c := range r.Stats.Codes {
		codes = append(codes, string(c))
	}
	sort.Strings(codes)
	for _, code := range codes {
		b = fmt.Appendf(b, "monitor_diagnostics{code=%q} %d\n", code, r.Stats.Codes[monitor.Code(code)])
	}
	return b
}
func run(ctx context.Context, args []string, mode string, stdout, stderr io.Writer) error {
	start := time.Now()
	if mode != "" && mode != "fixture" {
		return monitor.Permission
	}
	if len(args) == 0 || args[0] != "replay" {
		return monitor.Capability
	}
	fs := flag.NewFlagSet("replay", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	config := fs.String("config", "fixtures/config.json", "fixture policy")
	feed := fs.String("feed", "fixtures/quotes.jsonl", "quote stream")
	out := fs.String("out", "", "atomically replace a report file")
	format := fs.String("format", "json", "json or prometheus")
	if err := fs.Parse(args[1:]); err != nil || fs.NArg() != 0 {
		return monitor.Invalid
	}
	if *format != "json" && *format != "prometheus" {
		return monitor.Capability
	}
	cf, err := openInput(*config)
	if err != nil {
		return err
	}
	defer cf.Close()
	const configLimit = 1 << 20
	data, err := io.ReadAll(io.LimitReader(cf, configLimit+1))
	if err != nil {
		return monitor.Unavailable
	}
	if len(data) > configLimit {
		return monitor.Invalid
	}
	var c monitor.Config
	if err := monitor.Decode(data, &c); err != nil {
		return err
	}
	f, err := openInput(*feed)
	if err != nil {
		return err
	}
	defer f.Close()
	if *out != "" {
		if dest, err := os.Stat(*out); err == nil {
			for _, src := range []*os.File{cf, f} {
				info, err := src.Stat()
				if err != nil {
					return monitor.Unavailable
				}
				if os.SameFile(dest, info) {
					return monitor.Invalid
				}
			}
		}
	}
	r, err := monitor.Replay(ctx, c, f)
	if err != nil {
		return err
	}
	elapsed := time.Since(start)
	if *format == "json" {
		data, err = json.MarshalIndent(r, "", "  ")
		if err != nil {
			return err
		}
		data = append(data, '\n')
	} else {
		data = metrics(r, elapsed)
	}
	if *out != "" {
		err = export(*out, data)
	} else {
		_, err = stdout.Write(data)
	}
	if err != nil {
		return monitor.Unavailable
	}
	return json.NewEncoder(stderr).Encode(map[string]any{"status": r.Status, "job_id": r.ID, "rows": r.Stats.Rows, "aligned_pairs": r.Stats.Joins, "duration_us": elapsed.Microseconds()})
}
func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	start := time.Now()
	if err := run(ctx, os.Args[1:], os.Getenv("TRADING_MODE"), os.Stdout, os.Stderr); err != nil {
		code := monitor.ErrorCode(err)
		if errors.Is(err, context.Canceled) {
			code = "cancelled"
		}
		// All domain error context contains only a line number or fixed diagnostic.
		_ = json.NewEncoder(os.Stderr).Encode(map[string]any{"status": "failed", "code": code, "detail": err.Error(), "duration_us": time.Since(start).Microseconds()})
		os.Exit(1)
	}
}
