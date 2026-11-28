// Package demo runs the gateway end to end, offline, against the synthetic
// fixture broker. It walks the normal flows and then the failure cases the
// plan calls for, checking each observed result against the expected one.
//
// The run is deterministic: a fixed clock, fixed fixture data and seeded IDs
// mean two runs produce the same report.
package demo

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway"
)

// SchemaReport versions the demo report.
const SchemaReport = "bag.demo_report/v1"

const baseURL = "http://127.0.0.1:8787"

// Step is one demonstrated behaviour.
type Step struct {
	N     int    `json:"n"`
	Title string `json:"title"`
	// Kind is "normal" or "failure".
	Kind     string `json:"kind"`
	Expected string `json:"expected"`
	Observed string `json:"observed"`
	Pass     bool   `json:"pass"`
	// Why explains an output that would otherwise look arbitrary.
	Why string `json:"why,omitempty"`
}

// LeakCheck is the result of searching everything the run wrote for every
// secret that existed during it.
type LeakCheck struct {
	SecretsChecked int `json:"secrets_checked"`
	FilesScanned   int `json:"files_scanned"`
	LogBytes       int `json:"log_bytes_scanned"`
	Findings       int `json:"findings"`
}

// Report is the machine-readable demo result.
type Report struct {
	SchemaVersion string         `json:"schema_version"`
	Mode          contract.Mode  `json:"mode"`
	Synthetic     bool           `json:"synthetic"`
	ClockStart    time.Time      `json:"clock_start"`
	Passed        bool           `json:"passed"`
	Steps         []Step         `json:"steps"`
	LeakCheck     LeakCheck      `json:"leak_check"`
	AuditEvents   int            `json:"audit_events"`
	AuditByAction map[string]int `json:"audit_by_action"`
	Notes         []string       `json:"notes"`
}

type clock struct {
	mu sync.Mutex
	t  time.Time
}

func (c *clock) now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.t
}

func (c *clock) set(t time.Time) {
	c.mu.Lock()
	c.t = t
	c.mu.Unlock()
}

type lockedBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (l *lockedBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuffer) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.String()
}

type runner struct {
	ctx   context.Context
	gw    *gateway.Gateway
	clock *clock
	out   io.Writer
	rep   *Report
	// secrets collects state and nonce values, which only the demo sees.
	secrets []string
}

func (r *runner) step(kind, title, expected, observed, why string) {
	s := Step{N: len(r.rep.Steps) + 1, Title: title, Kind: kind, Expected: expected, Observed: observed, Pass: expected == observed, Why: why}
	r.rep.Steps = append(r.rep.Steps, s)
	mark := "PASS"
	if !s.Pass {
		mark = "FAIL"
		r.rep.Passed = false
	}
	fmt.Fprintf(r.out, "%2d. [%s] %-7s %s\n      expected: %s\n      observed: %s\n", s.N, mark, kind, title, expected, observed)
	if why != "" {
		fmt.Fprintf(r.out, "      why:      %s\n", why)
	}
}

func codeOf(err error) string {
	if err == nil {
		return "ok"
	}
	return string(contract.CodeOf(err))
}

// consent starts a login and plays the user on the synthetic broker's page.
func (r *runner) consent(acct contract.BrokerAccountRef, approve bool) (url.Values, string, error) {
	ticket, err := r.gw.StartLogin(r.ctx, acct.ID)
	if err != nil {
		return nil, "", err
	}
	redirect, err := r.gw.FixtureConsent(ticket.AuthURL.Reveal(), approve)
	if err != nil {
		return nil, "", err
	}
	u, err := url.Parse(redirect)
	if err != nil {
		return nil, "", err
	}
	r.secrets = append(r.secrets, ticket.Nonce.Reveal(), u.Query().Get("state"))
	return u.Query(), ticket.Nonce.Reveal(), nil
}

func (r *runner) login(acct contract.BrokerAccountRef) (contract.TokenMetadata, error) {
	if acct.Broker == contract.BrokerGroww {
		return r.gw.KeyLogin(r.ctx, acct.ID)
	}
	q, nonce, err := r.consent(acct, true)
	if err != nil {
		return contract.TokenMetadata{}, err
	}
	return r.gw.CompleteLogin(r.ctx, acct.Broker, q, nonce)
}

