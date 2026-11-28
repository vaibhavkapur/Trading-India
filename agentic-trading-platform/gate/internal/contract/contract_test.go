package contract_test

import (
	"bytes"
	"encoding/json"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/testkit"
)

func ptr[T any](v T) *T { return &v }

func baseProposal() contract.OrderProposal {
	created := time.Date(2026, 11, 27, 5, 0, 0, 0, time.UTC)
	p := contract.OrderProposal{
		SchemaVersion: "1.0", ProposalID: "prop-vector-1", IntentID: "int-vector-1", CorrelationID: "cor-vector-1",
		AccountID: "PAPER-0001", PrincipalID: "demo-user", AgentID: "atp-agent", Mode: "fixture",
		Instrument: contract.Instrument{
			InstrumentKey: "NSE:MERUBANK", Exchange: "NSE", Segment: "CM", Symbol: "MERUBANK", Series: "EQ",
			ISIN: ptr("INE0SYN01018"), Name: "Meru Bank Ltd", LotSize: 1, TickSizePaise: 5,
		},
		Side: "BUY", Product: "CNC", OrderType: "LIMIT", Validity: "DAY", Quantity: 10,
		LimitPricePaise: ptr(int64(245050)), PriceBasis: "TOUCH", NotionalPaise: 2450500,
		ReferenceQuote: contract.QuoteRef{
			BidPaise: 245000, AskPaise: 245050, LTPPaise: 245025,
			ExchangeTS: created.Add(-400 * time.Millisecond), ReceivedAt: created.Add(-280 * time.Millisecond),
			Source: "fixture:synthetic-quotes",
		},
		Evidence:  json.RawMessage(`{"schema_version":"1.0","summary":"vector"}`),
		CreatedAt: created, ExpiresAt: created.Add(5 * time.Minute),
	}
	p.EvidenceDigest = contract.Digest(p.Evidence)
	p.TermsHash = contract.ComputeTermsHash(&p)
	return p
}

func seal(p *contract.OrderProposal) {
	p.EvidenceDigest = contract.Digest(p.Evidence)
	p.TermsHash = contract.ComputeTermsHash(p)
}

// The canonical form is written out in full here, so a change to the hashed
// fields or their order fails this test rather than silently changing hashes.
func TestTermsCanonicalFormIsPinned(t *testing.T) {
	p := baseProposal()
	want := strings.Join([]string{
		"atp-india.terms.v1",
		"proposal_id=prop-vector-1",
		"intent_id=int-vector-1",
		"account_id=PAPER-0001",
		"principal_id=demo-user",
		"agent_id=atp-agent",
		"mode=fixture",
		"instrument_key=NSE:MERUBANK",
		"exchange=NSE",
		"segment=CM",
		"symbol=MERUBANK",
		"isin=INE0SYN01018",
		"lot_size=1",
		"tick_size_paise=5",
		"side=BUY",
		"product=CNC",
		"order_type=LIMIT",
		"validity=DAY",
		"quantity=10",
		"limit_price_paise=245050",
		"notional_paise=2450500",
		"reference_ltp_paise=245025",
		"reference_quote_ts_ms=1795755599600",
		"evidence_digest=" + contract.Digest([]byte(`{"schema_version":"1.0","summary":"vector"}`)),
		"supersedes=none",
		"expires_at_ms=1795755900000",
	}, "\n")
	if got := contract.TermsCanonical(&p); got != want {
		t.Fatalf("canonical form changed:\n%s", got)
	}
	if !contract.ValidDigest(p.TermsHash) {
		t.Fatalf("hash %q is malformed", p.TermsHash)
	}
}

