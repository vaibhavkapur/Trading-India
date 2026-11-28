package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"trading-india/market-data-aggregator/internal/market"
	"trading-india/market-data-aggregator/internal/replay"
)

func TestCLI(t *testing.T) {
	t.Setenv("TRADING_MODE", "fixture")
	var out bytes.Buffer
	if err := run(t.Context(), []string{"demo"}, &out); err != nil {
		t.Fatal(err)
	}
	var result replay.Result
	if err := json.Unmarshal(out.Bytes(), &result); err != nil || !result.Synthetic || result.Mode != "fixture" || len(result.Snapshots) != 4 {
		t.Fatal(result, err)
	}
	path := filepath.Join(t.TempDir(), "private", "validation.json")
	for range 2 {
		if err := run(t.Context(), []string{"report", path}, &out); err != nil {
			t.Fatal(err)
		}
		st, err := os.Stat(path)
		if err != nil || st.Mode().Perm() != 0600 {
			t.Fatal(st, err)
		}
		data, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		var report replay.Report
		if err = json.Unmarshal(data, &report); err != nil || report.BrokerChecks != "unverified" || len(report.Load) != 2 {
			t.Fatal(err)
		}
	}
	t.Setenv("TRADING_MODE", "live_read_only")
	out.Reset()
	if err := run(t.Context(), []string{"demo"}, &out); err != market.Permission || out.Len() != 0 {
		t.Fatal(err)
	}
}
