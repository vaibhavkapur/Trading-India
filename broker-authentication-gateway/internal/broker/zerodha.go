package broker

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/url"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
)

// zerodha implements the Kite Connect v3 login flow documented at
// https://kite.trade/docs/connect/v3/user/.
type zerodha struct{ base }

func newZerodha(cfg Config) *zerodha {
	return &zerodha{base{
		broker: contract.BrokerZerodha,
		cfg:    cfg,
		scopes: contract.Scopes(),
		rules: []rule{
			{methods: "*", prefix: "/session", deny: "session endpoints are reserved to the gateway"},
			{methods: "GET", prefix: "/user/profile", scope: contract.ScopeProfileRead},
			{methods: "GET", prefix: "/user/margins", scope: contract.ScopePortfolioRead},
			{methods: "GET", prefix: "/portfolio", scope: contract.ScopePortfolioRead},
			{methods: "GET", prefix: "/orders", scope: contract.ScopeOrdersRead},
			{methods: "GET", prefix: "/trades", scope: contract.ScopeOrdersRead},
			{methods: "GET", prefix: "/quote", scope: contract.ScopeMarketDataRead},
			{methods: "GET", prefix: "/instruments", scope: contract.ScopeMarketDataRead},
			{methods: "POST PUT DELETE", prefix: "/orders", scope: contract.ScopeOrdersWrite},
		},
	}}
}

func (c *zerodha) Binding() StateBinding { return BindRedirectParams }

// StartLogin sends the user to the Kite login page. Kite has no state
// parameter, so the state travels in redirect_params, which Kite appends
// unchanged to the registered redirect URL.
func (c *zerodha) StartLogin(_ context.Context, r StartRequest) (LoginStart, error) {
	if err := c.requireApp(); err != nil {
		return LoginStart{}, err
	}
	q := url.Values{
		"v":               {"3"},
		"api_key":         {c.cfg.App.ClientID},
		"redirect_params": {url.Values{"state": {r.State}}.Encode()},
	}
	return LoginStart{AuthURL: c.cfg.Endpoints.AuthBase + "/connect/login?" + q.Encode()}, nil
}

func (c *zerodha) ParseCallback(q url.Values) (Callback, error) {
	cb := Callback{State: q.Get("state")}
	if st := q.Get("status"); st != "" && st != "success" {
		cb.Denied = true
		return cb, nil
	}
	tok := q.Get("request_token")
	if tok == "" {
		return cb, contract.Errorf(contract.CodeInvalidInput, "zerodha callback is missing the request token")
	}
	cb.Code = redact.NewSecret(tok)
	return cb, nil
}

func (c *zerodha) Exchange(ctx context.Context, r ExchangeRequest) (Grant, error) {
	if err := c.requireApp(); err != nil {
		return Grant{}, err
	}
	sum := sha256.Sum256([]byte(c.cfg.App.ClientID + r.Code.Reveal() + c.cfg.App.ClientSecret.Reveal()))
	form := url.Values{
		"api_key":       {c.cfg.App.ClientID},
		"request_token": {r.Code.Reveal()},
		"checksum":      {hex.EncodeToString(sum[:])},
	}
	resp, err := c.send(ctx, "token_exchange", http.MethodPost, c.cfg.Endpoints.APIBase+"/session/token",
		map[string]string{"Content-Type": "application/x-www-form-urlencoded", "X-Kite-Version": "3"}, form.Encode(), false)
	if err != nil {
		return Grant{}, err
	}
	if resp.Status != http.StatusOK {
		return Grant{}, c.httpFailure(contract.CodeTokenExchangeFailed, "token exchange", resp)
	}
	var out struct {
		Data struct {
			AccessToken string `json:"access_token"`
			UserID      string `json:"user_id"`
		} `json:"data"`
	}
	if err := json.Unmarshal(resp.Body, &out); err != nil || out.Data.AccessToken == "" {
		return Grant{}, contract.Errorf(contract.CodeTokenExchangeFailed, "zerodha token exchange returned no access token")
	}
	return Grant{AccessToken: redact.NewSecret(out.Data.AccessToken), BrokerUserID: out.Data.UserID}, nil
}

func (c *zerodha) KeyLogin(context.Context) (Grant, error) {
	return Grant{}, c.unsupported("key-approval login")
}

// ImportAllowed is false: Kite access tokens only come out of the login flow.
func (c *zerodha) ImportAllowed() bool { return false }

// ExpiryPolicy: the access token expires at 06:00 IST the next day unless it
// is invalidated earlier.
func (c *zerodha) ExpiryPolicy(issuedAt time.Time) (time.Time, bool) {
	return nextDailyCutoff(issuedAt, 6, 0), true
}

func (c *zerodha) Authorize(req *http.Request, cred Credential) {
	req.Header.Set("Authorization", "token "+c.cfg.App.ClientID+":"+cred.AccessToken.Reveal())
	req.Header.Set("X-Kite-Version", "3")
}