// call makes a consumer request through a handle and describes the outcome.
func (r *runner) call(handleID, consumer string, mode contract.Mode, method, rawURL string) string {
	req, err := http.NewRequestWithContext(r.ctx, method, rawURL, nil)
	if err != nil {
		return "bad request"
	}
	resp, err := r.gw.Client(handleID, gateway.AccessRequest{Mode: mode, Consumer: consumer}).Do(req)
	if err != nil {
		return "refused by gateway: " + codeOf(err)
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	return fmt.Sprintf("forwarded, broker answered HTTP %d", resp.StatusCode)
}

func api(b contract.Broker, path string) string {
	return baseURL + gateway.FixtureBrokerPath + "/" + string(b) + path
}

func ist(t *time.Time) string {
	if t == nil {
		return "unknown"
	}
	return t.In(time.FixedZone("IST", 19800)).Format("2006-01-02 15:04 MST")
}

// Run executes the demo, writing a readable transcript to out.
func Run(ctx context.Context, out io.Writer) (Report, error) {
	rep := Report{
		SchemaVersion: SchemaReport, Mode: contract.ModeFixture, Synthetic: true, Passed: true,
		ClockStart: time.Date(2026, 11, 30, 4, 0, 0, 0, time.UTC), AuditByAction: map[string]int{},
		Notes: []string{
			"Everything here ran offline against the built-in synthetic fixture broker. No real broker, account, credential or market data was involved.",
			"The fixture broker follows each broker's documented wire format as read on the docs-check date. None of it has been verified against a live broker.",
			"The clock is simulated and starts at 09:30 IST on a synthetic trading day, so expiry times are reproducible.",
		},
	}
	dir, err := os.MkdirTemp("", "authgw-demo-")
	if err != nil {
		return rep, err
	}
	defer os.RemoveAll(dir)

	clk := &clock{t: rep.ClockStart}
	logs := &lockedBuffer{}
	gw, err := gateway.Open(ctx, gateway.Config{
		Mode: contract.ModeFixture, DataDir: dir, PublicBaseURL: baseURL, Clock: clk.now, Deterministic: true,
		// Wall-clock timestamps are dropped so that the run is reproducible.
		Logger: slog.New(slog.NewJSONHandler(logs, &slog.HandlerOptions{Level: slog.LevelDebug, ReplaceAttr: func(groups []string, a slog.Attr) slog.Attr {
			if len(groups) == 0 && a.Key == slog.TimeKey {
				return slog.Attr{}
			}
			return a
		}})),
	})
	if err != nil {
		return rep, err
	}
	defer gw.Close()
	r := &runner{ctx: ctx, gw: gw, clock: clk, out: out, rep: &rep}
	fx := gw.Fixture()

	fmt.Fprintf(out, "Broker authentication gateway demo (mode: fixture, offline, synthetic)\nSimulated start: %s\n\n", ist(&rep.ClockStart))

	accts := map[contract.Broker]contract.BrokerAccountRef{}
	for _, b := range contract.Brokers() {
		a, err := gw.RegisterAccount(ctx, b, "demo")
		if err != nil {
			return rep, err
		}
		accts[b] = a
	}

	// Normal flows.
	want := map[contract.Broker]string{
		contract.BrokerUpstox:  "active, expires 2026-12-01 03:30 IST (documented_policy)",
		contract.BrokerZerodha: "active, expires 2026-12-01 06:00 IST (documented_policy)",
		contract.BrokerDhan:    "active, expires 2026-12-01 09:30 IST (broker_response)",
		contract.BrokerGroww:   "active, expires 2026-12-01 06:00 IST (broker_response)",
	}
	why := map[contract.Broker]string{
		contract.BrokerUpstox:  "Upstox tokens end at 03:30 IST the next day whenever they are issued; the response states no expiry, so the documented rule is applied.",
		contract.BrokerZerodha: "Kite Connect tokens end at 06:00 IST the next day; state travels in redirect_params because Kite has no state parameter.",
		contract.BrokerDhan:    "Dhan tokens last 24 hours and the response states the expiry. Dhan returns nothing of ours, so the callback is bound by the browser cookie alone.",
		contract.BrokerGroww:   "Groww has no redirect flow: the user approves the key on Groww, then the gateway requests a token. Tokens end at 06:00 IST.",
	}
	tokens := map[contract.Broker]contract.TokenMetadata{}
	for _, b := range contract.Brokers() {
		tok, err := r.login(accts[b])
		obs := codeOf(err)
		if err == nil {
			obs = fmt.Sprintf("%s, expires %s (%s)", tok.Status, ist(tok.ExpiresAt), tok.ExpiryBasis)
			tokens[b] = tok
		}
		r.step("normal", fmt.Sprintf("User-driven %s authorization", b), want[b], obs, why[b])
	}

	up, zd, dh := accts[contract.BrokerUpstox], accts[contract.BrokerZerodha], accts[contract.BrokerDhan]
	reader, err := gw.GrantHandle(ctx, up.ID, "demo-reader", []contract.Scope{contract.ScopeProfileRead, contract.ScopePortfolioRead}, 0)
	if err != nil {
		return rep, err
	}
	r.step("normal", "Adapter reads the Upstox profile through a scoped handle; it never sees the token",
		"forwarded, broker answered HTTP 200",
		r.call(reader.ID, "demo-reader", contract.ModeFixture, http.MethodGet, api(contract.BrokerUpstox, "/v2/user/profile")), "")

	snap, err := gw.Capabilities(ctx, dh.ID, true)
	obs := codeOf(err)
	if err == nil {
		seg, _ := snap.Lookup("segment.DERIVATIVE")
		data, _ := snap.Lookup("data.api")
		obs = fmt.Sprintf("source=%s partial=%t segment.DERIVATIVE=%s data.api=%s static_ip=%s via %s (%s)",
			snap.Source, snap.Partial, seg.Status, data.Status, snap.StaticIP.Configured, snap.StaticIP.EvidenceSource, snap.StaticIP.PrimaryMasked)
	}
	r.step("normal", "Read-only capability check and static-IP evidence for Dhan",
		"source=fixture partial=false segment.DERIVATIVE=supported data.api=not_entitled static_ip=yes via broker_api_read (203.0.x.x)",
		obs, "The fixture account has derivatives enabled and no data plan. The static IP is read with GET /v2/ip/getIP and stored masked; 203.0.113.10 is a documentation address.")

	_, err = gw.AttestStaticIP(ctx, zd.ID, true, "198.51.100.7", "Kite developer console, IP whitelist, checked by the user")
	zsnap, err2 := gw.Capabilities(ctx, zd.ID, true)
	obs = codeOf(err) + "/" + codeOf(err2)
	if err == nil && err2 == nil {
		obs = fmt.Sprintf("static_ip=%s via %s (%s), requirement=%s", zsnap.StaticIP.Configured, zsnap.StaticIP.EvidenceSource, zsnap.StaticIP.PrimaryMasked, zsnap.StaticIP.Requirement)
	}
	r.step("normal", "Static-IP evidence for Zerodha is recorded as a user attestation",
		"static_ip=yes via user_attestation (198.51.x.x), requirement=required_for_order_apis", obs,
		"Kite has no API to read the IP whitelist, so the gateway records what the user says they configured and labels it as unverified.")

	// Failure cases.
	q, nonce, err := r.consent(accts[contract.BrokerUpstox], true)
	if err != nil {
		return rep, err
	}
	hitsBefore := fx.Hits("upstox POST /v2/login/authorization/token")
	_, err = gw.CompleteLogin(ctx, contract.BrokerUpstox, url.Values{"code": q["code"], "state": {"attacker-chosen-state-attacker-chosen-0000"}}, nonce)
	r.step("failure", "Callback with a forged OAuth state",
		"INVALID_STATE, token endpoint calls: 0",
		fmt.Sprintf("%s, token endpoint calls: %d", codeOf(err), fx.Hits("upstox POST /v2/login/authorization/token")-hitsBefore),
		"The state does not match any login this gateway started, so the code is never exchanged.")
	_, err = gw.CompleteLogin(ctx, contract.BrokerUpstox, q, "nonce-from-another-browser-00000000000000000")
	r.step("failure", "Genuine callback URL replayed from a different browser", "NONCE_MISMATCH", codeOf(err),
		"The state is right but the browser cookie set when the login started is missing.")
	_, err = gw.CompleteLogin(ctx, contract.BrokerUpstox, q, nonce)
	_, err2 = gw.CompleteLogin(ctx, contract.BrokerUpstox, q, nonce)
	r.step("failure", "Same callback used twice", "ok then SESSION_REPLAYED", codeOf(err)+" then "+codeOf(err2),
		"A login session is single use.")

	r.step("failure", "Read-only handle tries to place an order",
		"refused by gateway: SCOPE_DENIED",
		r.call(reader.ID, "demo-reader", contract.ModeFixture, http.MethodPost, api(contract.BrokerUpstox, "/v3/order/place")),
		"The handle holds profile.read and portfolio.read only.")

	dhHandle, err := gw.GrantHandle(ctx, dh.ID, "demo-reader", contract.Scopes(), 0)
	if err != nil {
		return rep, err
	}
	obs = r.call(dhHandle.ID, "demo-reader", contract.ModeFixture, http.MethodPost, api(contract.BrokerDhan, "/v2/ip/setIP"))
	r.step("failure", "Handle with every scope tries to change Dhan's static IP",
		"refused by gateway: WRITE_BLOCKED, setIP calls reaching the broker: 0",
		fmt.Sprintf("%s, setIP calls reaching the broker: %d", obs, fx.Hits("dhan POST /v2/ip/setIP")),
		"Static-IP settings are never changed by the gateway, whatever scopes a handle holds.")

	r.step("failure", "Consumer running in live_read_only mode presents a fixture handle",
		"refused by gateway: MODE_MISMATCH",
		r.call(reader.ID, "demo-reader", contract.ModeLiveReadOnly, http.MethodGet, api(contract.BrokerUpstox, "/v2/user/profile")), "")
	r.step("failure", "Fixture handle aimed at the real Upstox host",
		"refused by gateway: HOST_NOT_ALLOWED",
		r.call(reader.ID, "demo-reader", contract.ModeFixture, http.MethodGet, "https://api.upstox.com/v2/user/profile"),
		"Offline modes have no dialing transport; the request is refused before any connection is attempted.")
	_, err = gateway.Open(ctx, gateway.Config{Mode: contract.ModeLiveReadOnly, DataDir: dir, PublicBaseURL: baseURL, VaultPassphrase: gateway.NewSecret("demo-passphrase-demo-passphrase")})
	r.step("failure", "Opening live_read_only mode without the consent phrase", "CONFIG_INVALID", codeOf(err), "")

	// Expiry.
	_, err = gw.Capabilities(ctx, dh.ID, false)
	dhFresh := codeOf(err)
	upTok, _ := gw.Token(ctx, up.ID)
	profileHits := fx.Hits("upstox GET /v2/user/profile")
	clk.set(time.Date(2026, 11, 30, 22, 5, 0, 0, time.UTC)) // 03:35 IST next day
	obs = r.call(reader.ID, "demo-reader", contract.ModeFixture, http.MethodGet, api(contract.BrokerUpstox, "/v2/user/profile"))
	r.step("failure", "Call after the Upstox token's 03:30 IST expiry",
		"refused by gateway: AUTH_EXPIRED, profile calls reaching the broker: 0",
		fmt.Sprintf("%s, profile calls reaching the broker: %d", obs, fx.Hits("upstox GET /v2/user/profile")-profileHits),
		"The clock was advanced to 03:35 IST. The expired secret is purged from the vault at the same moment.")
	_, err = gw.Capabilities(ctx, dh.ID, false)
	_, err2 = gw.Capabilities(ctx, up.ID, false)
	_, err3 := gw.Capabilities(ctx, dh.ID, true)
	r.step("failure", "Stored capability snapshots requested 18 hours after they were taken",
		"dhan: was ok, now STALE_INPUT, refresh ok; upstox: STALE_INPUT",
		fmt.Sprintf("dhan: was %s, now %s, refresh %s; upstox: %s", dhFresh, codeOf(err), codeOf(err3), codeOf(err2)),
		"Snapshots go stale after 12 hours, and at once when the authorization they were taken under ends. Dhan's token runs until 09:30 IST so a refresh works; Upstox needs reauthorization first. Stale or missing capability data is an error, never an empty or zero answer.")
	clk.set(time.Date(2026, 12, 1, 4, 0, 0, 0, time.UTC)) // 09:30 IST next day
	renewed, err := r.login(up)
	obs = codeOf(err)
	if err == nil {
		obs = fmt.Sprintf("generation %d -> %d; same handle: %s", upTok.Generation, renewed.Generation,
			r.call(reader.ID, "demo-reader", contract.ModeFixture, http.MethodGet, api(contract.BrokerUpstox, "/v2/user/profile")))
	}
	r.step("normal", "User reauthorizes Upstox the next morning; the existing handle works again",
		"generation 2 -> 3; same handle: forwarded, broker answered HTTP 200", obs,
		"Generation 2 was the login completed in the replay step. Expiry suspends handles; it does not revoke them. No OTP or password was entered by the gateway at any point.")

	// Revocation.
	if _, err := r.login(zd); err != nil {
		return rep, err
	}
	zHandle, err := gw.GrantHandle(ctx, zd.ID, "demo-reader", []contract.Scope{contract.ScopeProfileRead}, 0)
	if err != nil {
		return rep, err
	}
	res, err := gw.Revoke(ctx, zd.ID, "user_requested")
	obs = codeOf(err)
	if err == nil {
		obs = fmt.Sprintf("handles_revoked=%d secret_purged=%t broker_revocation=%s; handle: %s", res.HandlesRevoked, res.SecretPurged, res.BrokerRevocation,
			r.call(zHandle.ID, "demo-reader", contract.ModeFixture, http.MethodGet, api(contract.BrokerZerodha, "/user/profile")))
	}
	r.step("failure", "Zerodha access revoked; dependent handle is refused",
		"handles_revoked=1 secret_purged=true broker_revocation=confirmed; handle: refused by gateway: AUTH_REVOKED", obs, "")
	if _, err := r.login(dh); err != nil { // the first Dhan token lapsed at 09:30 IST
		return rep, err
	}
	res, err = gw.Revoke(ctx, dh.ID, "user_requested")
	obs = codeOf(err)
	if err == nil {
		obs = fmt.Sprintf("handles_revoked=%d secret_purged=%t broker_revocation=%s; handle: %s", res.HandlesRevoked, res.SecretPurged, res.BrokerRevocation,
			r.call(dhHandle.ID, "demo-reader", contract.ModeFixture, http.MethodGet, api(contract.BrokerDhan, "/v2/profile")))
	}
	r.step("failure", "Dhan access revoked although Dhan has no revocation endpoint",
		"handles_revoked=1 secret_purged=true broker_revocation=unsupported; handle: refused by gateway: AUTH_REVOKED", obs,
		"Local access ends at once. The result says plainly that the token may stay valid at the broker until it lapses.")

	// Health and audit.
	h := gw.Health(ctx)
	states := map[string]int{}
	for _, a := range h.Accounts {
		states[a.AuthState]++
	}
	r.step("normal", "Health reports per-account authorization state",
		"status=ok authorized=1 reauthorization_required=1 revoked=2",
		fmt.Sprintf("status=%s authorized=%d reauthorization_required=%d revoked=%d", h.Status, states["authorized"], states["reauthorization_required"], states["revoked"]),
		"Upstox was reauthorized, Groww's token ended at 06:00 IST, Zerodha and Dhan were revoked. Needing reauthorization is a normal daily state, so the gateway itself still reports ok.")

	evs, err := gw.Audit(ctx, 0, 1000)
	if err != nil {
		return rep, err
	}
	rep.AuditEvents = len(evs)
	for _, e := range evs {
		rep.AuditByAction[e.Action]++
	}

	// Leak check over everything the run wrote.
	secrets := append(append([]string{}, r.secrets...), fx.IssuedSecrets()...)
	secrets = append(secrets, gw.KnownSecrets()...)
	logText := logs.String()
	rep.LeakCheck.LogBytes = len(logText)
	seen := map[string]bool{}
	var files [][]byte
	_ = filepath.WalkDir(dir, func(p string, d os.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			if b, err := os.ReadFile(p); err == nil {
				files = append(files, b)
			}
		}
		return nil
	})
	rep.LeakCheck.FilesScanned = len(files)
	for _, s := range secrets {
		if len(s) < 6 || seen[s] {
			continue
		}
		seen[s] = true
		rep.LeakCheck.SecretsChecked++
		if strings.Contains(logText, s) {
			rep.LeakCheck.Findings++
		}
		for _, f := range files {
			if bytes.Contains(f, []byte(s)) {
				rep.LeakCheck.Findings++
			}
		}
	}
	r.step("normal", "No token, code, state, nonce or app secret appears in logs or stored files",
		"findings=0", fmt.Sprintf("findings=%d", rep.LeakCheck.Findings),
		fmt.Sprintf("%d distinct secrets searched for in %d files and %d bytes of debug logs.", rep.LeakCheck.SecretsChecked, rep.LeakCheck.FilesScanned, rep.LeakCheck.LogBytes))

	fmt.Fprintf(out, "\n%d audit events recorded. ", rep.AuditEvents)
	if rep.Passed {
		fmt.Fprintf(out, "All %d steps behaved as expected.\n", len(rep.Steps))
	} else {
		fmt.Fprintf(out, "Some steps did NOT behave as expected.\n")
	}
	return rep, nil
}
