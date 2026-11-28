package broker

import (
	"context"
	"encoding/json"
	"net/http"
	"net/url"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
)

// upstox implements the standard OAuth 2.0 authorization-code flow documented
// at https://upstox.com/developer/api-documentation/authentication/.
type upstox struct{ base }

func newUpstox(cfg Config) *upstox {
	const reserved = "session endpoints are reserved to the gateway"
	return &upstox{base{
		broker: contract.BrokerUpstox,
		cfg:    cfg,
		scopes: contract.Scopes(),
		rules: []rule{
			{methods: "*", prefix: "/v2/login", deny: reserved},
			{methods: "*", prefix: "/v2/logout", deny: reserved},
			{methods: "*", prefix: "/v2/totp-login", deny: "PIN and TOTP login is never automated"},
			{methods: "GET", prefix: "/v2/user/profile", scope: contract.ScopeProfileRead},
			{methods: "GET", prefix: "/v2/user/get-funds-and-margin", scope: contract.ScopePortfolioRead},
			{methods: "GET", prefix: "/v2/portfolio", scope: contract.ScopePortfolioRead},
			{methods: "GET", prefix: "/v2/order", scope: contract.ScopeOrdersRead},
			{methods: "GET", prefix: "/v2/market-quote", scope: contract.ScopeMarketDataRead},
			{methods: "GET", prefix: "/v2/historical-candle", scope: contract.ScopeMarketDataRead},
			{methods: "GET", prefix: "/v3/historical-candle", scope: contract.ScopeMarketDataRead},
			{methods: "GET", prefix: "/v2/option", scope: contract.ScopeMarketDataRead},
			{methods: "POST", prefix: "/v2/order/place", scope: contract.ScopeOrdersWrite},
			{methods: "POST", prefix: "/v3/order/place", scope: contract.ScopeOrdersWrite},
			{methods: "POST", prefix: "/v2/order/multi/place", scope: contract.ScopeOrdersWrite},
			{methods: "PUT", prefix: "/v2/order/modify", scope: contract.ScopeOrdersWrite},
			{methods: "PUT", prefix: "/v3/order/modify", scope: contract.ScopeOrdersWrite},
			{methods: "DELETE", prefix: "/v2/order/cancel", scope: contract.ScopeOrdersWrite},
			{methods: "DELETE", prefix: "/v3/order/cancel", scope: contract.ScopeOrdersWrite},
		},
	}}
}

func (c *upstox) Binding() StateBinding { return BindQueryState }

// Scopes narrows the sandbox to what Upstox documents as sandbox-enabled:
// place, modify and cancel order.
func (c *upstox) Scopes() []contract.Scope {
	if c.cfg.Mode == contract.ModeSandbox {
		return []contract.Scope{contract.ScopeOrdersWrite}
	}
	return c.base.Scopes()
}

func (c *upstox) StartLogin(_ context.Context, r StartRequest) (LoginStart, error) {
	if c.cfg.Mode == contract.ModeSandbox {
		return LoginStart{}, c.unsupported("redirect login (sandbox tokens are generated in the Upstox developer console and imported)")
	}
	if err := c.requireApp(); err != nil {
		return LoginStart{}, err
	}
	q := url.Values{
		"response_type": {"code"},
		"client_id":     {c.cfg.App.ClientID},
		"redirect_uri":  {r.RedirectURI},
		"state":         {r.State},
	}
	return LoginStart{AuthURL: c.cfg.Endpoints.AuthBase + "/v2/login/authorization/dialog?" + q.Encode()}, nil
}

func (c *upstox) ParseCallback(q url.Values) (Callback, error) {
	cb := Callback{State: q.Get("state")}
	if q.Get("error") != "" {
		cb.Denied = true
		return cb, nil
	}
	code := q.Get("code")
	if code == "" {
		return cb, contract.Errorf(contract.CodeInvalidInput, "upstox callback is missing the authorization code")
	}
	cb.Code = redact.NewSecret(code)
	return cb, nil
}