func TestEveryExecutableTermChangesTheHash(t *testing.T) {
	base := baseProposal()
	changes := map[string]func(*contract.OrderProposal){
		"proposal_id":    func(p *contract.OrderProposal) { p.ProposalID = "prop-vector-2" },
		"intent_id":      func(p *contract.OrderProposal) { p.IntentID = "int-other" },
		"account_id":     func(p *contract.OrderProposal) { p.AccountID = "PAPER-0002" },
		"principal_id":   func(p *contract.OrderProposal) { p.PrincipalID = "other-user" },
		"agent_id":       func(p *contract.OrderProposal) { p.AgentID = "other-agent" },
		"mode":           func(p *contract.OrderProposal) { p.Mode = "sandbox" },
		"instrument_key": func(p *contract.OrderProposal) { p.Instrument.InstrumentKey = "BSE:MERUBANK" },
		"exchange":       func(p *contract.OrderProposal) { p.Instrument.Exchange = "BSE" },
		"segment":        func(p *contract.OrderProposal) { p.Instrument.Segment = "FO" },
		"symbol":         func(p *contract.OrderProposal) { p.Instrument.Symbol = "MERUSTEEL" },
		"isin":           func(p *contract.OrderProposal) { p.Instrument.ISIN = ptr("INE0SYN02016") },
		"isin null":      func(p *contract.OrderProposal) { p.Instrument.ISIN = nil },
		"lot_size":       func(p *contract.OrderProposal) { p.Instrument.LotSize = 550 },
		"tick_size":      func(p *contract.OrderProposal) { p.Instrument.TickSizePaise = 1 },
		"side":           func(p *contract.OrderProposal) { p.Side = "SELL" },
		"product":        func(p *contract.OrderProposal) { p.Product = "MIS" },
		"order_type":     func(p *contract.OrderProposal) { p.OrderType = "MARKET" },
		"validity":       func(p *contract.OrderProposal) { p.Validity = "IOC" },
		"quantity":       func(p *contract.OrderProposal) { p.Quantity = 11 },
		"limit price":    func(p *contract.OrderProposal) { p.LimitPricePaise = ptr(int64(245055)) },
		"limit null":     func(p *contract.OrderProposal) { p.LimitPricePaise = nil },
		"notional":       func(p *contract.OrderProposal) { p.NotionalPaise++ },
		"reference ltp":  func(p *contract.OrderProposal) { p.ReferenceQuote.LTPPaise++ },
		"reference time": func(p *contract.OrderProposal) {
			p.ReferenceQuote.ExchangeTS = p.ReferenceQuote.ExchangeTS.Add(time.Millisecond)
		},
		"evidence digest": func(p *contract.OrderProposal) { p.EvidenceDigest = contract.Digest([]byte("other")) },
		"supersedes":      func(p *contract.OrderProposal) { p.Supersedes = ptr("prop-vector-0") },
		"expiry":          func(p *contract.OrderProposal) { p.ExpiresAt = p.ExpiresAt.Add(time.Millisecond) },
	}
	seen := map[string]string{base.TermsHash: "base"}
	for name, change := range changes {
		p := base
		change(&p)
		h := contract.ComputeTermsHash(&p)
		if prior, dup := seen[h]; dup {
			t.Errorf("changing %s gives the same hash as %s", name, prior)
		}
		seen[h] = name
	}
	// Fields that are display-only must not affect the hash.
	p := base
	p.Instrument.Name, p.Instrument.Series, p.PriceBasis, p.CorrelationID = "Renamed", "BE", "USER_LIMIT", "cor-other"
	p.CreatedAt = p.CreatedAt.Add(time.Second)
	if contract.ComputeTermsHash(&p) != base.TermsHash {
		t.Error("a non-executable field changed the hash")
	}
}

