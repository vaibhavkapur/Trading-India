package policy_test

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/policy"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/testkit"
)

func ist(t *testing.T, s string) time.Time {
	t.Helper()
	loc := time.FixedZone("IST", 5*3600+30*60)
	v, err := time.ParseInLocation("2006-01-02 15:04:05", s, loc)
	if err != nil {
		t.Fatal(err)
	}
	return v.UTC()
}

// --- fees ---------------------------------------------------------------------------

func TestFeeEstimateForDeliveryBuy(t *testing.T) {
	fees := testkit.Fees(t)
	est := fees.Estimate("2026-11-27", "NSE", "CNC", "BUY", 2450500)
	if est == nil {
		t.Fatal("no estimate")
	}
	want := []contract.ChargeLine{
		{Code: "EXCHANGE_TXN", AmountPaise: 74},         // 0.003% of 24,505.00 = 0.735
		{Code: "SECURITIES_TXN_TAX", AmountPaise: 2451}, // 0.1%   = 24.505
		{Code: "STAMP_DUTY", AmountPaise: 368},          // 0.015% = 3.676
		{Code: "REGULATORY_FEE", AmountPaise: 2},        // 0.0001% = 0.0245 -> 0.02
		{Code: "GST", AmountPaise: 14},                  // 18% of (74 + 2) = 13.68
	}
	if !reflect.DeepEqual(est.Breakdown, want) {
		t.Fatalf("breakdown %+v", est.Breakdown)
	}
	if est.TotalPaise != 2909 || !est.Synthetic || est.ScheduleID != "synthetic-equity-cm" {
		t.Fatalf("estimate %+v", est)
	}
}

func TestFeeEstimateVariesByProductAndSide(t *testing.T) {
	fees := testkit.Fees(t)
	total := func(product, side string, turnover int64) int64 {
		est := fees.Estimate("2026-11-27", "NSE", product, side, turnover)
		if est == nil {
			t.Fatalf("no estimate for %s %s", product, side)
		}
		return est.TotalPaise
	}
	// Intraday sell of Rs 24,500.00: brokerage 7.35, exchange 0.74, STT 6.13,
	// regulatory 0.02, GST 18% of 8.11 = 1.46.
	if got := total("MIS", "SELL", 2450000); got != 735+74+613+2+146 {
		t.Fatalf("MIS SELL total %d", got)
	}
	// Brokerage is capped at Rs 20.00 on a large intraday order.
	big := fees.Estimate("2026-11-27", "NSE", "MIS", "BUY", 100_000_000)
	for _, line := range big.Breakdown {
		if line.Code == "BROKERAGE" && line.AmountPaise != 2000 {
			t.Fatalf("brokerage cap not applied: %d", line.AmountPaise)
		}
	}
	if total("CNC", "SELL", 2450500) >= total("CNC", "BUY", 2450500) {
		t.Fatal("a delivery sell carries no stamp duty, so it must cost less than the buy")
	}
	if zero := fees.Estimate("2026-11-27", "BSE", "CNC", "BUY", 0); zero == nil || zero.TotalPaise != 0 {
		t.Fatalf("zero turnover: %+v", zero)
	}
}

func TestFeeEstimateIsUnknownOutsideItsScopeOrDates(t *testing.T) {
	fees := testkit.Fees(t)
	for name, est := range map[string]*contract.ChargeEstimate{
		"before effective_from": fees.Estimate("2026-11-01", "NSE", "CNC", "BUY", 1000),
		"exchange not covered":  fees.Estimate("2026-11-27", "NFO", "MIS", "BUY", 1000),
		"product not covered":   fees.Estimate("2026-11-27", "NSE", "NRML", "BUY", 1000),
		"negative turnover":     fees.Estimate("2026-11-27", "NSE", "CNC", "BUY", -1),
	} {
		if est != nil {
			t.Errorf("%s: expected unknown (nil), got %+v", name, est)
		}
	}
	if fees.Estimate("2026-11-02", "NSE", "CNC", "BUY", 1000) == nil {
		t.Error("the schedule must apply on its first effective day")
	}
	var missing *policy.FeeSchedule
	if missing.Estimate("2026-11-27", "NSE", "CNC", "BUY", 1000) != nil {
		t.Error("a missing schedule must give no estimate")
	}
}

