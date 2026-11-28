package gateway

import (
	"context"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/vault"
)

// Integration tests: several components working together through the public
// Gateway API, offline against the synthetic broker. The five scenarios that
// plan.md requires are in scenario_test.go.

func TestOpenValidatesConfiguration(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	keyFile := filepath.Join(dir, "vault.key")
	if err := vault.WriteKeyFile(keyFile); err != nil {
		t.Fatal(err)
	}
	clock := func() time.Time { return fixtureStart }
	longPass := NewSecret("synthetic-passphrase-long-enough")
	cases := []struct {
		name string
		cfg  Config
	}{
		{"no mode", Config{DataDir: dir}},
		{"unknown mode", Config{Mode: "live", DataDir: dir}},
		{"execution mode does not exist", Config{Mode: "live_trading", DataDir: dir}},
		{"no data directory", Config{Mode: contract.ModeFixture}},
		{"public URL with a path", Config{Mode: contract.ModeFixture, DataDir: dir, PublicBaseURL: "http://127.0.0.1:8787/app"}},
		{"public URL with credentials", Config{Mode: contract.ModeFixture, DataDir: dir, PublicBaseURL: "http://u:p@127.0.0.1:8787"}},
		{"public URL with a query", Config{Mode: contract.ModeFixture, DataDir: dir, PublicBaseURL: "http://127.0.0.1:8787?x=1"}},
		{"public URL scheme", Config{Mode: contract.ModeFixture, DataDir: dir, PublicBaseURL: "ftp://127.0.0.1:8787"}},
		{"plain http off loopback", Config{Mode: contract.ModeLiveReadOnly, DataDir: dir, PublicBaseURL: "http://gateway.example.invalid", VaultKeyFile: keyFile, LiveReadOnlyConsent: LiveReadOnlyConsentPhrase}},
		{"offline mode off loopback", Config{Mode: contract.ModeFixture, DataDir: dir, PublicBaseURL: "https://gateway.example.invalid"}},
		{"paper mode off loopback", Config{Mode: contract.ModePaper, DataDir: dir, PublicBaseURL: "https://gateway.example.invalid"}},
		{"clock outside fixture mode", Config{Mode: contract.ModePaper, DataDir: dir, Clock: clock}},
		{"deterministic IDs outside fixture mode", Config{Mode: contract.ModeSandbox, DataDir: dir, VaultKeyFile: keyFile, SandboxEnabled: true, Deterministic: true}},
		{"key file and passphrase", Config{Mode: contract.ModeFixture, DataDir: dir, VaultKeyFile: keyFile, VaultPassphrase: longPass}},
		{"sandbox without a vault key", Config{Mode: contract.ModeSandbox, DataDir: dir, SandboxEnabled: true}},
		{"sandbox with a short passphrase", Config{Mode: contract.ModeSandbox, DataDir: dir, SandboxEnabled: true, VaultPassphrase: NewSecret("short")}},
		{"sandbox without opt-in", Config{Mode: contract.ModeSandbox, DataDir: dir, VaultKeyFile: keyFile}},
		{"live_read_only without consent", Config{Mode: contract.ModeLiveReadOnly, DataDir: dir, VaultKeyFile: keyFile}},
		{"live_read_only with the wrong phrase", Config{Mode: contract.ModeLiveReadOnly, DataDir: dir, VaultKeyFile: keyFile, LiveReadOnlyConsent: "yes"}},
		{"live_read_only with no broker app", Config{Mode: contract.ModeLiveReadOnly, DataDir: dir, VaultKeyFile: keyFile, LiveReadOnlyConsent: LiveReadOnlyConsentPhrase}},
		{"live_read_only without a vault key", Config{Mode: contract.ModeLiveReadOnly, DataDir: dir, LiveReadOnlyConsent: LiveReadOnlyConsentPhrase}},
		{"incomplete app credentials", Config{Mode: contract.ModeSandbox, DataDir: dir, VaultKeyFile: keyFile, SandboxEnabled: true,
			Apps: map[contract.Broker]AppCredentials{contract.BrokerUpstox: {ClientID: "synthetic-client-id"}}}},
		{"fixture app credentials in a networked mode", Config{Mode: contract.ModeLiveReadOnly, DataDir: dir, VaultKeyFile: keyFile, LiveReadOnlyConsent: LiveReadOnlyConsentPhrase,
			Apps: map[contract.Broker]AppCredentials{contract.BrokerUpstox: {ClientID: "fxapp-upstox-0001", ClientSecret: NewSecret("synthetic-client-secret-000000")}}}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			gw, err := Open(ctx, c.cfg)
			if err == nil {
				gw.Close()
				t.Fatal("configuration was accepted")
			}
			wantCode(t, err, contract.CodeConfigInvalid)
			for _, leak := range []string{"synthetic-passphrase", "synthetic-client-secret", "u:p@"} {
				if strings.Contains(err.Error(), leak) {
					t.Fatalf("error echoes a configured secret: %v", err)
				}
			}
		})
	}
	// An unknown broker in the app map is refused rather than ignored.
	_, err := Open(ctx, Config{Mode: contract.ModeFixture, DataDir: dir, Apps: map[contract.Broker]AppCredentials{"nobroker": {}}})
	wantCode(t, err, contract.CodeUnknownBroker)

	// A refused configuration creates nothing on disk.
	if files := readTree(t, dir); len(files) != 1 {
		t.Fatalf("refused configurations left files behind: %v", keys(files))
	}

	// A key file that does not exist is an error, never a reason to make a
	// new key: that would silently orphan an existing vault. The failed open
	// releases the data directory, so a corrected configuration can open it.
	missing := Config{Mode: contract.ModeSandbox, DataDir: dir, VaultKeyFile: filepath.Join(dir, "absent.key"), SandboxEnabled: true}
	if gw, err := Open(ctx, missing); err == nil {
		gw.Close()
		t.Fatal("a missing key file was accepted")
	}
	if _, ok := readTree(t, dir)["absent.key"]; ok {
		t.Fatal("a key file was created on the user's behalf in a networked mode")
	}

	// Each valid mode opens, reports its own mode and keeps its own directory.
	valid := []Config{
		{Mode: contract.ModeFixture, DataDir: dir, Clock: clock, Deterministic: true},
		{Mode: contract.ModePaper, DataDir: dir},
		{Mode: contract.ModeSandbox, DataDir: dir, VaultKeyFile: keyFile, SandboxEnabled: true},
		{Mode: contract.ModeLiveReadOnly, DataDir: dir, VaultPassphrase: longPass, LiveReadOnlyConsent: LiveReadOnlyConsentPhrase, PublicBaseURL: "https://127.0.0.1:8787",
			Apps: map[contract.Broker]AppCredentials{contract.BrokerZerodha: {ClientID: "synthetic-api-key", ClientSecret: NewSecret("synthetic-api-secret-0000000000")}}},
	}
	dirs := map[string]bool{}
	for _, cfg := range valid {
		gw, err := Open(ctx, cfg)
		if err != nil {
			t.Fatalf("%s: %v", cfg.Mode, err)
		}
		if gw.Mode() != cfg.Mode || !strings.HasPrefix(gw.Dir(), dir) || filepath.Base(gw.Dir()) != string(cfg.Mode) {
			t.Errorf("%s gateway: mode %s dir %s", cfg.Mode, gw.Mode(), gw.Dir())
		}
		dirs[gw.Dir()] = true
		if (gw.Fixture() != nil) != cfg.Mode.Offline() {
			t.Errorf("%s: synthetic broker present = %v", cfg.Mode, gw.Fixture() != nil)
		}
		// The same data directory cannot be opened twice.
		if _, err := Open(ctx, cfg); err == nil {
			t.Errorf("%s: the data directory was opened twice", cfg.Mode)
		}
		if err := gw.Close(); err != nil {
			t.Fatal(err)
		}
	}
	if len(dirs) != len(valid) {
		t.Fatalf("modes share a data directory: %v", dirs)
	}
}