func TestValidateProposal(t *testing.T) {
	ok := baseProposal()
	if e := contract.ValidateProposal(&ok); e != nil {
		t.Fatalf("base proposal rejected: %v", e)
	}
	market := baseProposal()
	market.OrderType, market.LimitPricePaise, market.NotionalPaise = "MARKET", nil, 10*245050
	seal(&market)
	if e := contract.ValidateProposal(&market); e != nil {
		t.Fatalf("market proposal rejected: %v", e)
	}
	marketSell := market
	marketSell.Side, marketSell.NotionalPaise = "SELL", 10*245000 // valued at the bid
	seal(&marketSell)
	if e := contract.ValidateProposal(&marketSell); e != nil {
		t.Fatalf("market sell rejected: %v", e)
	}

	cases := map[string]struct {
		edit func(*contract.OrderProposal)
		code string
	}{
		"schema":            {func(p *contract.OrderProposal) { p.SchemaVersion = "2.0" }, contract.CodeSchemaUnsupported},
		"empty proposal id": {func(p *contract.OrderProposal) { p.ProposalID = "" }, contract.CodeInvalidField},
		"id with equals":    {func(p *contract.OrderProposal) { p.AccountID = "a=b" }, contract.CodeInvalidField},
		"id with newline":   {func(p *contract.OrderProposal) { p.AgentID = "a\nb" }, contract.CodeInvalidField},
		"id too long":       {func(p *contract.OrderProposal) { p.IntentID = strings.Repeat("x", 97) }, contract.CodeInvalidField},
		"lowercase symbol": {func(p *contract.OrderProposal) {
			p.Instrument.Symbol, p.Instrument.InstrumentKey = "merubank", "NSE:merubank"
		}, contract.CodeInvalidField},
		"bad isin":            {func(p *contract.OrderProposal) { p.Instrument.ISIN = ptr("SHORT") }, contract.CodeInvalidField},
		"zero lot":            {func(p *contract.OrderProposal) { p.Instrument.LotSize = 0 }, contract.CodeInvalidField},
		"unknown mode":        {func(p *contract.OrderProposal) { p.Mode = "live" }, contract.CodeInvalidField},
		"unknown product":     {func(p *contract.OrderProposal) { p.Product = "BO" }, contract.CodeInvalidField},
		"unknown order type":  {func(p *contract.OrderProposal) { p.OrderType = "SL-M" }, contract.CodeInvalidField},
		"limit without price": {func(p *contract.OrderProposal) { p.LimitPricePaise = nil }, contract.CodeInvalidField},
		"negative price":      {func(p *contract.OrderProposal) { p.LimitPricePaise = ptr(int64(-5)) }, contract.CodeInvalidField},
		"market with price":   {func(p *contract.OrderProposal) { p.OrderType = "MARKET" }, contract.CodeInvalidField},
		"overflow":            {func(p *contract.OrderProposal) { p.Quantity = math.MaxInt64 / 2 }, contract.CodeInvalidField},
		"notional":            {func(p *contract.OrderProposal) { p.NotionalPaise-- }, contract.CodeNotionalMismatch},
		"no reference quote":  {func(p *contract.OrderProposal) { p.ReferenceQuote = contract.QuoteRef{} }, contract.CodeInvalidField},
		"null evidence":       {func(p *contract.OrderProposal) { p.Evidence = json.RawMessage(`null`) }, contract.CodeInvalidField},
		"invalid evidence":    {func(p *contract.OrderProposal) { p.Evidence = json.RawMessage(`{"a":`) }, contract.CodeInvalidField},
		"evidence digest": {func(p *contract.OrderProposal) {
			p.Evidence = json.RawMessage(`{"schema_version":"1.0","summary":"vector" }`)
		}, contract.CodeEvidenceDigest},
		"malformed digest": {func(p *contract.OrderProposal) { p.EvidenceDigest = "md5:abc" }, contract.CodeInvalidField},
		"terms hash":       {func(p *contract.OrderProposal) { p.TermsHash = contract.Digest([]byte("x")) }, contract.CodeTermsHashMismatch},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			p := baseProposal()
			tc.edit(&p)
			e := contract.ValidateProposal(&p)
			if e == nil || e.Code != tc.code {
				t.Fatalf("want %s, got %v", tc.code, e)
			}
		})
	}
}

func TestFormatINRUsesIndianGrouping(t *testing.T) {
	for paise, want := range map[int64]string{
		0:             "₹0.00",
		5:             "₹0.05",
		99:            "₹0.99",
		100:           "₹1.00",
		99999:         "₹999.99",
		100000:        "₹1,000.00",
		2450500:       "₹24,505.00",
		10000000:      "₹1,00,000.00",
		1234567890:    "₹1,23,45,678.90",
		100000000000:  "₹1,00,00,00,000.00",
		-2909:         "-₹29.09",
		-10000000:     "-₹1,00,000.00",
		math.MinInt64: "-₹92,23,37,20,36,85,47,758.08",
		math.MaxInt64: "₹92,23,37,20,36,85,47,758.07",
	} {
		if got := contract.FormatINR(paise); got != want {
			t.Errorf("FormatINR(%d) = %q, want %q", paise, got, want)
		}
	}
}