func TestFeeScheduleValidation(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join(testkit.Root(), "config", "fees.synthetic.v1.json"))
	if err != nil {
		t.Fatal(err)
	}
	mutate := func(fn func(map[string]any)) []byte {
		var doc map[string]any
		if err := json.Unmarshal(raw, &doc); err != nil {
			t.Fatal(err)
		}
		fn(doc)
		out, _ := json.Marshal(doc)
		return out
	}
	base, err := policy.ParseFeeSchedule(raw)
	if err != nil || !contract.ValidDigest(base.Hash) {
		t.Fatalf("base schedule: %v", err)
	}
	ended := mutate(func(d map[string]any) { d["effective_to"] = "2026-11-20" })
	if s, err := policy.ParseFeeSchedule(ended); err != nil || s.Estimate("2026-11-21", "NSE", "CNC", "BUY", 1000) != nil ||
		s.Estimate("2026-11-20", "NSE", "CNC", "BUY", 1000) == nil || s.Hash == base.Hash {
		t.Fatalf("effective_to handling is wrong: %v", err)
	}
	for name, bad := range map[string][]byte{
		"unknown field":  mutate(func(d map[string]any) { d["rate"] = 1 }),
		"schema version": mutate(func(d map[string]any) { d["schema_version"] = "0.1" }),
		"bad date":       mutate(func(d map[string]any) { d["effective_from"] = "02-11-2026" }),
		"no scope":       mutate(func(d map[string]any) { d["scope"] = map[string]any{"exchanges": []string{}, "products": []string{}} }),
		"forward reference": mutate(func(d map[string]any) {
			c := d["components"].([]any)
			d["components"] = append([]any{c[len(c)-1]}, c...)
		}),
		"unknown basis": mutate(func(d map[string]any) { d["components"].([]any)[0].(map[string]any)["basis"] = "NOTIONAL" }),
		"negative rate": mutate(func(d map[string]any) { d["components"].([]any)[0].(map[string]any)["rate_e7"] = -1 }),
	} {
		if _, err := policy.ParseFeeSchedule(bad); err == nil {
			t.Errorf("%s: schedule should have been rejected", name)
		}
	}
}

// --- bundle ----------------------------------------------------------------------------

func TestBundleValidationFailsClosed(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join(testkit.Root(), "config", "policy.v1.json"))
	if err != nil {
		t.Fatal(err)
	}
	mutate := func(fn func(map[string]any)) []byte {
		var doc map[string]any
		if err := json.Unmarshal(raw, &doc); err != nil {
			t.Fatal(err)
		}
		fn(doc)
		out, _ := json.Marshal(doc)
		return out
	}
	sub := func(d map[string]any, k string) map[string]any { return d[k].(map[string]any) }

	base, err := policy.ParseBundle(raw)
	if err != nil {
		t.Fatal(err)
	}
	changed, err := policy.ParseBundle(mutate(func(d map[string]any) { sub(d, "limits")["max_order_quantity"] = 4999 }))
	if err != nil || changed.Hash == base.Hash {
		t.Fatal("a changed limit must change the policy hash")
	}
	again, _ := policy.ParseBundle(raw)
	if again.Hash != base.Hash {
		t.Fatal("the policy hash must be stable")
	}

	for name, bad := range map[string][]byte{
		"misspelt limit":          mutate(func(d map[string]any) { sub(d, "limits")["max_order_qty"] = 1 }),
		"live mode":               mutate(func(d map[string]any) { d["allowed_modes"] = []string{"fixture", "live"} }),
		"read-only mode as trade": mutate(func(d map[string]any) { d["allowed_modes"] = []string{"live_read_only"} }),
		"no human approval":       mutate(func(d map[string]any) { sub(d, "compliance")["require_human_approval"] = false }),
		"zero limit":              mutate(func(d map[string]any) { sub(d, "limits")["max_order_notional_paise"] = 0 }),
		"zero quote age":          mutate(func(d map[string]any) { sub(d, "freshness")["max_quote_age_ms"] = 0 }),
		"empty exchanges":         mutate(func(d map[string]any) { d["allowed_exchanges"] = []string{} }),
		"bad timezone":            mutate(func(d map[string]any) { sub(d, "session")["timezone"] = "Mars/Olympus" }),
		"bad open time":           mutate(func(d map[string]any) { sub(d, "session")["open"] = "9.15am" }),
		"bad weekday":             mutate(func(d map[string]any) { sub(d, "session")["weekdays"] = []int{0} }),
		"bad holiday":             mutate(func(d map[string]any) { sub(d, "session")["holidays"] = []string{"Christmas"} }),
		"schema version":          mutate(func(d map[string]any) { d["schema_version"] = "3" }),
		"trailing data":           append(append([]byte{}, raw...), []byte(`{"x":1}`)...),
	} {
		if _, err := policy.ParseBundle(bad); err == nil {
			t.Errorf("%s: policy should have been rejected", name)
		}
	}
}