func (c *upstox) Exchange(ctx context.Context, r ExchangeRequest) (Grant, error) {
	if err := c.requireApp(); err != nil {
		return Grant{}, err
	}
	form := url.Values{
		"code":          {r.Code.Reveal()},
		"client_id":     {c.cfg.App.ClientID},
		"client_secret": {c.cfg.App.ClientSecret.Reveal()},
		"redirect_uri":  {r.RedirectURI},
		"grant_type":    {"authorization_code"},
	}
	resp, err := c.send(ctx, "token_exchange", http.MethodPost, c.cfg.Endpoints.APIBase+"/v2/login/authorization/token",
		map[string]string{"Content-Type": "application/x-www-form-urlencoded"}, form.Encode(), false)
	if err != nil {
		return Grant{}, err
	}
	if resp.Status != http.StatusOK {
		return Grant{}, c.httpFailure(contract.CodeTokenExchangeFailed, "token exchange", resp)
	}
	var out struct {
		AccessToken string `json:"access_token"`
		UserID      string `json:"user_id"`
	}
	if err := json.Unmarshal(resp.Body, &out); err != nil || out.AccessToken == "" {
		return Grant{}, contract.Errorf(contract.CodeTokenExchangeFailed, "upstox token exchange returned no access token")
	}
	// The response also carries an extended_token for long-lived read access.
	// The gateway deliberately discards it: it is not needed and would outlive
	// the daily session.
	return Grant{AccessToken: redact.NewSecret(out.AccessToken), BrokerUserID: out.UserID}, nil
}

func (c *upstox) KeyLogin(context.Context) (Grant, error) {
	return Grant{}, c.unsupported("key-approval login")
}

func (c *upstox) ImportAllowed() bool { return true }

// ExpiryPolicy: access tokens last until 03:30 IST the following day whenever
// they were generated. Sandbox tokens last 30 days from generation, which the
// gateway cannot observe at import, so no policy expiry is offered for them.
func (c *upstox) ExpiryPolicy(issuedAt time.Time) (time.Time, bool) {
	if c.cfg.Mode == contract.ModeSandbox {
		return time.Time{}, false
	}
	return nextDailyCutoff(issuedAt, 3, 30), true
}

func (c *upstox) Authorize(req *http.Request, cred Credential) {
	req.Header.Set("Authorization", "Bearer "+cred.AccessToken.Reveal())
	if req.Header.Get("Accept") == "" {
		req.Header.Set("Accept", "application/json")
	}
}

func (c *upstox) Revoke(ctx context.Context, cred Credential) error {
	if c.cfg.Mode == contract.ModeSandbox {
		return c.unsupported("broker-side logout")
	}
	resp, err := c.send(ctx, "logout", http.MethodDelete, c.cfg.Endpoints.APIBase+"/v2/logout",
		map[string]string{"Authorization": "Bearer " + cred.AccessToken.Reveal()}, "", false)
	if err != nil {
		return err
	}
	if resp.Status != http.StatusOK {
		return c.httpFailure(contract.CodeSourceUnavailable, "logout", resp)
	}
	return nil
}

func (c *upstox) Probe(ctx context.Context, call ProbeCall) ProbeResult {
	res := ProbeResult{StaticIP: contract.StaticIPEvidence{
		Requirement:    "unknown",
		Configured:     "unknown",
		EvidenceSource: "none",
		Note:           "No Upstox read endpoint for static-IP settings was verified; check the developer console and record an attestation.",
	}}
	if c.cfg.Mode == contract.ModeSandbox {
		const doc = "documented:https://upstox.com/developer/api-documentation/sandbox/"
		res.Capabilities = []contract.Capability{
			capability("api.orders.write", contract.CapabilitySupported, doc, "Sandbox covers place, modify and cancel order only."),
			capability("api.profile.read", contract.CapabilityUnsupported, doc, "Not sandbox-enabled."),
			capability("api.portfolio.read", contract.CapabilityUnsupported, doc, "Not sandbox-enabled."),
			capability("api.marketdata.read", contract.CapabilityUnsupported, doc, "Not sandbox-enabled."),
		}
		res.Warnings = append(res.Warnings, "Upstox sandbox has no read endpoints to probe; capabilities are documented defaults, not observations.")
		return res
	}
	const ev = "broker_api:GET /v2/user/profile"
	res.Attempted = 1
	resp, err := call(ctx, "/v2/user/profile")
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
			IsActive   *bool    `json:"is_active"`
			DDPI       *bool    `json:"ddpi"`
		} `json:"data"`
	}
	if err := json.Unmarshal(resp.Body, &out); err != nil {
		res.Failed = 1
		res.Warnings = append(res.Warnings, "profile response could not be parsed; account capabilities are unknown")
		res.Capabilities = append(res.Capabilities, capability("account.active", contract.CapabilityUnknown, ev, "unparseable profile response"))
		return res
	}
	res.Capabilities = append(res.Capabilities, boolCapability("account.active", out.Data.IsActive, ev))
	res.Capabilities = append(res.Capabilities, boolCapability("account.ddpi", out.Data.DDPI, ev))
	res.Capabilities = append(res.Capabilities, listCapabilities("exchange", out.Data.Exchanges, ev)...)
	res.Capabilities = append(res.Capabilities, listCapabilities("product", out.Data.Products, ev)...)
	res.Capabilities = append(res.Capabilities, listCapabilities("order_type", out.Data.OrderTypes, ev)...)
	return res
}