func TestCheckedArithmetic(t *testing.T) {
	if _, ok := contract.MulCheck(math.MaxInt64, 2); ok {
		t.Error("MulCheck missed an overflow")
	}
	if _, ok := contract.MulCheck(math.MinInt64, -1); ok {
		t.Error("MulCheck missed MinInt64 * -1")
	}
	// Quantities and prices are never negative, so a negative operand is
	// reported as an error rather than multiplied.
	if _, ok := contract.MulCheck(-7, 6); ok {
		t.Error("MulCheck accepted a negative operand")
	}
	if v, ok := contract.MulCheck(7, 6); !ok || v != 42 {
		t.Errorf("MulCheck(7,6) = %d %v", v, ok)
	}
	if v, ok := contract.MulCheck(0, math.MaxInt64); !ok || v != 0 {
		t.Errorf("MulCheck(0,max) = %d %v", v, ok)
	}
	if _, ok := contract.AddCheck(math.MaxInt64, 1); ok {
		t.Error("AddCheck missed an overflow")
	}
	if _, ok := contract.AddCheck(math.MinInt64, -1); ok {
		t.Error("AddCheck missed an underflow")
	}
	for _, tc := range []struct{ a, b, d, want int64 }{
		{5, 1, 10, 1},  // 0.5 rounds up
		{4, 1, 10, 0},  // 0.4 rounds down
		{15, 1, 10, 2}, // 1.5 rounds up
		{2450500, 10000, 10_000_000, 2451},
		{2450500, 300, 10_000_000, 74},
		{math.MaxInt64, 10, 10, math.MaxInt64}, // intermediate product exceeds int64
	} {
		if got, ok := contract.MulDivHalfUp(tc.a, tc.b, tc.d); !ok || got != tc.want {
			t.Errorf("MulDivHalfUp(%d,%d,%d) = %d %v, want %d", tc.a, tc.b, tc.d, got, ok, tc.want)
		}
	}
	if _, ok := contract.MulDivHalfUp(1, 1, 0); ok {
		t.Error("division by zero must be reported")
	}
	if _, ok := contract.MulDivHalfUp(math.MaxInt64, math.MaxInt64, 1); ok {
		t.Error("a result that does not fit must be reported")
	}
}

func TestMarshalJSONDoesNotEscapeHTML(t *testing.T) {
	raw, err := contract.MarshalJSON(map[string]string{"k": "a<b>&c ₹"})
	if err != nil {
		t.Fatal(err)
	}
	if string(raw) != `{"k":"a<b>&c ₹"}` {
		t.Fatalf("got %s", raw)
	}
}

func TestErrorEnvelope(t *testing.T) {
	e := contract.E(409, contract.CodeTermsChanged, "changed %d", 3).With("field", "quantity")
	raw, _ := contract.MarshalJSON(e)
	if string(raw) != `{"code":"TERMS_CHANGED","message":"changed 3","details":{"field":"quantity"}}` {
		t.Fatalf("got %s", raw)
	}
	if e.Error() != "TERMS_CHANGED: changed 3" || e.Status != 409 {
		t.Fatalf("got %q %d", e.Error(), e.Status)
	}
}

// --- cross-language vectors -------------------------------------------------------

type termsVector struct {
	Name      string                 `json:"name"`
	Proposal  contract.OrderProposal `json:"proposal"`
	Canonical string                 `json:"canonical"`
	TermsHash string                 `json:"terms_hash"`
}

type evidenceVector struct {
	Name          string          `json:"name"`
	Evidence      json.RawMessage `json:"evidence"`
	CanonicalJSON string          `json:"canonical_json"`
	Digest        string          `json:"digest"`
}

type vectorFile struct {
	SchemaVersion   string           `json:"schema_version"`
	Synthetic       bool             `json:"synthetic"`
	Domain          string           `json:"domain"`
	Note            string           `json:"note"`
	Vectors         []termsVector    `json:"vectors"`
	EvidenceVectors []evidenceVector `json:"evidence_vectors"`
}