func keys(m map[string][]byte) []string {
	var out []string
	for k := range m {
		out = append(out, k)
	}
	return out
}

// State survives a restart, and repeating a step that already happened does
// not duplicate anything.
func TestRestartAndRerun(t *testing.T) {
	e := newEnv(t)
	acct := e.account(contract.BrokerUpstox, "main")
	tok := e.login(acct)
	h := e.handle(acct, "reader", contract.ScopeProfileRead)
	profile := apiURL(contract.BrokerUpstox, "/v2/user/profile")
	if status, code := e.call(h, fixtureAR("reader"), http.MethodGet, profile); status != http.StatusOK {
		t.Fatalf("before restart: status %d code %s", status, code)
	}
	// An attestation is folded into the next snapshot, not into earlier ones.
	if _, err := e.gw.AttestStaticIP(e.ctx, acct.ID, true, "203.0.113.57", "console, synthetic"); err != nil {
		t.Fatal(err)
	}
	if _, err := e.gw.Capabilities(e.ctx, acct.ID, true); err != nil {
		t.Fatal(err)
	}
	before, err := e.gw.Audit(e.ctx, 0, 1000)
	if err != nil {
		t.Fatal(err)
	}

	e.reopen()

	// Re-registering is idempotent across restarts.
	again := e.account(contract.BrokerUpstox, "main")
	if again.ID != acct.ID {
		t.Fatalf("account ID changed across a restart: %s vs %s", again.ID, acct.ID)
	}
	accts, err := e.gw.Accounts(e.ctx)
	if err != nil || len(accts) != 1 {
		t.Fatalf("accounts after restart = %v, %v", accts, err)
	}
	got, err := e.gw.Token(e.ctx, acct.ID)
	if err != nil || got.ID != tok.ID || got.Status != contract.TokenActive || !got.ExpiresAt.Equal(*tok.ExpiresAt) {
		t.Fatalf("token after restart = %+v, %v", got, err)
	}
	hs, err := e.gw.Handles(e.ctx, acct.ID)
	if err != nil || len(hs) != 1 || hs[0].ID != h.ID || hs[0].Status != contract.HandleActive {
		t.Fatalf("handles after restart = %+v, %v", hs, err)
	}
	snap, err := e.gw.Capabilities(e.ctx, acct.ID, false)
	if err != nil || snap.StaticIP.Configured != "yes" || snap.StaticIP.EvidenceSource != "user_attestation" || snap.StaticIP.PrimaryMasked != "203.0.x.x" {
		t.Fatalf("snapshot after restart = %+v, %v", snap.StaticIP, err)
	}
	if err := e.gw.RequireCapability(e.ctx, acct.ID, "exchange.NSE"); err != nil {
		t.Fatalf("capability after restart: %v", err)
	}
	after, err := e.gw.Audit(e.ctx, 0, 1000)
	if err != nil {
		t.Fatal(err)
	}
	if len(after) < len(before) {
		t.Fatalf("audit trail shrank across a restart: %d -> %d", len(before), len(after))
	}
	for i := range before {
		if after[i].Seq != before[i].Seq || after[i].Action != before[i].Action {
			t.Fatalf("audit event %d changed across a restart", i)
		}
	}
	// The token is still decryptable with the same key after the restart: the
	// decision is allowed and the request is sent. The synthetic broker is a
	// new in-memory instance that never issued this token, so it answers 401
	// and the gateway expires the token instead of continuing to use it.
	if d := e.gw.Check(e.ctx, h.ID, fixtureAR("reader"), http.MethodGet, profile); !d.Allowed {
		t.Fatalf("decision after restart = %+v", d)
	}
	if status, _ := e.call(h, fixtureAR("reader"), http.MethodGet, profile); status != http.StatusUnauthorized {
		t.Fatalf("the restarted synthetic broker answered %d to a token it never issued", status)
	}
	if _, code := e.call(h, fixtureAR("reader"), http.MethodGet, profile); code != contract.CodeAuthExpired {
		t.Fatalf("after a broker 401: %s, want AUTH_EXPIRED", code)
	}
	// Reauthorizing brings the same handle back; no new handle is needed.
	tok2 := e.login(acct)
	if tok2.Generation != tok.Generation+1 {
		t.Fatalf("generation = %d", tok2.Generation)
	}
	if status, code := e.call(h, fixtureAR("reader"), http.MethodGet, profile); status != http.StatusOK {
		t.Fatalf("after reauthorization: status %d code %s", status, code)
	}
	// The old snapshot belongs to the earlier authorization and is not reused.
	wantCode(t, e.gw.RequireCapability(e.ctx, acct.ID, "exchange.NSE"), contract.CodeStaleInput)

	// Sweeping twice changes nothing the second time.
	if _, err := e.gw.Sweep(e.ctx); err != nil {
		t.Fatal(err)
	}
	res, err := e.gw.Sweep(e.ctx)
	if err != nil || res.TokensExpired != 0 {
		t.Fatalf("second sweep = %+v, %v", res, err)
	}
}

