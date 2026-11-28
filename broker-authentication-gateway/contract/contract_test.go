package contract_test

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	. "github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

var update = flag.Bool("update", false, "rewrite the golden contract documents in fixtures/contracts")

var t0 = time.Date(2026, 11, 30, 4, 0, 0, 0, time.UTC)

func ptr[T any](v T) *T { return &v }

func sha(c byte) string { return strings.Repeat(string(c), 64) }

func goodAccount() BrokerAccountRef {
	return BrokerAccountRef{SchemaVersion: SchemaBrokerAccountRef, ID: AccountID(BrokerUpstox, ModeFixture, "main"),
		Broker: BrokerUpstox, Mode: ModeFixture, Label: "main", CreatedAt: t0}
}

func goodToken() TokenMetadata {
	return TokenMetadata{SchemaVersion: SchemaTokenMetadata, ID: "tok_0123456789abcdef", AccountRefID: goodAccount().ID,
		Broker: BrokerUpstox, Mode: ModeFixture, Generation: 1, Scopes: []Scope{ScopePortfolioRead, ScopeProfileRead},
		Status: TokenActive, Source: SourceRedirectCallback, IssuedAt: t0, IngestedAt: t0,
		ExpiresAt: ptr(t0.Add(18 * time.Hour)), ExpiryBasis: ExpiryFromDocumentedPolicy}
}

func goodSession() AuthSession {
	return AuthSession{SchemaVersion: SchemaAuthSession, ID: "ses_0123456789abcdef", AccountRefID: goodAccount().ID,
		Broker: BrokerUpstox, Mode: ModeFixture, StateSHA256: sha('a'), NonceSHA256: sha('b'),
		RedirectURI: "http://127.0.0.1:8787/callback/upstox", Status: SessionPending, CreatedAt: t0, ExpiresAt: t0.Add(10 * time.Minute)}
}

func goodHandle() ScopedHandle {
	return ScopedHandle{SchemaVersion: SchemaScopedHandle, ID: "hnd_0123456789abcdef", AccountRefID: goodAccount().ID,
		Broker: BrokerUpstox, Mode: ModeFixture, Consumer: "portfolio-reader", Scopes: []Scope{ScopeProfileRead},
		Status: HandleActive, CreatedAt: t0, ExpiresAt: nil}
}

func goodSnapshot() CapabilitySnapshot {
	return CapabilitySnapshot{SchemaVersion: SchemaCapabilitySnapshot, ID: "cap_0123456789abcdef", AccountRefID: goodAccount().ID,
		Broker: BrokerUpstox, Mode: ModeFixture, TokenID: "tok_0123456789abcdef", ObservedAt: t0, IngestedAt: t0,
		StaleAfter: t0.Add(12 * time.Hour), Source: "fixture", Partial: true,
		Capabilities: []Capability{
			{Name: "exchange.NSE", Status: CapabilitySupported, Evidence: "broker_api:GET /v2/user/profile"},
			{Name: "account.ddpi", Status: CapabilityUnknown, Evidence: "broker_api:GET /v2/user/profile", Detail: "field absent"},
			{Name: "api.orders.write", Status: CapabilityUnsupported, Evidence: "gateway_policy"},
		},
		StaticIP: StaticIPEvidence{Requirement: "unknown", Configured: "unknown", EvidenceSource: "none", CheckedAt: nil},
		Warnings: []string{"funds probe unavailable"}}
}

// Golden documents pin the published wire format. If one of these tests fails
// after a change, a downstream consumer would break too: either restore the
// field or bump the schema version and regenerate with -update.
func TestGoldenContractDocuments(t *testing.T) {
	cases := []struct {
		file   string
		value  any
		decode func([]byte) (any, error)
	}{
		{"broker_account_ref.v1.json", goodAccount(), func(b []byte) (any, error) { return Decode[BrokerAccountRef](b, SchemaBrokerAccountRef) }},
		{"token_metadata.v1.json", goodToken(), func(b []byte) (any, error) { return Decode[TokenMetadata](b, SchemaTokenMetadata) }},
		{"auth_session.v1.json", goodSession(), func(b []byte) (any, error) { return Decode[AuthSession](b, SchemaAuthSession) }},
		{"scoped_handle.v1.json", goodHandle(), func(b []byte) (any, error) { return Decode[ScopedHandle](b, SchemaScopedHandle) }},
		{"capability_snapshot.v1.json", goodSnapshot(), func(b []byte) (any, error) { return Decode[CapabilitySnapshot](b, SchemaCapabilitySnapshot) }},
	}
	dir := filepath.Join("..", "fixtures", "contracts")
	for _, c := range cases {
		t.Run(c.file, func(t *testing.T) {
			path := filepath.Join(dir, c.file)
			current, err := json.MarshalIndent(c.value, "", "  ")
			if err != nil {
				t.Fatal(err)
			}
			current = append(current, '\n')
			if *update {
				if err := os.WriteFile(path, current, 0o644); err != nil {
					t.Fatal(err)
				}
			}
			golden, err := os.ReadFile(path)
			if err != nil {
				t.Fatalf("golden document missing (run go test ./contract -update): %v", err)
			}
			if !bytes.Equal(golden, current) {
				t.Errorf("the wire format of %s changed.\n--- golden\n%s\n--- current\n%s", c.file, golden, current)
			}
			got, err := c.decode(golden)
			if err != nil {
				t.Fatalf("golden document no longer decodes: %v", err)
			}
			again, _ := json.MarshalIndent(got, "", "  ")
			if !bytes.Equal(append(again, '\n'), golden) {
				t.Errorf("decode then encode is not lossless for %s", c.file)
			}
		})
	}
}

