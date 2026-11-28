package contract_test

import (
	"context"
	"path/filepath"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/adapters"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/engine"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/policy"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/sandbox"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/scenarios"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/sources"
)

func fixturesDir() string {
	return filepath.Join("..", "..", "fixtures")
}

func TestFixtureSchemaCompatibility(t *testing.T) {
	reg, err := sources.LoadFromFile(filepath.Join(fixturesDir(), "sources", "register.json"))
	if err != nil {
		t.Fatalf("source register fixture failed validation: %v", err)
	}
	for _, b := range domain.ValidBrokers() {
		if _, err := reg.Capabilities(b); err != nil {
			t.Fatalf("missing capability entry for broker %s: %v", b, err)
		}
	}

	ps := policy.NewStore(720 * time.Hour)
	loaded, err := ps.LoadDir(filepath.Join(fixturesDir(), "policies"))
	if err != nil {
		t.Fatalf("policy fixtures failed validation: %v", err)
	}
	if len(loaded) < 3 {
		t.Fatalf("expected >= 3 policy fixtures, got %d", len(loaded))
	}
	for _, p := range loaded {
		if err := reg.ValidateSourceRefs(p.SourceIDs); err != nil {
			t.Fatalf("policy %s has broken source_id reference: %v", p.ID, err)
		}
	}

	if _, err := adapters.LoadFixtureAuth(filepath.Join(fixturesDir(), "auth", "sessions.json")); err != nil {
		t.Fatalf("auth fixtures failed validation: %v", err)
	}
	if _, err := adapters.LoadFixtureInstruments(filepath.Join(fixturesDir(), "instruments", "instruments.json")); err != nil {
		t.Fatalf("instrument fixtures failed validation: %v", err)
	}
}

