package broker

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
)

// dhan implements DhanHQ v2's API key and secret consent flow, as documented at
// https://dhanhq.co/docs/v2/authentication/ and implemented in the official
// DhanHQ-py SDK.
type dhan struct{ base }

func newDhan(cfg Config) *dhan {
	const ip = "static-IP settings are never changed by the gateway"
	return &dhan{base{
		broker: contract.BrokerDhan,
		cfg:    cfg,
		scopes: contract.Scopes(),
		rules: []rule{
			{methods: "*", prefix: "/v2/ip/setIP", deny: ip},
			{methods: "*", prefix: "/v2/ip/modifyIP", deny: ip},
			{methods: "*", prefix: "/v2/RenewToken", deny: "session endpoints are reserved to the gateway"},
			{methods: "GET", prefix: "/v2/profile", scope: contract.ScopeProfileRead},
			{methods: "GET", prefix: "/v2/ip/getIP", scope: contract.ScopeProfileRead},
			{methods: "GET", prefix: "/v2/holdings", scope: contract.ScopePortfolioRead},
			{methods: "GET", prefix: "/v2/positions", scope: contract.ScopePortfolioRead},
			{methods: "GET", prefix: "/v2/fundlimit", scope: contract.ScopePortfolioRead},
			{methods: "GET", prefix: "/v2/orders", scope: contract.ScopeOrdersRead},
			{methods: "GET", prefix: "/v2/trades", scope: contract.ScopeOrdersRead},
			// Dhan's market data reads are POST requests.
			{methods: "POST", prefix: "/v2/marketfeed", scope: contract.ScopeMarketDataRead},
			{methods: "POST", prefix: "/v2/charts", scope: contract.ScopeMarketDataRead},
			{methods: "POST", prefix: "/v2/optionchain", scope: contract.ScopeMarketDataRead},
			{methods: "POST PUT DELETE", prefix: "/v2/orders", scope: contract.ScopeOrdersWrite},
		},
	}}
}

// Binding: Dhan redirects with only its own tokenId, so the callback is bound
// to the session by the gateway's browser cookie alone.
func (c *dhan) Binding() StateBinding { return BindNonceCookie }

func (c *dhan) appHeaders() map[string]string {
	return map[string]string{"app_id": c.cfg.App.ClientID, "app_secret": c.cfg.App.ClientSecret.Reveal()}
}

var consentIDRE = regexp.MustCompile(`^[A-Za-z0-9\-]{8,64}$`)

// StartLogin runs step 1 (generate consent) server-side and returns the
// browser URL for step 2.
func (c *dhan) StartLogin(ctx context.Context, _ StartRequest) (LoginStart, error) {
	if err := c.requireApp(); err != nil {
		return LoginStart{}, err
	}
	if c.cfg.App.BrokerClientID == "" {
		return LoginStart{}, contract.Errorf(contract.CodeConfigInvalid, "dhan client ID is not configured")
	}
	q := url.Values{"client_id": {c.cfg.App.BrokerClientID}}
	resp, err := c.send(ctx, "generate_consent", http.MethodPost, c.cfg.Endpoints.AuthBase+"/app/generate-consent?"+q.Encode(), c.appHeaders(), "", false)
	if err != nil {
		return LoginStart{}, err
	}
	if resp.Status != http.StatusOK {
		return LoginStart{}, c.httpFailure(contract.CodeSourceUnavailable, "generate consent", resp)
	}
	var out struct {
		ConsentAppID string `json:"consentAppId"`
		Status       string `json:"status"`
	}
	if err := json.Unmarshal(resp.Body, &out); err != nil || out.Status != "success" || !consentIDRE.MatchString(out.ConsentAppID) {
		return LoginStart{}, contract.Errorf(contract.CodeSourceUnavailable, "dhan did not return a usable consent session")
	}
	return LoginStart{
		AuthURL:  c.cfg.Endpoints.AuthBase + "/login/consentApp-login?" + url.Values{"consentAppId": {out.ConsentAppID}}.Encode(),
		FlowData: map[string]string{"consent_app_id": out.ConsentAppID},
	}, nil
}

func (c *dhan) ParseCallback(q url.Values) (Callback, error) {
	id := q.Get("tokenId")
	if id == "" {
		return Callback{}, contract.Errorf(contract.CodeInvalidInput, "dhan callback is missing the token ID")
	}
	return Callback{Code: redact.NewSecret(id)}, nil
}