// Unknown values must survive a round trip as unknown (null or "unknown"),
// never as a zero that looks like data.
func TestUnknownValuesAreExplicit(t *testing.T) {
	h, _ := json.Marshal(goodHandle())
	if !bytes.Contains(h, []byte(`"expires_at":null`)) {
		t.Errorf("a handle without an expiry must say null: %s", h)
	}
	tok := goodToken()
	tok.ExpiresAt, tok.ExpiryBasis = nil, ExpiryUnknown
	b, _ := json.Marshal(tok)
	if !bytes.Contains(b, []byte(`"expires_at":null`)) || !bytes.Contains(b, []byte(`"expiry_basis":"unknown"`)) {
		t.Errorf("unknown expiry must be explicit: %s", b)
	}
	back, err := Decode[TokenMetadata](b, SchemaTokenMetadata)
	if err != nil || back.ExpiresAt != nil {
		t.Fatalf("unknown expiry round trip: %+v, %v", back, err)
	}
	s, _ := json.Marshal(goodSnapshot())
	if !bytes.Contains(s, []byte(`"checked_at":null`)) || !bytes.Contains(s, []byte(`"status":"unknown"`)) {
		t.Errorf("unknown static-IP check time and capability status must be explicit: %s", s)
	}
	hr, _ := json.Marshal(AccountHealth{AccountRefID: "acct_x", Broker: BrokerDhan, AuthState: "not_authorized"})
	for _, f := range []string{`"expires_at":null`, `"seconds_to_expiry":null`, `"capability_age_seconds":null`} {
		if !bytes.Contains(hr, []byte(f)) {
			t.Errorf("health must report %s when unknown, got %s", f, hr)
		}
	}
}

func TestDecodeRejectsBadDocuments(t *testing.T) {
	good, _ := json.Marshal(goodToken())
	mutate := func(f func(m map[string]any)) []byte {
		var m map[string]any
		_ = json.Unmarshal(good, &m)
		f(m)
		b, _ := json.Marshal(m)
		return b
	}
	cases := map[string][]byte{
		"malformed":        []byte(`{"schema_version":`),
		"not an object":    []byte(`[]`),
		"empty":            nil,
		"wrong schema":     mutate(func(m map[string]any) { m["schema_version"] = "bag.token_metadata/v2" }),
		"other contract":   mutate(func(m map[string]any) { m["schema_version"] = SchemaScopedHandle }),
		"missing schema":   mutate(func(m map[string]any) { delete(m, "schema_version") }),
		"unknown field":    mutate(func(m map[string]any) { m["access_token"] = "synthetic-should-never-be-here" }),
		"wrong type":       mutate(func(m map[string]any) { m["generation"] = "one" }),
		"trailing data":    append(append([]byte{}, good...), []byte(` {"x":1}`)...),
		"failed invariant": mutate(func(m map[string]any) { m["generation"] = 0 }),
	}
	for name, doc := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := Decode[TokenMetadata](doc, SchemaTokenMetadata)
			if !IsCode(err, CodeInvalidInput) {
				t.Fatalf("got %v, want INVALID_INPUT", err)
			}
		})
	}
	if _, err := Decode[TokenMetadata](good, SchemaTokenMetadata); err != nil {
		t.Fatalf("the unmodified document was rejected: %v", err)
	}
}