func TestPolicyRecordsItsOwnProvenanceAsUnverified(t *testing.T) {
	b := testkit.Bundle(t)
	if b.Compliance.Verified || b.Session.Verified || b.Compliance.EffectiveFrom != nil {
		t.Fatal("the prototype policy must not claim verified regulatory provenance")
	}
	if len(b.Compliance.SourceURLs) == 0 {
		t.Fatal("source URLs must be recorded")
	}
}

func TestSessionBoundariesInIST(t *testing.T) {
	b := testkit.Bundle(t)
	for _, tc := range []struct {
		at   string
		open bool
	}{
		{"2026-11-27 09:14:59", false},
		{"2026-11-27 09:15:00", true},
		{"2026-11-27 15:29:59", true},
		{"2026-11-27 15:30:00", false},
		{"2026-11-28 10:30:00", false}, // Saturday
		{"2026-11-29 10:30:00", false}, // Sunday
		{"2026-11-30 10:30:00", true},  // Monday
		{"2026-12-25 10:30:00", false}, // configured holiday
	} {
		open, why := b.SessionState(ist(t, tc.at))
		if open != tc.open {
			t.Errorf("%s IST: open=%v (%s), want %v", tc.at, open, why, tc.open)
		}
	}
	// The trading date is the IST calendar date, not the UTC one.
	if got := b.TradingDate(time.Date(2026, 11, 27, 18, 29, 59, 0, time.UTC)); got != "2026-11-27" {
		t.Errorf("23:59:59 IST is %s", got)
	}
	if got := b.TradingDate(time.Date(2026, 11, 27, 18, 30, 0, 0, time.UTC)); got != "2026-11-28" {
		t.Errorf("00:00:00 IST is %s", got)
	}
}

// --- evaluation ---------------------------------------------------------------------------

func inputs(t testing.TB) contract.DecisionInputs {
	t.Helper()
	now := testkit.Base
	isin := "INE0SYN01018"
	inst := contract.Instrument{InstrumentKey: "NSE:MERUBANK", Exchange: "NSE", Segment: "CM", Symbol: "MERUBANK",
		Series: "EQ", ISIN: &isin, Name: "Meru Bank Ltd", LotSize: 1, TickSizePaise: 5}
	q := contract.Quote{InstrumentKey: "NSE:MERUBANK", BidPaise: 245000, AskPaise: 245050, LTPPaise: 245025,
		PrevClosePaise: 243000, LowerCircuitPaise: 218700, UpperCircuitPaise: 267300,
		ExchangeTS: now.Add(-400 * time.Millisecond), ReceivedAt: now.Add(-280 * time.Millisecond),
		Source: "fixture:synthetic-quotes", Synthetic: true}
	p := testkit.Proposal(testkit.Spec{ID: "prop-eval", Instrument: inst, Quote: q, Side: "BUY", Product: "CNC",
		Quantity: 10, LimitPaise: 245050, Now: now})
	p.Evidence = nil
	return contract.DecisionInputs{
		Stage: contract.StagePreApproval, Now: now, GateMode: contract.ModeFixture, Proposal: p,
		Master:               &contract.MasterRecord{Instrument: inst, Tradable: true},
		Quote:                &q,
		Portfolio:            &contract.PortfolioSnapshot{AvailableFundsPaise: 50_000_000, HeldQuantity: 40},
		DuplicateProposalIDs: []string{},
	}
}

