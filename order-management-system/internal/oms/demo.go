package oms

import (
	"context"
	"crypto/sha256"
	"fmt"
	"reflect"
	"runtime"
	"time"

	"trading-india/oms/fixtures"
)

type Step struct {
	Receipt  *SandboxReceipt `json:"receipt,omitempty"`
	Op       string          `json:"op"`
	Command  *Command        `json:"command,omitempty"`
	Evidence *Evidence       `json:"evidence,omitempty"`
	Expect   string          `json:"expect,omitempty"`
	Error    Fault           `json:"error,omitempty"`
}
type Outcome struct {
	Step    int    `json:"step"`
	Op      string `json:"op"`
	OrderID string `json:"order_id,omitempty"`
	Result  string `json:"result"`
}
type Report struct {
	Checks          map[string]bool `json:"checks"`
	Version         int             `json:"version"`
	Mode            string          `json:"mode"`
	Effective       string          `json:"effective_date"`
	FixtureSHA      string          `json:"workload_sha256"`
	Outcomes        []Outcome       `json:"outcomes"`
	Orders          []Order         `json:"orders"`
	Outbox          []Work          `json:"outstanding"`
	ReplayIdentical bool            `json:"replay_identical"`
	Duration        int64           `json:"workload_duration_us"`
	Environment     string          `json:"environment"`
	Assumptions     []string        `json:"assumptions"`
}

func Demo(ctx context.Context, s *Store) (Report, error) {
	var script struct {
		Version int    `json:"version"`
		Steps   []Step `json:"steps"`
	}
	var report Report
	if Decode(fixtures.Lifecycle, &script) != nil || script.Version != 1 {
		return report, Invalid
	}
	// A fixed ingestion clock makes repeated runs byte-comparable except timing.
	previous := s.Now
	defer func() { s.Now = previous }()
	tick := Observation.Add(2 * time.Minute)
	s.Now = func() time.Time { tick = tick.Add(time.Millisecond); return tick }
	report = Report{Version: 1, Mode: "fixture", Effective: Day, FixtureSHA: fmt.Sprintf("%x", sha256.Sum256(fixtures.Lifecycle)), Environment: runtime.Version() + " " + runtime.GOOS + "/" + runtime.GOARCH + " " + s.Backend, Assumptions: []string{"Cash limit DELIVERY orders on the synthetic 2026-11-27 session.", "Integer paise and instrument lot units. Unknown cumulative quantity is null.", "No remote broker tests or account entitlements verified.", "Sequential fixed script; seed is the embedded workload digest. Timing includes durable local commits."}}
	start := time.Now()
	for i, step := range script.Steps {
		var o Order
		var err error
		r := Outcome{Step: i + 1, Op: step.Op, Result: "ok"}
		switch step.Op {
		case "receipt":
			r.OrderID = step.Receipt.OrderID
			o, err = s.AcceptReceipt(ctx, *step.Receipt)
		case "command":
			r.OrderID = step.Command.OrderID
			o, err = s.Submit(ctx, *step.Command)
		case "evidence":
			r.OrderID = step.Evidence.OrderID
			o, err = s.Ingest(ctx, *step.Evidence)
		case "dispatch":
			var worked bool
			worked, err = s.Dispatch(ctx)
			if err == nil && !worked {
				err = Missing
			}
		case "claim":
			var c *Command
			c, err = s.Claim(ctx)
			if err == nil && c == nil {
				err = Missing
			}
		default:
			err = Invalid
		}
		if err != nil {
			r.Result = string(Code(err))
		} else if o.ID != "" {
			r.Result = o.Status
		}
		if (err != nil && (step.Error == "" || Code(err) != step.Error)) || (err == nil && step.Error != "") || (step.Expect != "" && r.Result != step.Expect) {
			return report, fmt.Errorf("step %d (%s): got %s", i+1, step.Op, r.Result)
		}
		report.Outcomes = append(report.Outcomes, r)
	}
	report.Duration = time.Since(start).Microseconds()
	before, e := s.Orders(ctx)
	if e != nil {
		return report, e
	}
	if _, e = s.Replay(ctx, true); e != nil {
		return report, e
	}
	report.Orders, e = s.Orders(ctx)
	if e != nil {
		return report, e
	}
	report.ReplayIdentical = reflect.DeepEqual(before, report.Orders)
	if !report.ReplayIdentical {
		return report, Conflict
	}
	index := map[string]Order{}
	for _, o := range report.Orders {
		index[o.ID] = o
	}
	partial, race := index["ORD-101"], index["ORD-102"]
	report.Checks = map[string]bool{
		"partial_then_cancel":   partial.Status == "CANCELED" && partial.Confirmed == 5,
		"duplicate_fill":        partial.Confirmed == 5 && partial.Revision == 5,
		"fill_wins_cancel_race": race.Status == "COMPLETE" && race.Confirmed == 20 && race.Pending == nil,
		"identical_rebuild":     report.ReplayIdentical,
		"invalid_lot":           report.Outcomes[0].Result == string(Invalid), "invalid_tick": report.Outcomes[1].Result == string(Invalid),
		"unknown_preserved": index["ORD-104"].Status == "UNKNOWN" && index["ORD-104"].Cumulative == nil,
	}
	for check, passed := range report.Checks {
		if !passed {
			return report, fmt.Errorf("fixture check failed: %s", check)
		}
	}
	report.Outbox, e = s.Outstanding(ctx)
	return report, e
}