func TestValidation(t *testing.T) {
	type tc struct {
		name string
		err  error
		want Code
	}
	acct := func(f func(*BrokerAccountRef)) error { a := goodAccount(); f(&a); return a.Validate() }
	tok := func(f func(*TokenMetadata)) error { v := goodToken(); f(&v); return v.Validate() }
	ses := func(f func(*AuthSession)) error { v := goodSession(); f(&v); return v.Validate() }
	hnd := func(f func(*ScopedHandle)) error { v := goodHandle(); f(&v); return v.Validate() }
	snp := func(f func(*CapabilitySnapshot)) error { v := goodSnapshot(); f(&v); return v.Validate() }
	cases := []tc{
		{"account ok", acct(func(*BrokerAccountRef) {}), ""},
		{"account schema", acct(func(a *BrokerAccountRef) { a.SchemaVersion = "v0" }), CodeInvalidInput},
		{"account broker", acct(func(a *BrokerAccountRef) { a.Broker = "robinhood" }), CodeUnknownBroker},
		{"account mode", acct(func(a *BrokerAccountRef) { a.Mode = "live" }), CodeInvalidInput},
		{"account label", acct(func(a *BrokerAccountRef) { a.Label = "Main Account" }), CodeInvalidInput},
		{"account id forged", acct(func(a *BrokerAccountRef) { a.Mode = ModeLiveReadOnly }), CodeInvalidInput},
		{"account created_at", acct(func(a *BrokerAccountRef) { a.CreatedAt = time.Time{} }), CodeInvalidInput},

		{"token ok", tok(func(*TokenMetadata) {}), ""},
		{"token id", tok(func(v *TokenMetadata) { v.ID = "0123" }), CodeInvalidInput},
		{"token account", tok(func(v *TokenMetadata) { v.AccountRefID = "FXU0001" }), CodeInvalidInput},
		{"token broker", tok(func(v *TokenMetadata) { v.Broker = "" }), CodeUnknownBroker},
		{"token mode live", tok(func(v *TokenMetadata) { v.Mode = "live" }), CodeInvalidInput},
		{"token generation", tok(func(v *TokenMetadata) { v.Generation = 0 }), CodeInvalidInput},
		{"token no scopes", tok(func(v *TokenMetadata) { v.Scopes = nil }), CodeInvalidInput},
		{"token unknown scope", tok(func(v *TokenMetadata) { v.Scopes = []Scope{"funds.withdraw"} }), CodeInvalidInput},
		{"token write scope in live_read_only", tok(func(v *TokenMetadata) { v.Mode = ModeLiveReadOnly; v.Scopes = []Scope{ScopeOrdersWrite} }), CodeInvalidInput},
		{"token status", tok(func(v *TokenMetadata) { v.Status = "valid" }), CodeInvalidInput},
		{"token times", tok(func(v *TokenMetadata) { v.IssuedAt = time.Time{} }), CodeInvalidInput},
		{"token expiry without basis", tok(func(v *TokenMetadata) { v.ExpiryBasis = ExpiryUnknown }), CodeInvalidInput},
		{"token basis without expiry", tok(func(v *TokenMetadata) { v.ExpiresAt = nil }), CodeInvalidInput},
		{"token unknown basis", tok(func(v *TokenMetadata) { v.ExpiryBasis = "guess" }), CodeInvalidInput},
		{"token unknown expiry ok", tok(func(v *TokenMetadata) { v.ExpiresAt, v.ExpiryBasis = nil, ExpiryUnknown }), ""},

		{"session ok", ses(func(*AuthSession) {}), ""},
		{"session id", ses(func(v *AuthSession) { v.ID = "x" }), CodeInvalidInput},
		{"session raw state", ses(func(v *AuthSession) { v.StateSHA256 = "raw-state-value" }), CodeInvalidInput},
		{"session upper-case digest", ses(func(v *AuthSession) { v.NonceSHA256 = strings.Repeat("B", 64) }), CodeInvalidInput},
		{"session state equals nonce", ses(func(v *AuthSession) { v.NonceSHA256 = v.StateSHA256 }), CodeInvalidInput},
		{"session mode", ses(func(v *AuthSession) { v.Mode = "" }), CodeInvalidInput},
		{"session expiry", ses(func(v *AuthSession) { v.ExpiresAt = v.CreatedAt }), CodeInvalidInput},

		{"handle ok", hnd(func(*ScopedHandle) {}), ""},
		{"handle id", hnd(func(v *ScopedHandle) { v.ID = "tok_1" }), CodeInvalidInput},
		{"handle consumer", hnd(func(v *ScopedHandle) { v.Consumer = "Portfolio Reader" }), CodeInvalidInput},
		{"handle mode", hnd(func(v *ScopedHandle) { v.Mode = "live" }), CodeInvalidInput},
		{"handle no scopes", hnd(func(v *ScopedHandle) { v.Scopes = []Scope{} }), CodeInvalidInput},
		{"handle write scope in live_read_only", hnd(func(v *ScopedHandle) {
			v.Mode = ModeLiveReadOnly
			v.Scopes = []Scope{ScopeProfileRead, ScopeOrdersWrite}
		}), CodeInvalidInput},

		{"snapshot ok", snp(func(*CapabilitySnapshot) {}), ""},
		{"snapshot id", snp(func(v *CapabilitySnapshot) { v.ID = "x" }), CodeInvalidInput},
		{"snapshot times", snp(func(v *CapabilitySnapshot) { v.StaleAfter = time.Time{} }), CodeInvalidInput},
		{"snapshot mode", snp(func(v *CapabilitySnapshot) { v.Mode = "prod" }), CodeInvalidInput},
		{"snapshot status", snp(func(v *CapabilitySnapshot) { v.Capabilities[0].Status = "" }), CodeInvalidInput},
		{"snapshot status coerced", snp(func(v *CapabilitySnapshot) { v.Capabilities[0].Status = "yes" }), CodeInvalidInput},
		{"snapshot evidence", snp(func(v *CapabilitySnapshot) { v.Capabilities[0].Evidence = "" }), CodeInvalidInput},
		{"snapshot name", snp(func(v *CapabilitySnapshot) { v.Capabilities[0].Name = "" }), CodeInvalidInput},
		{"snapshot duplicate", snp(func(v *CapabilitySnapshot) { v.Capabilities[1].Name = v.Capabilities[0].Name }), CodeInvalidInput},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if CodeOf(c.err) != c.want {
				t.Fatalf("got %v, want code %q", c.err, c.want)
			}
		})
	}
}