// Revoke calls Kite's logout. Kite takes the access token in the query string,
// so this URL must never be logged; the HTTP client strips URLs from errors.
func (c *zerodha) Revoke(ctx context.Context, cred Credential) error {
	q := url.Values{"api_key": {c.cfg.App.ClientID}, "access_token": {cred.AccessToken.Reveal()}}
	resp, err := c.send(ctx, "logout", http.MethodDelete, c.cfg.Endpoints.APIBase+"/session/token?"+q.Encode(),
		map[string]string{"X-Kite-Version": "3"}, "", false)
	if err != nil {
		return err
	}
	if resp.Status != http.StatusOK {
		return c.httpFailure(contract.CodeSourceUnavailable, "logout", resp)
	}
	return nil
}

func (c *zerodha) Probe(ctx context.Context, call ProbeCall) ProbeResult {
	res := ProbeResult{Attempted: 1, StaticIP: contract.StaticIPEvidence{
		Requirement:    "required_for_order_apis",
		Configured:     "unknown",
		EvidenceSource: "none",
		Reference:      "https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip",
		Note:           "Kite Connect has no documented API to read the IP whitelist; check the developer console profile and record an attestation. Market data, order book and positions are not IP-restricted.",
	}}
	const ev = "broker_api:GET /user/profile"
	resp, err := call(ctx, "/user/profile")
	if err != nil || resp.Status != http.StatusOK {
		res.Failed = 1
		res.Warnings = append(res.Warnings, "profile endpoint unavailable; account capabilities are unknown")
		res.Capabilities = append(res.Capabilities, capability("account.active", contract.CapabilityUnknown, ev, "profile endpoint unavailable"))
		return res
	}
	var out struct {
		Data struct {
			Exchanges  []string `json:"exchanges"`
			Products   []string `json:"products"`
			OrderTypes []string `json:"order_types"`
		} `json:"data"`
	}
	if err := json.Unmarshal(resp.Body, &out); err != nil {
		res.Failed = 1
		res.Warnings = append(res.Warnings, "profile response could not be parsed; account capabilities are unknown")
		res.Capabilities = append(res.Capabilities, capability("account.active", contract.CapabilityUnknown, ev, "unparseable profile response"))
		return res
	}
	// Kite's profile has no explicit active flag; a successful authenticated
	// read is the evidence.
	res.Capabilities = append(res.Capabilities, capability("account.active", contract.CapabilitySupported, ev, "authenticated profile read succeeded"))
	res.Capabilities = append(res.Capabilities, listCapabilities("exchange", out.Data.Exchanges, ev)...)
	res.Capabilities = append(res.Capabilities, listCapabilities("product", out.Data.Products, ev)...)
	res.Capabilities = append(res.Capabilities, listCapabilities("order_type", out.Data.OrderTypes, ev)...)
	return res
}

func (c *zerodha) Descriptor() Descriptor {
	return Descriptor{
		Broker:       contract.BrokerZerodha,
		DisplayName:  "Zerodha Kite Connect v3",
		CheckedOn:    DocsCheckedOn,
		StateBinding: BindRedirectParams,
		Flows: []FlowDoc{
			{Name: "redirect_callback", Supported: true, Summary: "Browser to kite.zerodha.com/connect/login?v=3&api_key=...; Kite redirects to the registered URL with request_token; server POSTs request_token and checksum = SHA-256(api_key + request_token + api_secret) to /session/token."},
			{Name: "manual_import", Supported: false, Summary: "Not offered: Kite access tokens are only issued by the login flow."},
		},
		TokenExpiry: "Access token expires at 06:00 IST the next day (regulatory requirement), or earlier on API logout or a master logout from Kite web.",
		Revocation:  "DELETE /session/token?api_key=...&access_token=... invalidates the token. The token is in the query string, so the URL is never logged.",
		Sandbox:     "No sandbox is documented. Sandbox mode is unsupported for Zerodha.",
		StaticIP:    "Required for API order placement from 1 April 2026. Set under IP Whitelist in the Kite Connect developer profile; up to two IPs; one change per calendar week. Market data, order book and positions are not IP-restricted. No read API is documented.",
		Prerequisites: []string{
			"A Kite Connect developer account and app, giving an api_key and api_secret.",
			"A redirect URL registered on the app that matches the gateway callback URL (Kite does not accept one at request time).",
			"Whatever Kite Connect plan the intended endpoints need; entitlement is not implied by having a trading account.",
		},
		NotAutomated: []string{"Login, password and 2FA/TOTP entry happen only on kite.zerodha.com."},
		Modes: map[contract.Mode]string{
			contract.ModeFixture:      "supported against the offline fixture broker",
			contract.ModePaper:        "supported against the offline fixture broker",
			contract.ModeSandbox:      "unsupported: no documented sandbox",
			contract.ModeLiveReadOnly: "supported: redirect login; read scopes only",
		},
		Sources: []string{
			"https://kite.trade/docs/connect/v3/user/",
			"https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip",
		},
		Verification: unverifiedLive,
	}
}