func violations(t *testing.T, in contract.DecisionInputs) []string {
	t.Helper()
	return policy.Evaluate(testkit.Bundle(t), testkit.Fees(t), in).Violations
}

func TestEvaluateAllowsACleanOrderAndExplainsItself(t *testing.T) {
	b, fees := testkit.Bundle(t), testkit.Fees(t)
	d := policy.Evaluate(b, fees, inputs(t))
	if d.Result != contract.ResultAllow || len(d.Violations) != 0 {
		t.Fatalf("violations %v", d.Violations)
	}
	if d.PolicyID != b.PolicyID || d.PolicyVersion != b.Version || d.PolicyHash != b.Hash || d.FeeScheduleHash != fees.Hash {
		t.Fatal("the decision must name the exact policy and fee schedule it used")
	}
	if d.Charges == nil || d.Charges.TotalPaise != 2909 || d.QuoteAgeMs == nil || *d.QuoteAgeMs != 400 {
		t.Fatalf("charges %+v, quote age %v", d.Charges, d.QuoteAgeMs)
	}
	categories := map[string]bool{}
	for _, c := range d.Checks {
		if c.Code == "" || c.Detail == "" || !c.Passed {
			t.Fatalf("check %+v", c)
		}
		categories[c.Category] = true
	}
	for _, want := range []string{"MODE", "INSTRUMENT", "ORDER", "FRESHNESS", "SESSION", "RISK", "COST", "FUNDS", "COMPLIANCE"} {
		if !categories[want] {
			t.Errorf("no %s check ran", want)
		}
	}
	// The same inputs give the same decision, byte for byte.
	first, _ := contract.MarshalJSON(d)
	second, _ := contract.MarshalJSON(policy.Evaluate(b, fees, inputs(t)))
	if string(first) != string(second) {
		t.Fatal("evaluation is not deterministic")
	}
	// And a decision survives a JSON round trip of its inputs, which is what
	// lets the audit log replay it.
	var replayed contract.DecisionInputs
	raw, _ := contract.MarshalJSON(d.Inputs)
	if err := json.Unmarshal(raw, &replayed); err != nil {
		t.Fatal(err)
	}
	third, _ := contract.MarshalJSON(policy.Evaluate(b, fees, replayed).Checks)
	original, _ := contract.MarshalJSON(d.Checks)
	if string(third) != string(original) {
		t.Fatal("a decision cannot be reproduced from its serialised inputs")
	}
}