func TestTokenUsableAt(t *testing.T) {
	const skew = time.Minute
	exp := t0.Add(time.Hour)
	mk := func(st TokenStatus, e *time.Time) TokenMetadata {
		v := goodToken()
		v.Status, v.ExpiresAt = st, e
		return v
	}
	cases := []struct {
		name string
		tok  TokenMetadata
		now  time.Time
		want Code
	}{
		{"active", mk(TokenActive, &exp), t0, ""},
		{"just inside the skew window", mk(TokenActive, &exp), exp.Add(-skew - time.Nanosecond), ""},
		{"at the skew boundary", mk(TokenActive, &exp), exp.Add(-skew), CodeAuthExpired},
		{"inside the skew", mk(TokenActive, &exp), exp.Add(-time.Second), CodeAuthExpired},
		{"at expiry", mk(TokenActive, &exp), exp, CodeAuthExpired},
		{"long after", mk(TokenActive, &exp), exp.Add(48 * time.Hour), CodeAuthExpired},
		{"unknown expiry", mk(TokenActive, nil), t0, CodeExpiryUnknown},
		{"marked expired but clock says fine", mk(TokenExpired, &exp), t0, CodeAuthExpired},
		{"revoked", mk(TokenRevoked, &exp), t0, CodeAuthRevoked},
		{"superseded", mk(TokenSuperseded, &exp), t0, CodeAuthRequired},
		{"unrecognised status", mk("pending", &exp), t0, CodeAuthRequired},
		{"empty status", mk("", &exp), t0, CodeAuthRequired},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := CodeOf(c.tok.UsableAt(c.now, skew)); got != c.want {
				t.Fatalf("got %q, want %q", got, c.want)
			}
		})
	}
}