func TestRequireCapability(t *testing.T) {
	e := newEnv(t)
	up := e.account(contract.BrokerUpstox, "main")
	gr := e.account(contract.BrokerGroww, "main")

	// No snapshot yet: stale, not "unsupported" and not "supported".
	wantCode(t, e.gw.RequireCapability(e.ctx, up.ID, "exchange.NSE"), contract.CodeStaleInput)
	// No authorization: a refresh is refused before anything is sent.
	_, err := e.gw.Capabilities(e.ctx, up.ID, true)
	wantCode(t, err, contract.CodeAuthRequired)
	if hits := e.gw.Fixture().TotalHits(contract.BrokerUpstox); hits != 0 {
		t.Fatalf("%d broker calls without authorization", hits)
	}
	wantCode(t, e.gw.RequireCapability(e.ctx, "acct_00000000000000000000", "exchange.NSE"), contract.CodeNotFound)

	e.login(up)
	e.login(gr)
	if _, err := e.gw.Capabilities(e.ctx, up.ID, true); err != nil {
		t.Fatal(err)
	}
	if _, err := e.gw.Capabilities(e.ctx, gr.ID, true); err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		account string
		name    string
		want    contract.Code
	}{
		{up.ID, "exchange.NSE", ""},
		{up.ID, "api.profile.read", ""},
		// Observed as not enabled for this account.
		{up.ID, "account.ddpi", contract.CodePermissionDenied},
		// Never observed: missing is not the same as supported.
		{up.ID, "exchange.MCX", contract.CodeUnsupportedCapability},
		{up.ID, "", contract.CodeUnsupportedCapability},
		// Unknown is reported as unknown and refused; it is never read as yes.
		{gr.ID, "segment.COMMODITY", contract.CodeUnsupportedCapability},
		{gr.ID, "account.active", contract.CodeUnsupportedCapability},
		{gr.ID, "segment.CASH", ""},
	}
	for _, c := range cases {
		err := e.gw.RequireCapability(e.ctx, c.account, c.name)
		if c.want == "" && err != nil {
			t.Errorf("%s: %v", c.name, err)
		}
		if c.want != "" && !contract.IsCode(err, c.want) {
			t.Errorf("%s: %v, want %s", c.name, err, c.want)
		}
	}

	// A snapshot goes stale with time.
	e.clock.Advance(13 * time.Hour)
	wantCode(t, e.gw.RequireCapability(e.ctx, up.ID, "exchange.NSE"), contract.CodeStaleInput)
}