// boolCapability maps a tri-state flag: a missing field stays unknown.
func boolCapability(name string, v *bool, evidence string) contract.Capability {
	switch {
	case v == nil:
		return capability(name, contract.CapabilityUnknown, evidence, "field absent from broker response")
	case *v:
		return capability(name, contract.CapabilitySupported, evidence, "")
	default:
		return capability(name, contract.CapabilityNotEntitled, evidence, "")
	}
}

func (c *upstox) Descriptor() Descriptor {
	return Descriptor{
		Broker:       contract.BrokerUpstox,
		DisplayName:  "Upstox Developer API",
		CheckedOn:    DocsCheckedOn,
		StateBinding: BindQueryState,
		Flows: []FlowDoc{
			{Name: "redirect_callback", Supported: true, Summary: "OAuth 2.0 authorization code: browser to /v2/login/authorization/dialog with client_id, redirect_uri, response_type=code and state; callback returns code and state; server POSTs the single-use code to /v2/login/authorization/token."},
			{Name: "manual_import", Supported: true, Summary: "Token generated by the user in the Upstox developer console (the only way to get a sandbox token) and imported over stdin."},
			{Name: "semi_automated_request", Supported: false, Summary: "Access Token Request API with approval in the Upstox app and delivery to a notifier webhook. Not implemented."},
			{Name: "pin_totp", Supported: false, Summary: "POST /v2/totp-login/authorization/token with PIN and TOTP. Never implemented: the gateway does not handle OTPs or PINs."},
		},
		TokenExpiry: "Access token expires at 03:30 IST the day after it is generated, whatever time it was generated. Sandbox tokens are valid for 30 days. The extended_token returned by the token API is discarded.",
		Revocation:  "DELETE /v2/logout with the access token ends the session.",
		Sandbox:     "Documented sandbox on api-sandbox.upstox.com for place, modify and cancel order only. Sandbox tokens cannot be used for live transactions.",
		StaticIP:    "Not verified from Upstox documentation on the check date; treated as unknown until the user records an attestation.",
		Prerequisites: []string{
			"An app created on Upstox Developer Apps, giving an API key (client_id) and API secret (client_secret).",
			"A redirect URI registered on the app that exactly matches the gateway callback URL.",
			"An account with at least one active segment; otherwise the token API refuses to issue a token.",
			"For sandbox: a separate sandbox app (one per user) and a token generated from it.",
		},
		NotAutomated: []string{"Login, PIN and OTP/TOTP entry happen only on upstox.com."},
		Modes: map[contract.Mode]string{
			contract.ModeFixture:      "supported against the offline fixture broker",
			contract.ModePaper:        "supported against the offline fixture broker",
			contract.ModeSandbox:      "supported: import a console-generated sandbox token; orders.write scope only",
			contract.ModeLiveReadOnly: "supported: redirect login or manual import; read scopes only",
		},
		Sources: []string{
			"https://upstox.com/developer/api-documentation/authentication/",
			"https://upstox.com/developer/api-documentation/get-token/",
			"https://upstox.com/developer/api-documentation/logout/",
			"https://upstox.com/developer/api-documentation/get-profile/",
			"https://upstox.com/developer/api-documentation/sandbox/",
			"https://github.com/upstox/upstox-python/blob/master/upstox_client/configuration.py",
		},
		Verification: unverifiedLive,
	}
}