func buildVectors(t *testing.T) vectorFile {
	t.Helper()
	add := func(name string, edit func(*contract.OrderProposal)) termsVector {
		p := baseProposal()
		p.ProposalID = "prop-" + name
		edit(&p)
		seal(&p)
		return termsVector{Name: name, Proposal: p, Canonical: contract.TermsCanonical(&p), TermsHash: p.TermsHash}
	}
	out := vectorFile{
		SchemaVersion: "1.0", Synthetic: true, Domain: contract.TermsDomain,
		Note: "Generated by the Go contract tests (UPDATE_VECTORS=1). The Python tests recompute every hash and " +
			"canonical JSON string independently; both suites fail if the two implementations disagree.",
		Vectors: []termsVector{
			add("limit-buy-cnc", func(p *contract.OrderProposal) {}),
			add("limit-sell-mis", func(p *contract.OrderProposal) {
				p.Side, p.Product, p.LimitPricePaise, p.NotionalPaise = "SELL", "MIS", ptr(int64(245000)), 2450000
			}),
			add("market-no-limit", func(p *contract.OrderProposal) {
				p.OrderType, p.LimitPricePaise, p.PriceBasis = "MARKET", nil, "NONE"
			}),
			add("derivative-null-isin", func(p *contract.OrderProposal) {
				p.Instrument = contract.Instrument{
					InstrumentKey: "NFO:MERUBANK26DECFUT", Exchange: "NFO", Segment: "FO", Symbol: "MERUBANK26DECFUT",
					Series: "FUT", ISIN: nil, Name: "Meru Bank Ltd Dec 2026 Future", LotSize: 550, TickSizePaise: 5,
				}
				p.Quantity, p.LimitPricePaise, p.NotionalPaise = 550, ptr(int64(246560)), 550*246560
			}),
			add("supersedes-earlier", func(p *contract.OrderProposal) { p.Supersedes = ptr("prop-limit-buy-cnc") }),
			add("large-values", func(p *contract.OrderProposal) {
				p.Quantity, p.LimitPricePaise, p.NotionalPaise = 4_000_000, ptr(int64(999_999_995)), 4_000_000*999_999_995
			}),
			add("fractional-second-times", func(p *contract.OrderProposal) {
				p.ReferenceQuote.ExchangeTS = time.Date(2026, 11, 27, 5, 0, 0, 123_000_000, time.UTC)
				p.ExpiresAt = time.Date(2026, 11, 27, 5, 4, 59, 999_000_000, time.UTC)
			}),
			add("ampersand-symbol", func(p *contract.OrderProposal) {
				p.Instrument.Symbol, p.Instrument.InstrumentKey = "M&M-X", "NSE:M&M-X"
			}),
		},
	}
	for _, ev := range []struct{ name, raw string }{
		{"key-order", `{"zeta":1,"alpha":{"b":2,"a":[3,2,1]},"mid":null}`},
		{"unicode-and-markup", `{"summary":"Price ₹2,450.50 <b>bold</b> & \"quoted\" नमस्ते","ok":true}`},
		{"escapes", `{"text":"line1\nline2\ttab \\ slash / \u0001"}`},
		{"integers-only", `{"paise":245050,"negative":-5,"big":9007199254740993,"zero":0}`},
		{"empty-containers", `{"list":[],"object":{},"string":""}`},
		// Go's encoder always escapes U+2028 and U+2029; Python's does not
		// unless told to. This vector pins the two together.
		{"line-separators", `{"text":"a\u2028b\u2029c","key\u2028":1}`},
		{"astral-and-controls", `{"emoji":"\ud83d\ude00","del":"\u007f","nul":"\u0000","bs":"\b\f\r"}`},
	} {
		dec := json.NewDecoder(strings.NewReader(ev.raw))
		dec.UseNumber()
		var generic any
		if err := dec.Decode(&generic); err != nil {
			t.Fatalf("%s: %v", ev.name, err)
		}
		canonical, err := contract.MarshalJSON(generic)
		if err != nil {
			t.Fatal(err)
		}
		out.EvidenceVectors = append(out.EvidenceVectors, evidenceVector{
			Name: ev.name, Evidence: json.RawMessage(ev.raw), CanonicalJSON: string(canonical), Digest: contract.Digest(canonical),
		})
	}
	return out
}

func TestCrossLanguageVectorsAreCurrent(t *testing.T) {
	path := filepath.Join(testkit.FixturesDir(), "contracts", "terms_hash_vectors.json")
	want := buildVectors(t)
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", "  ")
	if err := enc.Encode(want); err != nil {
		t.Fatal(err)
	}
	if os.Getenv("UPDATE_VECTORS") == "1" {
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, buf.Bytes(), 0o644); err != nil {
			t.Fatal(err)
		}
		t.Logf("wrote %s", path)
		return
	}
	got, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read vectors (run with UPDATE_VECTORS=1 to create them): %v", err)
	}
	if !bytes.Equal(got, buf.Bytes()) {
		t.Fatal("fixtures/contracts/terms_hash_vectors.json is out of date; run the contract tests with UPDATE_VECTORS=1 and review the diff")
	}

	// Independently of how the file was produced, every vector must verify.
	var file vectorFile
	if err := json.Unmarshal(got, &file); err != nil {
		t.Fatal(err)
	}
	for _, v := range file.Vectors {
		p := v.Proposal
		if contract.TermsCanonical(&p) != v.Canonical || contract.ComputeTermsHash(&p) != v.TermsHash || p.TermsHash != v.TermsHash {
			t.Errorf("vector %s does not verify", v.Name)
		}
		if contract.Digest([]byte(v.Canonical)) != v.TermsHash {
			t.Errorf("vector %s: hash is not sha256 of the canonical form", v.Name)
		}
	}
	for _, v := range file.EvidenceVectors {
		if contract.Digest([]byte(v.CanonicalJSON)) != v.Digest {
			t.Errorf("evidence vector %s does not verify", v.Name)
		}
	}
}