func TestModesBrokersScopes(t *testing.T) {
	for _, m := range Modes() {
		got, err := ParseMode(" " + string(m) + " ")
		if err != nil || got != m {
			t.Errorf("ParseMode(%q) = %q, %v", m, got, err)
		}
	}
	// There is no live execution mode, under any spelling.
	for _, s := range []string{"live", "LIVE", "production", "live_trading", "live_read_write", "Fixture", ""} {
		if _, err := ParseMode(s); !IsCode(err, CodeInvalidInput) {
			t.Errorf("ParseMode(%q) = %v, want INVALID_INPUT", s, err)
		}
	}
	if !ModeFixture.Offline() || !ModePaper.Offline() || ModeSandbox.Offline() || ModeLiveReadOnly.Offline() {
		t.Error("only fixture and paper are offline modes")
	}
	if b, err := ParseBroker(" Zerodha "); err != nil || b != BrokerZerodha {
		t.Errorf("ParseBroker = %q, %v", b, err)
	}
	if _, err := ParseBroker("kite"); !IsCode(err, CodeUnknownBroker) {
		t.Errorf("unknown broker: %v", err)
	}
	writes := 0
	for _, s := range Scopes() {
		if s.IsWrite() {
			writes++
			if s.AllowedIn(ModeLiveReadOnly) {
				t.Errorf("write scope %s is allowed in live_read_only", s)
			}
		} else if !s.AllowedIn(ModeLiveReadOnly) {
			t.Errorf("read scope %s is not allowed in live_read_only", s)
		}
		if !s.AllowedIn(ModeSandbox) || !s.AllowedIn(ModeFixture) {
			t.Errorf("scope %s must be available in sandbox and fixture", s)
		}
		if s.AllowedIn("live") {
			t.Errorf("scope %s allowed in an unknown mode", s)
		}
	}
	if writes != 1 {
		t.Errorf("found %d write scopes; a new one needs a deliberate decision about every mode", writes)
	}
	if Scope("funds.withdraw").AllowedIn(ModeFixture) {
		t.Error("an unknown scope is allowed")
	}
	got, err := ParseScopes([]string{"profile.read", " orders.read", "profile.read"})
	if err != nil || fmt.Sprint(got) != "[orders.read profile.read]" {
		t.Errorf("ParseScopes = %v, %v", got, err)
	}
	for _, in := range [][]string{nil, {}, {"profile.read", "payouts.write"}, {""}} {
		if _, err := ParseScopes(in); !IsCode(err, CodeInvalidInput) {
			t.Errorf("ParseScopes(%q) = %v", in, err)
		}
	}
}

func TestAccountIDIsStableAndModeBound(t *testing.T) {
	// Pinned: changing the derivation would orphan every stored record.
	if got := AccountID(BrokerUpstox, ModeFixture, "main"); got != "acct_6d1f12073d0025c47d35" {
		t.Fatalf("AccountID changed: %q", got)
	}
	seen := map[string]string{}
	for _, b := range Brokers() {
		for _, m := range Modes() {
			for _, l := range []string{"main", "main2"} {
				id := AccountID(b, m, l)
				key := fmt.Sprint(b, m, l)
				if prev, dup := seen[id]; dup {
					t.Fatalf("%s and %s share an ID", prev, key)
				}
				seen[id] = key
				if id != AccountID(b, m, l) {
					t.Fatal("ID is not deterministic")
				}
			}
		}
	}
	// The separator stops (broker="a", label="b-c") colliding with a shifted split.
	if AccountID("zerodha", "fixture", "x") == AccountID("zerodh", "afixture", "x") {
		t.Fatal("field boundaries are ambiguous")
	}
}

func TestErrors(t *testing.T) {
	cause := errors.New("dial tcp: synthetic-secret-in-cause")
	e := Wrap(CodeSourceUnavailable, cause, "broker %s is unavailable", "upstox").AsRetryable()
	if e.Error() != "SOURCE_UNAVAILABLE: broker upstox is unavailable" {
		t.Errorf("Error() = %q", e.Error())
	}
	if !errors.Is(e, cause) {
		t.Error("cause is not reachable through errors.Is")
	}
	b, _ := json.Marshal(e)
	if strings.Contains(string(b), "synthetic-secret-in-cause") {
		t.Errorf("the cause was serialised: %s", b)
	}
	var m map[string]any
	_ = json.Unmarshal(b, &m)
	if m["code"] != "SOURCE_UNAVAILABLE" || m["retryable"] != true || len(m) != 3 {
		t.Errorf("serialised error = %s", b)
	}
	wrapped := fmt.Errorf("outer: %w", e)
	if CodeOf(wrapped) != CodeSourceUnavailable || !IsCode(wrapped, CodeSourceUnavailable) {
		t.Error("code lost through wrapping")
	}
	if CodeOf(nil) != "" || CodeOf(errors.New("x")) != CodeInternal {
		t.Error("CodeOf defaults are wrong")
	}
	if Errorf(CodeNotFound, "x").Retryable {
		t.Error("errors must not be retryable by default")
	}
}

func TestSnapshotLookup(t *testing.T) {
	s := goodSnapshot()
	if c, ok := s.Lookup("account.ddpi"); !ok || c.Status != CapabilityUnknown {
		t.Errorf("Lookup = %+v, %v", c, ok)
	}
	if _, ok := s.Lookup("exchange.MCX"); ok {
		t.Error("a capability that was never observed was found")
	}
}