// A capability source that is down, slow or rate limited never produces a
// snapshot that looks complete.
func TestCapabilitySourcesUnavailable(t *testing.T) {
	e := newEnv(t)
	fx := e.gw.Fixture()
	up := e.account(contract.BrokerUpstox, "main")
	dh := e.account(contract.BrokerDhan, "main")
	e.login(up)
	e.login(dh)
	const upProfile, dhIP, dhProfile = "upstox GET /v2/user/profile", "dhan GET /v2/ip/getIP", "dhan GET /v2/profile"

	t.Run("one transient failure of a safe read is retried", func(t *testing.T) {
		before := fx.Hits(upProfile)
		fx.Fail(upProfile, http.StatusServiceUnavailable, 1)
		snap, err := e.gw.Capabilities(e.ctx, up.ID, true)
		if err != nil || snap.Partial {
			t.Fatalf("snapshot = partial %v, %v", snap.Partial, err)
		}
		if got := fx.Hits(upProfile) - before; got != 2 {
			t.Fatalf("%d requests, want the original and one retry", got)
		}
	})
	t.Run("retries are bounded", func(t *testing.T) {
		before := fx.Hits(upProfile)
		fx.Fail(upProfile, http.StatusServiceUnavailable, 50)
		_, err := e.gw.Capabilities(e.ctx, up.ID, true)
		wantCode(t, err, contract.CodeSourceUnavailable)
		if got := fx.Hits(upProfile) - before; got < 2 || got > 4 {
			t.Fatalf("%d requests for one refresh; retries must be bounded", got)
		}
		fx.Fail(upProfile, http.StatusServiceUnavailable, 0)
	})
	t.Run("a rate-limit response is not retried", func(t *testing.T) {
		before := fx.Hits(upProfile)
		fx.Fail(upProfile, http.StatusTooManyRequests, 1)
		_, err := e.gw.Capabilities(e.ctx, up.ID, true)
		wantCode(t, err, contract.CodeSourceUnavailable)
		if got := fx.Hits(upProfile) - before; got != 1 {
			t.Fatalf("%d requests after a 429", got)
		}
		fx.Fail(upProfile, http.StatusTooManyRequests, 0)
	})
	t.Run("a failed refresh records nothing and keeps the token", func(t *testing.T) {
		// The earlier good snapshot is still the latest one.
		snap, err := e.gw.Capabilities(e.ctx, up.ID, false)
		if err != nil || snap.Partial {
			t.Fatalf("latest snapshot = %+v, %v", snap.Partial, err)
		}
		tok, err := e.gw.Token(e.ctx, up.ID)
		if err != nil || tok.Status != contract.TokenActive {
			t.Fatalf("an unavailable source changed the token: %+v, %v", tok, err)
		}
		if n := e.auditCount("capability.refresh", contract.CodeSourceUnavailable); n != 2 {
			t.Fatalf("%d SOURCE_UNAVAILABLE refresh events in the audit trail, want 2", n)
		}
	})
	t.Run("a secondary source failing yields a partial snapshot with unknowns", func(t *testing.T) {
		fx.Fail(dhIP, http.StatusInternalServerError, 50)
		snap, err := e.gw.Capabilities(e.ctx, dh.ID, true)
		if err != nil {
			t.Fatal(err)
		}
		if !snap.Partial || len(snap.Warnings) == 0 {
			t.Fatalf("snapshot not marked partial: %+v", snap)
		}
		// Unknown stays unknown: not "no", not an empty address, not zero.
		ip := snap.StaticIP
		if ip.Configured != "unknown" || ip.EvidenceSource != "none" || ip.CheckedAt != nil || ip.PrimaryMasked != "" {
			t.Fatalf("static IP evidence after a failed read = %+v", ip)
		}
		// What the primary source did say is still reported.
		if c, ok := snap.Lookup("segment.EQUITY"); !ok || c.Status != contract.CapabilitySupported {
			t.Fatalf("segment.EQUITY = %+v", c)
		}
		if err := e.gw.RequireCapability(e.ctx, dh.ID, "segment.EQUITY"); err != nil {
			t.Fatal(err)
		}
		fx.Fail(dhIP, http.StatusInternalServerError, 0)
		snap, err = e.gw.Capabilities(e.ctx, dh.ID, true)
		if err != nil || snap.Partial || snap.StaticIP.Configured != "yes" || snap.StaticIP.EvidenceSource != "broker_api_read" {
			t.Fatalf("snapshot after recovery = %+v, %v", snap.StaticIP, err)
		}
	})
	t.Run("the gateway never calls a settings-changing endpoint", func(t *testing.T) {
		for _, key := range []string{"dhan POST /v2/ip/setIP", "dhan PUT /v2/ip/modifyIP"} {
			if n := fx.Hits(key); n != 0 {
				t.Fatalf("%s was called %d times", key, n)
			}
		}
	})
	t.Run("the profile source failing leaves account capabilities unknown", func(t *testing.T) {
		fx.Fail(dhProfile, http.StatusBadGateway, 50)
		snap, err := e.gw.Capabilities(e.ctx, dh.ID, true)
		if err != nil || !snap.Partial {
			t.Fatalf("snapshot = partial %v, %v", snap.Partial, err)
		}
		if c, ok := snap.Lookup("account.active"); !ok || c.Status != contract.CapabilityUnknown {
			t.Fatalf("account.active = %+v", c)
		}
		// What was supported an hour ago is not assumed to be supported now.
		wantCode(t, e.gw.RequireCapability(e.ctx, dh.ID, "segment.EQUITY"), contract.CodeUnsupportedCapability)
		wantCode(t, e.gw.RequireCapability(e.ctx, dh.ID, "account.active"), contract.CodeUnsupportedCapability)
		// The static-IP read still worked and is still reported.
		if snap.StaticIP.Configured != "yes" {
			t.Fatalf("static IP = %+v", snap.StaticIP)
		}
	})
	t.Run("every source failing records no snapshot", func(t *testing.T) {
		fx.Fail(dhIP, http.StatusBadGateway, 50)
		_, err := e.gw.Capabilities(e.ctx, dh.ID, true)
		wantCode(t, err, contract.CodeSourceUnavailable)
		fx.Fail(dhProfile, http.StatusBadGateway, 0)
		fx.Fail(dhIP, http.StatusBadGateway, 0)
		if snap, err := e.gw.Capabilities(e.ctx, dh.ID, true); err != nil || snap.Partial {
			t.Fatalf("snapshot after recovery = partial %v, %v", snap.Partial, err)
		}
	})
	t.Run("a broker rejecting the token during a probe expires it", func(t *testing.T) {
		fx.RevokeAll(contract.BrokerDhan)
		_, err := e.gw.Capabilities(e.ctx, dh.ID, true)
		wantCode(t, err, contract.CodeAuthExpired)
		tok, _ := e.gw.Token(e.ctx, dh.ID)
		if tok.Status != contract.TokenExpired {
			t.Fatalf("token = %+v", tok)
		}
		// The snapshot taken under that token is no longer served.
		wantCode(t, e.gw.RequireCapability(e.ctx, dh.ID, "segment.EQUITY"), contract.CodeStaleInput)
	})
}