func TestUnsupportedCapabilitiesAndModeBoundaries(t *testing.T) {
	now := scenarios.FixedEvalTime
	eng, err := scenarios.BuildFixtureEngine(fixturesDir(), now, "")
	if err != nil {
		t.Fatalf("build engine: %v", err)
	}
	ctx := context.Background()

	// 1. Groww does not support OPT in capability matrix -> ERR_UNSUPPORTED_CAPABILITY.
	growwOpt := scenarios.BaseValidOrder(now, "ct-groww-opt", domain.BrokerGroww, "acct_fix_groww_01", "ent-ct-1", "198.51.100.12", domain.ActionPlace)
	growwOpt.Segment = domain.SegmentOPT
	growwOpt.InstrumentID = "im1:NSE:OPT:OPTIDX:sym-FIXINDEX:2026-12-31:24000:CE"
	growwOpt.Symbol = "FIXINDEX"
	growwOpt.Quantity = 75
	dec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: growwOpt})
	if dec.Verdict != domain.VerdictDeny || !dec.HasErrorCode(domain.CodeUnsupportedCapability) {
		t.Fatalf("expected ERR_UNSUPPORTED_CAPABILITY for Groww OPT, got verdict=%s codes=%v", dec.Verdict, dec.ErrorCodes)
	}

	// 2. Zerodha, Groww, Dhan in sandbox mode must fail closed with ERR_SANDBOX_UNSUPPORTED.
	for _, b := range []struct {
		broker domain.Broker
		acct   string
		ip     string
	}{
		{domain.BrokerZerodha, "acct_fix_zerodha_01", "198.51.100.10"},
		{domain.BrokerGroww, "acct_fix_groww_01", "198.51.100.12"},
		{domain.BrokerDhan, "acct_fix_dhan_01", "198.51.100.13"},
	} {
		ord := scenarios.BaseValidOrder(now, "ct-sbx-"+string(b.broker), b.broker, b.acct, "ent-sbx-"+string(b.broker), b.ip, domain.ActionPlace)
		ord.Mode = domain.ModeSandbox
		d := eng.Evaluate(ctx, engine.EvaluateRequest{Order: ord, Dispatch: true})
		if d.Verdict != domain.VerdictDeny || !d.HasErrorCode(domain.CodeSandboxUnsupported) {
			t.Errorf("broker %s sandbox: expected ERR_SANDBOX_UNSUPPORTED, got verdict=%s codes=%v", b.broker, d.Verdict, d.ErrorCodes)
		}
	}

	// 3. Sandbox dispatcher host allowlist rejects production hosts.
	if _, err := sandbox.NewDispatcher(sandbox.Config{
		NetworkEnabled:    true,
		UpstoxSandboxBase: "https://api.upstox.com",
	}); domain.CodeOf(err) != domain.CodePermissionDenied {
		t.Fatalf("expected production host to be rejected by sandbox allowlist, got %v", err)
	}

	// 4. live_read_only blocks all writes with ERR_WRITE_BLOCKED_IN_MODE.
	roOrd := scenarios.BaseValidOrder(now, "ct-readonly", domain.BrokerZerodha, "acct_fix_readonly_01", "ent-ct-ro", "198.51.100.10", domain.ActionPlace)
	roOrd.Mode = domain.ModeLiveReadOnly
	roDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: roOrd, Dispatch: true})
	if roDec.Verdict != domain.VerdictDeny || !roDec.HasErrorCode(domain.CodeWriteBlockedInMode) {
		t.Fatalf("expected ERR_WRITE_BLOCKED_IN_MODE in live_read_only, got verdict=%s codes=%v", roDec.Verdict, roDec.ErrorCodes)
	}

	// 5. Unknown static_ip_verified fails closed (never coerced to true).
	unkIP := scenarios.BaseValidOrder(now, "ct-unk-ip", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-ct-ip", "198.51.100.10", domain.ActionPlace)
	unkIP.StaticIPVerified = domain.TriUnknown
	unkIPDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: unkIP})
	if unkIPDec.Verdict != domain.VerdictDeny || !unkIPDec.HasErrorCode(domain.CodeStaticIPRequired) {
		t.Fatalf("expected ERR_STATIC_IP_REQUIRED for unknown static_ip_verified, got verdict=%s codes=%v", unkIPDec.Verdict, unkIPDec.ErrorCodes)
	}

	// 6. Inactive instrument, bad tick size, bad lot size, and stale observation fail closed.
	suspOrd := scenarios.BaseValidOrder(now, "ct-susp", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-ct-susp", "198.51.100.10", domain.ActionPlace)
	suspOrd.InstrumentID = "im1:NSE:CASH:EQ:isin-INE000A01099:::"
	suspOrd.Symbol = "FIXSUSP"
	suspDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: suspOrd})
	if !suspDec.HasErrorCode(domain.CodeInstrumentInactive) {
		t.Fatalf("expected ERR_INSTRUMENT_INACTIVE, got %v", suspDec.ErrorCodes)
	}

	badTick := scenarios.BaseValidOrder(now, "ct-badtick", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-ct-tick", "198.51.100.10", domain.ActionPlace)
	p := domain.Paise(245053) // not divisible by 5 paise
	badTick.PricePaise = &p
	tickDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: badTick})
	if !tickDec.HasErrorCode(domain.CodePriceTickInvalid) {
		t.Fatalf("expected ERR_PRICE_TICK_INVALID, got %v", tickDec.ErrorCodes)
	}

	badLot := scenarios.BaseValidOrder(now, "ct-badlot", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-ct-lot", "198.51.100.10", domain.ActionPlace)
	badLot.Segment = domain.SegmentOPT
	badLot.InstrumentID = "im1:NSE:OPT:OPTIDX:sym-FIXINDEX:2026-12-31:24000:CE"
	badLot.Symbol = "FIXINDEX"
	badLot.Quantity = 50 // lot_units is 75
	lotDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: badLot})
	if !lotDec.HasErrorCode(domain.CodeLotSizeInvalid) {
		t.Fatalf("expected ERR_LOT_SIZE_INVALID, got %v", lotDec.ErrorCodes)
	}

	staleOrd := scenarios.BaseValidOrder(now, "ct-stale-obs", domain.BrokerZerodha, "acct_fix_zerodha_01", "ent-ct-stale", "198.51.100.10", domain.ActionPlace)
	staleOrd.ObservedAt = now.Add(-15 * time.Minute)
	staleDec := eng.Evaluate(ctx, engine.EvaluateRequest{Order: staleOrd})
	if !staleDec.HasErrorCode(domain.CodeStaleInput) {
		t.Fatalf("expected ERR_STALE_INPUT, got %v", staleDec.ErrorCodes)
	}
}