func TestEvaluateBoundaries(t *testing.T) {
	type edit func(*contract.DecisionInputs)
	reprice := func(in *contract.DecisionInputs, qty, limit int64) {
		in.Proposal.Quantity, in.Proposal.LimitPricePaise, in.Proposal.NotionalPaise = qty, &limit, qty*limit
	}
	cases := []struct {
		name string
		edit edit
		want string // "" means the order must be allowed
	}{
		{"quote exactly at the age limit", func(in *contract.DecisionInputs) { in.Quote.ExchangeTS = in.Now.Add(-5000 * time.Millisecond) }, ""},
		{"quote 1ms over the age limit", func(in *contract.DecisionInputs) { in.Quote.ExchangeTS = in.Now.Add(-5001 * time.Millisecond) }, "QUOTE_FRESH"},
		{"quote 2s ahead of the clock", func(in *contract.DecisionInputs) { in.Quote.ExchangeTS = in.Now.Add(2 * time.Second) }, ""},
		{"quote more than 2s ahead", func(in *contract.DecisionInputs) { in.Quote.ExchangeTS = in.Now.Add(2001 * time.Millisecond) }, "QUOTE_CLOCK_SKEW"},
		{"drift of exactly 50bps", func(in *contract.DecisionInputs) { in.Proposal.ReferenceQuote.LTPPaise = 243806 }, ""}, // 1219/243806 = 49.998bps -> 50
		{"drift of 51bps", func(in *contract.DecisionInputs) { in.Proposal.ReferenceQuote.LTPPaise = 243790 }, "REFERENCE_PRICE_DRIFT"},
		{"limit 300bps from last price", func(in *contract.DecisionInputs) { reprice(in, 10, 252375) }, ""}, // 7350/245025 = 299.97bps -> 300
		{"limit 301bps from last price", func(in *contract.DecisionInputs) { reprice(in, 10, 252390) }, "LIMIT_NEAR_MARKET"},
		{"limit at the upper circuit", func(in *contract.DecisionInputs) { in.Quote.UpperCircuitPaise = 245050 }, ""},
		{"limit above the upper circuit", func(in *contract.DecisionInputs) { in.Quote.UpperCircuitPaise = 245045 }, "PRICE_WITHIN_CIRCUIT"},
		{"limit below the lower circuit", func(in *contract.DecisionInputs) { in.Quote.LowerCircuitPaise = 245055 }, "PRICE_WITHIN_CIRCUIT"},
		{"funds cover value plus charges exactly", func(in *contract.DecisionInputs) { in.Portfolio.AvailableFundsPaise = 2450500 + 2909 }, ""},
		{"funds one paisa short", func(in *contract.DecisionInputs) { in.Portfolio.AvailableFundsPaise = 2450500 + 2908 }, "SUFFICIENT_FUNDS"},
		{"funds cover value but not charges", func(in *contract.DecisionInputs) { in.Portfolio.AvailableFundsPaise = 2450500 }, "SUFFICIENT_FUNDS"},
		{"daily total exactly at the limit", func(in *contract.DecisionInputs) { in.DayNotionalPaise = 50_000_000 - 2450500 }, ""},
		{"daily total one paisa over", func(in *contract.DecisionInputs) { in.DayNotionalPaise = 50_000_000 - 2450499 }, "MAX_DAILY_NOTIONAL"},
		{"daily total overflows", func(in *contract.DecisionInputs) { in.DayNotionalPaise = 1<<63 - 1 }, "MAX_DAILY_NOTIONAL"},
		{"working buys count towards position", func(in *contract.DecisionInputs) { in.Portfolio.OpenBuyQuantity = 73 }, "MAX_POSITION_NOTIONAL"},
		{"sell everything held", func(in *contract.DecisionInputs) { in.Proposal.Side = "SELL"; reprice(in, 40, 245000) }, ""},
		{"sell one more than held", func(in *contract.DecisionInputs) { in.Proposal.Side = "SELL"; reprice(in, 41, 245000) }, "SUFFICIENT_HOLDINGS"},
		{"working sells reduce what can be sold", func(in *contract.DecisionInputs) {
			in.Proposal.Side = "SELL"
			reprice(in, 40, 245000)
			in.Portfolio.OpenSellQuantity = 1
		}, "SUFFICIENT_HOLDINGS"},
		{"one order already this second", func(in *contract.DecisionInputs) { in.OrdersLastSecond = 1 }, "ORDER_RATE_PER_SECOND"},
		{"nine orders this minute", func(in *contract.DecisionInputs) { in.OrdersLastMinute = 9 }, ""},
		{"ten orders this minute", func(in *contract.DecisionInputs) { in.OrdersLastMinute = 10 }, "ORDER_RATE_PER_MINUTE"},
		{"proposal expires this instant", func(in *contract.DecisionInputs) { in.Proposal.ExpiresAt = in.Now }, "PROPOSAL_NOT_EXPIRED"},
		{"proposal created 2s ahead", func(in *contract.DecisionInputs) {
			in.Proposal.CreatedAt = in.Now.Add(2 * time.Second)
			in.Proposal.ExpiresAt = in.Proposal.CreatedAt.Add(time.Minute)
		}, ""},
		{"no fee schedule in force", func(in *contract.DecisionInputs) {
			in.Now = time.Date(2026, 10, 30, 5, 0, 0, 0, time.UTC)
			in.Quote.ExchangeTS = in.Now
			in.Proposal.CreatedAt = in.Now
			in.Proposal.ExpiresAt = in.Now.Add(time.Minute)
		}, "CHARGES_ESTIMATED"},
		{"gate in another mode", func(in *contract.DecisionInputs) { in.GateMode = contract.ModeSandbox }, "MODE_PERMITTED"},
		{"no agent identity", func(in *contract.DecisionInputs) { in.Proposal.AgentID = "" }, "AGENT_IDENTIFIED"},
		{"lot size taken from the master, not the agent", func(in *contract.DecisionInputs) {
			in.Master.Instrument.LotSize, in.Proposal.Instrument.LotSize = 4, 4
		}, "QUANTITY_LOT_MULTIPLE"},
		{"tick size taken from the master", func(in *contract.DecisionInputs) {
			in.Master.Instrument.TickSizePaise, in.Proposal.Instrument.TickSizePaise = 100, 100
		}, "PRICE_ON_TICK"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			in := inputs(t)
			tc.edit(&in)
			got := violations(t, in)
			switch {
			case tc.want == "" && len(got) != 0:
				t.Fatalf("expected ALLOW, got %v", got)
			case tc.want != "" && (len(got) != 1 || got[0] != tc.want):
				t.Fatalf("expected exactly [%s], got %v", tc.want, got)
			}
		})
	}
}