// Broker errors on a consumer's call reach the consumer unchanged, and only a
// 401 is treated as the end of the session.
func TestBrokerErrorsPropagateToConsumers(t *testing.T) {
	e := newEnv(t)
	fx := e.gw.Fixture()
	acct := e.account(contract.BrokerUpstox, "main")
	e.login(acct)
	h := e.handle(acct, "reader", contract.ScopeProfileRead)
	const key = "upstox GET /v2/user/profile"
	u := apiURL(contract.BrokerUpstox, "/v2/user/profile")
	for _, status := range []int{http.StatusInternalServerError, http.StatusTooManyRequests, http.StatusForbidden, http.StatusBadGateway} {
		before := fx.Hits(key)
		fx.Fail(key, status, 1)
		got, code := e.call(h, fixtureAR("reader"), http.MethodGet, u)
		if got != status || code != "" {
			t.Errorf("broker %d reached the consumer as status %d code %s", status, got, code)
		}
		// A consumer's request is forwarded once; the gateway does not retry
		// on a consumer's behalf.
		if n := fx.Hits(key) - before; n != 1 {
			t.Errorf("broker %d: the request was sent %d times", status, n)
		}
		if tok, _ := e.gw.Token(e.ctx, acct.ID); tok.Status != contract.TokenActive {
			t.Fatalf("broker %d ended the session: %+v", status, tok)
		}
	}
	if status, code := e.call(h, fixtureAR("reader"), http.MethodGet, u); status != http.StatusOK {
		t.Fatalf("after the faults cleared: status %d code %s", status, code)
	}
	// Cancelling the consumer's context stops the call.
	ctx, cancel := context.WithCancel(e.ctx)
	cancel()
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if resp, err := e.gw.Client(h.ID, fixtureAR("reader")).Do(req); err == nil {
		resp.Body.Close()
		t.Fatal("a cancelled request was sent")
	}
	if tok, _ := e.gw.Token(e.ctx, acct.ID); tok.Status != contract.TokenActive {
		t.Fatalf("a cancelled request changed the token: %+v", tok)
	}
}