// Exchange runs step 3 (consume consent). It is a GET, but it consumes a
// single-use tokenId, so it is never retried.
func (c *dhan) Exchange(ctx context.Context, r ExchangeRequest) (Grant, error) {
	if err := c.requireApp(); err != nil {
		return Grant{}, err
	}
	q := url.Values{"tokenId": {r.Code.Reveal()}}
	resp, err := c.send(ctx, "token_exchange", http.MethodGet, c.cfg.Endpoints.AuthBase+"/app/consumeApp-consent?"+q.Encode(), c.appHeaders(), "", false)
	if err != nil {
		return Grant{}, err
	}
	if resp.Status != http.StatusOK {
		return Grant{}, c.httpFailure(contract.CodeTokenExchangeFailed, "token exchange", resp)
	}
	var out struct {
		DhanClientID string `json:"dhanClientId"`
		AccessToken  string `json:"accessToken"`
		ExpiryTime   string `json:"expiryTime"`
	}
	if err := json.Unmarshal(resp.Body, &out); err != nil || out.AccessToken == "" {
		return Grant{}, contract.Errorf(contract.CodeTokenExchangeFailed, "dhan token exchange returned no access token")
	}
	g := Grant{AccessToken: redact.NewSecret(out.AccessToken), BrokerUserID: out.DhanClientID}
	if t, ok := parseBrokerTime(out.ExpiryTime); ok {
		g.ExpiresAt = &t
	}
	return g, nil
}

func (c *dhan) KeyLogin(context.Context) (Grant, error) {
	return Grant{}, c.unsupported("key-approval login")
}

// ImportAllowed: a 24-hour token generated by the user on web.dhan.co.
func (c *dhan) ImportAllowed() bool { return true }

// ExpiryPolicy: access tokens are valid for 24 hours from generation.
func (c *dhan) ExpiryPolicy(issuedAt time.Time) (time.Time, bool) {
	return issuedAt.Add(24 * time.Hour).UTC(), true
}

func (c *dhan) Authorize(req *http.Request, cred Credential) {
	req.Header.Set("access-token", cred.AccessToken.Reveal())
	id := cred.BrokerUserID
	if id == "" {
		id = c.cfg.App.BrokerClientID
	}
	if id != "" {
		req.Header.Set("client-id", id)
	}
}

func (c *dhan) Revoke(context.Context, Credential) error {
	return c.unsupported("broker-side token revocation (no documented endpoint; the token lapses within 24 hours)")
}

func (c *dhan) Probe(ctx context.Context, call ProbeCall) ProbeResult {
	res := ProbeResult{Attempted: 2, StaticIP: contract.StaticIPEvidence{
		Requirement:    "required_for_order_apis",
		Configured:     "unknown",
		EvidenceSource: "none",
		Reference:      "https://dhanhq.co/docs/v2/authentication/",
	}}

	const evProfile = "broker_api:GET /v2/profile"
	if resp, err := call(ctx, "/v2/profile"); err != nil || resp.Status != http.StatusOK {
		res.Failed++
		res.Warnings = append(res.Warnings, "profile endpoint unavailable; account capabilities are unknown")
		res.Capabilities = append(res.Capabilities, capability("account.active", contract.CapabilityUnknown, evProfile, "profile endpoint unavailable"))
	} else {
		var p map[string]any
		if json.Unmarshal(resp.Body, &p) != nil {
			res.Failed++
			res.Warnings = append(res.Warnings, "profile response could not be parsed; account capabilities are unknown")
			res.Capabilities = append(res.Capabilities, capability("account.active", contract.CapabilityUnknown, evProfile, "unparseable profile response"))
		} else {
			res.Capabilities = append(res.Capabilities, capability("account.active", contract.CapabilitySupported, evProfile, "authenticated profile read succeeded"))
			if seg, ok := p["activeSegment"].(string); ok {
				var names []string
				for _, s := range strings.Split(seg, ",") {
					names = append(names, strings.ReplaceAll(strings.TrimSpace(s), " ", "_"))
				}
				res.Capabilities = append(res.Capabilities, listCapabilities("segment", names, evProfile)...)
			}
			res.Capabilities = append(res.Capabilities, flagCapability("account.ddpi", p["ddpi"], evProfile))
			res.Capabilities = append(res.Capabilities, flagCapability("data.api", p["dataPlan"], evProfile))
		}
	}

	const evIP = "broker_api:GET /v2/ip/getIP"
	if resp, err := call(ctx, "/v2/ip/getIP"); err != nil || resp.Status != http.StatusOK {
		res.Failed++
		res.Warnings = append(res.Warnings, "static-IP read endpoint unavailable; configuration is unknown")
		res.StaticIP.Note = "GET /v2/ip/getIP was unavailable."
	} else {
		var ipCfg map[string]any
		if json.Unmarshal(resp.Body, &ipCfg) != nil {
			res.Failed++
			res.Warnings = append(res.Warnings, "static-IP response could not be parsed; configuration is unknown")
		} else {
			primary, secondary := ipField(ipCfg, "primary"), ipField(ipCfg, "secondary")
			now := c.now()
			res.StaticIP.EvidenceSource = "broker_api_read"
			res.StaticIP.CheckedAt = &now
			res.StaticIP.PrimaryMasked, res.StaticIP.SecondaryMasked = MaskIP(primary), MaskIP(secondary)
			if primary != "" {
				res.StaticIP.Configured = "yes"
			} else {
				res.StaticIP.Configured = "no"
			}
			res.StaticIP.Note = "Read with GET /v2/ip/getIP. The gateway never calls setIP or modifyIP."
		}
	}
	return res
}