func TestEvaluateStageSpecificChecks(t *testing.T) {
	codes := func(d contract.PolicyDecision) string {
		var out []string
		for _, c := range d.Checks {
			out = append(out, c.Code)
		}
		return strings.Join(out, " ")
	}
	b, fees := testkit.Bundle(t), testkit.Fees(t)

	pre := inputs(t)
	pre.DuplicateProposalIDs = []string{"prop-earlier"}
	d := policy.Evaluate(b, fees, pre)
	if len(d.Violations) != 1 || d.Violations[0] != "NO_DUPLICATE_PROPOSAL" || strings.Contains(codes(d), "HUMAN_APPROVAL_PRESENT") {
		t.Fatalf("pre-approval: %v", d.Violations)
	}

	exec := inputs(t)
	exec.Stage = contract.StagePreExecution
	exec.DuplicateProposalIDs = []string{"prop-earlier"} // not a pre-execution concern
	d = policy.Evaluate(b, fees, exec)
	if len(d.Violations) != 1 || d.Violations[0] != "HUMAN_APPROVAL_PRESENT" || strings.Contains(codes(d), "NO_DUPLICATE_PROPOSAL") {
		t.Fatalf("pre-execution without approval: %v", d.Violations)
	}
	exec.Approval = &contract.ApprovalRef{ApprovalID: "apr_000001", ApproverID: "demo-user"}
	if d = policy.Evaluate(b, fees, exec); d.Result != contract.ResultAllow {
		t.Fatalf("pre-execution with approval: %v", d.Violations)
	}
}

func TestEvaluateReportsEveryViolationNotJustTheFirst(t *testing.T) {
	in := inputs(t)
	in.KillSwitch = true
	in.Quote = nil
	in.QuoteError = "quote feed is down"
	in.Portfolio = nil
	in.Master = nil
	in.OrdersLastSecond = 5
	got := violations(t, in)
	want := []string{"KILL_SWITCH_OFF", "INSTRUMENT_KNOWN", "QUOTE_AVAILABLE", "PORTFOLIO_AVAILABLE", "ORDER_RATE_PER_SECOND"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
	d := policy.Evaluate(testkit.Bundle(t), testkit.Fees(t), in)
	if d.QuoteAgeMs != nil {
		t.Fatal("quote age must be null, not zero, when there is no quote")
	}
}