// Groww's key flow needs the user to have approved the key on Groww's site
// that day. The gateway cannot do that for them and does not try.
func TestKeyLoginNeedsTheUsersApproval(t *testing.T) {
	e := newEnv(t)
	fx := e.gw.Fixture()
	acct := e.account(contract.BrokerGroww, "main")

	fx.SetGrowwApproved(false)
	_, err := e.gw.KeyLogin(e.ctx, acct.ID)
	wantCode(t, err, contract.CodeTokenExchangeFailed)
	if !strings.Contains(err.Error(), "approved on Groww") {
		t.Errorf("the error does not tell the user what to do: %v", err)
	}
	if _, err := e.gw.Token(e.ctx, acct.ID); !contract.IsCode(err, contract.CodeNotFound) {
		t.Fatalf("a refused key login left a token: %v", err)
	}

	fx.SetGrowwApproved(true)
	tok := e.login(acct)

	// A later refusal leaves the existing authorization alone.
	fx.SetGrowwApproved(false)
	_, err = e.gw.KeyLogin(e.ctx, acct.ID)
	wantCode(t, err, contract.CodeTokenExchangeFailed)
	got, err := e.gw.Token(e.ctx, acct.ID)
	if err != nil || got.ID != tok.ID || got.Status != contract.TokenActive {
		t.Fatalf("token after a refused re-login = %+v, %v", got, err)
	}

	// Brokers without a key flow say so.
	for _, b := range []contract.Broker{contract.BrokerUpstox, contract.BrokerZerodha, contract.BrokerDhan} {
		a := e.account(b, "main")
		_, err := e.gw.KeyLogin(e.ctx, a.ID)
		wantCode(t, err, contract.CodeUnsupportedCapability)
	}
	// And Groww has no redirect flow to start.
	_, err = e.gw.StartLogin(e.ctx, acct.ID)
	wantCode(t, err, contract.CodeUnsupportedCapability)
}