// ipField finds an address value by a loose key match, because the response
// field names were not verified against a live account.
func ipField(m map[string]any, which string) string {
	for k, v := range m {
		lk := strings.ToLower(k)
		if strings.Contains(lk, which) && strings.Contains(lk, "ip") && !strings.Contains(lk, "date") {
			if s, ok := v.(string); ok {
				return strings.TrimSpace(s)
			}
		}
	}
	return ""
}

// flagCapability maps Dhan's "Active"/"Deactive" strings and booleans.
func flagCapability(name string, v any, evidence string) contract.Capability {
	switch x := v.(type) {
	case bool:
		return boolCapability(name, &x, evidence)
	case string:
		switch strings.ToLower(strings.TrimSpace(x)) {
		case "active", "true", "yes":
			return capability(name, contract.CapabilitySupported, evidence, "")
		case "deactive", "inactive", "false", "no":
			return capability(name, contract.CapabilityNotEntitled, evidence, "")
		}
	}
	return capability(name, contract.CapabilityUnknown, evidence, "field absent or unrecognised in broker response")
}

// parseBrokerTime parses the timestamp formats brokers return. A value with no
// zone is read as IST, which is never later than reading it as UTC, so the
// gateway errs towards expiring a token early.
func parseBrokerTime(s string) (time.Time, bool) {
	s = strings.TrimSpace(s)
	if s == "" {
		return time.Time{}, false
	}
	if t, err := time.Parse(time.RFC3339, s); err == nil {
		return t.UTC(), true
	}
	for _, layout := range []string{"2006-01-02T15:04:05.999999999", "2006-01-02T15:04:05", "2006-01-02 15:04:05"} {
		if t, err := time.ParseInLocation(layout, s, IST); err == nil {
			return t.UTC(), true
		}
	}
	return time.Time{}, false
}

func (c *dhan) Descriptor() Descriptor {
	return Descriptor{
		Broker:       contract.BrokerDhan,
		DisplayName:  "DhanHQ API v2",
		CheckedOn:    DocsCheckedOn,
		StateBinding: BindNonceCookie,
		Flows: []FlowDoc{
			{Name: "redirect_callback", Supported: true, Summary: "API key and secret consent flow: server POSTs auth.dhan.co/app/generate-consent?client_id={dhanClientId} with app_id and app_secret headers to get a consentAppId; browser opens /login/consentApp-login?consentAppId=...; Dhan redirects to the registered URL with tokenId; server GETs /app/consumeApp-consent?tokenId=... with the same headers."},
			{Name: "manual_import", Supported: true, Summary: "24-hour access token generated by the user on web.dhan.co and imported over stdin."},
			{Name: "pin_totp", Supported: false, Summary: "POST /app/generateAccessToken with PIN and TOTP. Never implemented: the gateway does not handle OTPs or PINs."},
			{Name: "renew_token", Supported: false, Summary: "GET /v2/RenewToken extends an active token by 24 hours. Not implemented; the user reauthorizes instead."},
		},
		TokenExpiry: "Access tokens are valid for 24 hours from generation. API key and secret are valid for 12 months. Up to 25 consent sessions can be generated per day.",
		Revocation:  "No token revocation endpoint was verified. The gateway deletes its copy; the token stays valid at Dhan until it lapses (at most 24 hours).",
		Sandbox:     fmt.Sprintf("No sandbox is assumed (per the repository engineering contract of %s). Sandbox mode is unsupported for Dhan.", DocsCheckedOn),
		StaticIP:    "Required for all order placement, modification and cancellation APIs. GET /v2/ip/getIP reads the configured primary and secondary IP; setIP and modifyIP change it and are locked for 7 days after a change. The gateway only reads.",
		Prerequisites: []string{
			"An API key and secret generated under 'Access DhanHQ APIs' on web.dhan.co, with the gateway callback as the redirect URL.",
			"The account's Dhan client ID, which the consent call needs up front.",
			"A Data API subscription if market-data endpoints are needed; trading APIs are free.",
			"A whitelisted static IP before any order API is used (outside this gateway's scope).",
		},
		NotAutomated: []string{"Login and 2FA (OTP, PIN, password) happen only on auth.dhan.co."},
		Modes: map[contract.Mode]string{
			contract.ModeFixture:      "supported against the offline fixture broker",
			contract.ModePaper:        "supported against the offline fixture broker",
			contract.ModeSandbox:      "unsupported: no sandbox assumed",
			contract.ModeLiveReadOnly: "supported: consent redirect or manual import; read scopes only",
		},
		Sources: []string{
			"https://dhanhq.co/docs/v2/authentication/",
			"https://dhanhq.co/docs/v2/releases/",
			"https://github.com/dhan-oss/DhanHQ-py/blob/main/src/dhanhq/auth.py",
			"https://dhan.co/support/platforms/dhanhq-api/what-is-the-maximum-validity-of-an-api-access-token-in-dhan-apis/",
		},
		Verification: unverifiedLive + " The Dhan documentation site did not render for direct reading on the check date; the flow was confirmed from the official DhanHQ-py SDK source and indexed copies of the documentation. Profile and getIP response field names are unverified and parsed leniently.",
	}
}