// The background sweeper expires a token whose time has passed and removes
// its secret, without any request arriving.
func TestRunSweeperExpiresIdleTokens(t *testing.T) {
	e := newEnv(t)
	acct := e.account(contract.BrokerUpstox, "main")
	tok := e.login(acct)
	ctx, cancel := context.WithCancel(e.ctx)
	done := make(chan struct{})
	go func() {
		defer close(done)
		e.gw.RunSweeper(ctx, 5*time.Millisecond)
	}()

	time.Sleep(30 * time.Millisecond)
	if got, _ := e.gw.Token(e.ctx, acct.ID); got.Status != contract.TokenActive {
		t.Fatalf("the sweeper expired a live token: %+v", got)
	}
	e.clock.Set(tok.ExpiresAt.Add(time.Second))
	deadline := time.Now().Add(5 * time.Second)
	for {
		got, err := e.gw.Token(e.ctx, acct.ID)
		if err != nil {
			t.Fatal(err)
		}
		if got.Status == contract.TokenExpired {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("the sweeper did not expire the token: %+v", got)
		}
		time.Sleep(5 * time.Millisecond)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the sweeper did not stop when its context was cancelled")
	}
	if rep := e.gw.Health(e.ctx); rep.Accounts[0].AuthState != "reauthorization_required" || rep.Accounts[0].SecondsToExpiry != nil {
		t.Fatalf("health after expiry = %+v", rep.Accounts[0])
	}
}

func TestScrubRemovesKnownSecrets(t *testing.T) {
	e := newEnv(t)
	acct := e.account(contract.BrokerUpstox, "main")
	e.login(acct)
	// Everything the gateway was configured with or received and kept.
	secrets := e.gw.KnownSecrets()
	if len(secrets) < 3 {
		t.Fatalf("only %d known secrets", len(secrets))
	}
	for _, s := range secrets {
		if got := e.gw.Scrub("prefix " + s + " suffix"); strings.Contains(got, s) {
			t.Fatalf("Scrub left a known secret in place")
		}
	}
	if got := e.gw.Scrub("nothing secret here"); got != "nothing secret here" {
		t.Fatalf("Scrub changed harmless text: %q", got)
	}
}
