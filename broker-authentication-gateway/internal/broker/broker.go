// Package broker holds the per-broker connectors. A connector knows one
// broker's approved authorization flow, how to sign a request, how to classify
// an endpoint into a gateway scope, and which read-only endpoints reveal the
// account's capabilities. Connectors never store anything.
package broker

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"path"
	"regexp"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
)

// IST is India Standard Time. Broker session cut-offs are defined in it.
var IST = time.FixedZone("IST", 5*3600+30*60)

// Endpoints are the base URLs a connector talks to in one mode.
type Endpoints struct {
	// AuthBase is the browser-facing login host. Empty when the broker has no
	// redirect flow in this mode.
	AuthBase string `json:"auth_base,omitempty"`
	// APIBase is the server-to-server API host.
	APIBase string `json:"api_base"`
}

// AppCredentials identify the user's own API app at the broker.
type AppCredentials struct {
	ClientID     string
	ClientSecret redact.Secret
	// BrokerClientID is the broker's account identifier where the flow needs
	// it up front (Dhan). It is treated as sensitive.
	BrokerClientID string
}

// Configured reports whether both halves of the app credential are present.
func (a AppCredentials) Configured() bool { return a.ClientID != "" && !a.ClientSecret.IsZero() }

// Credential is the decrypted vault record for one token.
type Credential struct {
	AccessToken  redact.Secret
	BrokerUserID string
}

// StartRequest begins a redirect login.
type StartRequest struct {
	State       string
	RedirectURI string
}

// LoginStart is where to send the user's browser.
type LoginStart struct {
	AuthURL  string
	FlowData map[string]string
}

// Callback is what the broker sent back to the redirect URI.
type Callback struct {
	// Code is the single-use value to exchange (authorization code, Kite
	// request_token or Dhan tokenId).
	Code redact.Secret
	// State is the returned state, empty when the broker does not round-trip
	// one.
	State string
	// Denied is set when the broker reported that the user did not consent.
	Denied bool
}

// ExchangeRequest swaps a callback code for a token.
type ExchangeRequest struct {
	Code        redact.Secret
	RedirectURI string
	FlowData    map[string]string
}

// Grant is a freshly issued token and what the broker said about it.
type Grant struct {
	AccessToken  redact.Secret
	BrokerUserID string
	// ExpiresAt is set only when the broker's response stated an expiry.
	ExpiresAt *time.Time
}

// StateBinding says how a login callback is tied to the session that started
// it.
type StateBinding string

const (
	// BindQueryState: the broker returns our state parameter unchanged.
	BindQueryState StateBinding = "state_parameter"
	// BindRedirectParams: the broker returns caller-supplied redirect
	// parameters, in which we carry the state.
	BindRedirectParams StateBinding = "redirect_params_state"
	// BindNonceCookie: the broker returns nothing of ours, so the callback is
	// bound only by the gateway's browser cookie.
	BindNonceCookie StateBinding = "nonce_cookie_only"
	// BindNone: the broker has no redirect flow.
	BindNone StateBinding = "not_applicable"
)

// Classification is the result of mapping an outbound request to a scope.
type Classification struct {
	Scope contract.Scope
	// Known is false for endpoints with no rule; those are denied.
	Known bool
	// Denied is set for endpoints the gateway never forwards, with the reason.
	Denied string
}

// ProbeCall performs an authorized, read-only GET against the API base.
type ProbeCall func(ctx context.Context, path string) (*Response, error)

// ProbeResult is what a read-only capability probe found.
type ProbeResult struct {
	Capabilities []contract.Capability
	StaticIP     contract.StaticIPEvidence
	// Attempted and Failed count the read endpoints tried.
	Attempted int
	Failed    int
	Warnings  []string
}

// Connector is one broker in one mode.
type Connector interface {
	Broker() contract.Broker
	Mode() contract.Mode
	Descriptor() Descriptor
	Endpoints() Endpoints
	// Scopes is the ceiling of what a token may be used for in this mode.
	Scopes() []contract.Scope
	Binding() StateBinding

	// Redirect flow. Each returns UNSUPPORTED_CAPABILITY when the broker has
	// no redirect flow in this mode.
	StartLogin(ctx context.Context, r StartRequest) (LoginStart, error)
	ParseCallback(q url.Values) (Callback, error)
	Exchange(ctx context.Context, r ExchangeRequest) (Grant, error)

	// KeyLogin obtains a token with the app key after the user has approved it
	// on the broker's own site. UNSUPPORTED_CAPABILITY elsewhere.
	KeyLogin(ctx context.Context) (Grant, error)
	// ImportAllowed reports whether a user-supplied token may be imported.
	ImportAllowed() bool

	// ExpiryPolicy is the documented expiry for a token issued at t.
	ExpiryPolicy(issuedAt time.Time) (time.Time, bool)
	// Authorize signs an outbound request.
	Authorize(req *http.Request, cred Credential)
	// Revoke ends the session at the broker. UNSUPPORTED_CAPABILITY when the
	// broker documents no such call.
	Revoke(ctx context.Context, cred Credential) error
	// Classify maps a request to a scope, relative to the API base.
	Classify(method string, u *url.URL) Classification
	// Probe runs the broker's read-only capability checks.
	Probe(ctx context.Context, call ProbeCall) ProbeResult
}

// Config builds a connector.
type Config struct {
	Mode      contract.Mode
	Endpoints Endpoints
	App       AppCredentials
	HTTP      *Client
	Now       func() time.Time
}

// rule maps a method and path prefix to a scope, or denies it outright.
type rule struct {
	methods string // space separated; "*" matches any
	prefix  string
	scope   contract.Scope
	deny    string
}

type base struct {
	broker contract.Broker
	cfg    Config
	rules  []rule
	scopes []contract.Scope
}

func (b *base) Broker() contract.Broker { return b.broker }
func (b *base) Mode() contract.Mode     { return b.cfg.Mode }
func (b *base) Endpoints() Endpoints    { return b.cfg.Endpoints }

func (b *base) Scopes() []contract.Scope {
	out := make([]contract.Scope, 0, len(b.scopes))
	for _, s := range b.scopes {
		if s.AllowedIn(b.cfg.Mode) {
			out = append(out, s)
		}
	}
	return out
}

func (b *base) now() time.Time { return b.cfg.Now().UTC() }

func (b *base) unsupported(what string) error {
	return contract.Errorf(contract.CodeUnsupportedCapability, "%s does not support %s in %s mode", b.broker, what, b.cfg.Mode)
}

func (b *base) requireApp() error {
	if !b.cfg.App.Configured() {
		return contract.Errorf(contract.CodeConfigInvalid, "%s app credentials are not configured", b.broker)
	}
	return nil
}

// matchPrefix matches a path against a rule prefix on segment boundaries.
func matchPrefix(p, prefix string) bool {
	return p == prefix || strings.HasPrefix(p, prefix+"/")
}

// Classify implements Connector for every broker using its rule table. Paths
// that are not in canonical form are rejected so that "/a/../b" cannot be
// classified as one endpoint and served as another.
func (b *base) Classify(method string, u *url.URL) Classification {
	api, err := url.Parse(b.cfg.Endpoints.APIBase)
	if err != nil || u == nil || u.Host != api.Host || u.Scheme != api.Scheme {
		return Classification{}
	}
	if u.RawPath != "" || u.Path == "" || path.Clean(u.Path) != u.Path || strings.Contains(u.Path, "//") {
		return Classification{Denied: "request path is not in canonical form"}
	}
	rel, ok := strings.CutPrefix(u.Path, strings.TrimSuffix(api.Path, "/"))
	if !ok || !strings.HasPrefix(rel, "/") {
		return Classification{}
	}
	for _, r := range b.rules {
		if !matchPrefix(rel, r.prefix) {
			continue
		}
		if r.methods != "*" && !containsWord(r.methods, method) {
			continue
		}
		if r.deny != "" {
			return Classification{Denied: r.deny}
		}
		return Classification{Scope: r.scope, Known: true}
	}
	return Classification{}
}

func containsWord(list, w string) bool {
	for _, f := range strings.Fields(list) {
		if f == w {
			return true
		}
	}
	return false
}

// send builds and sends a server-to-server call.
func (b *base) send(ctx context.Context, op, method, rawURL string, hdr map[string]string, body string, safeRead bool) (*Response, error) {
	var rd io.Reader
	if body != "" {
		rd = strings.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, rawURL, rd)
	if err != nil {
		return nil, contract.Errorf(contract.CodeInternal, "%s: cannot build %s request", b.broker, op)
	}
	req.Header.Set("Accept", "application/json")
	for k, v := range hdr {
		req.Header.Set(k, v)
	}
	return b.cfg.HTTP.Do(ctx, string(b.broker)+"."+op, req, safeRead)
}

var brokerCodeRE = regexp.MustCompile(`^[A-Za-z0-9_.\-]{1,40}$`)

// brokerErrorCode pulls a short machine code out of an error body. Only a
// strict pattern is accepted so that nothing free-form reaches a message.
func brokerErrorCode(body []byte) string {
	var probe struct {
		ErrorCode string `json:"errorCode"`
		ErrorType string `json:"error_type"`
		Errors    []struct {
			ErrorCode string `json:"errorCode"`
			Code      string `json:"error_code"`
		} `json:"errors"`
		Error struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	// The "error" field is a string for some brokers; ignore a type mismatch.
	_ = json.Unmarshal(body, &probe)
	cands := []string{probe.ErrorCode, probe.ErrorType, probe.Error.Code}
	for _, e := range probe.Errors {
		cands = append(cands, e.ErrorCode, e.Code)
	}
	for _, c := range cands {
		if c != "" && brokerCodeRE.MatchString(c) {
			return " (" + c + ")"
		}
	}
	return ""
}

func (b *base) httpFailure(code contract.Code, op string, resp *Response) *contract.Error {
	e := contract.Errorf(code, "%s %s failed: HTTP %d%s", b.broker, op, resp.Status, brokerErrorCode(resp.Body))
	if resp.Status >= 500 {
		e.Retryable = true
	}
	return e
}

// NextDailyCutoff returns the first occurrence of hh:mm IST strictly after t.
func NextDailyCutoff(t time.Time, hour, minute int) time.Time {
	return nextDailyCutoff(t, hour, minute)
}

func nextDailyCutoff(t time.Time, hour, minute int) time.Time {
	l := t.In(IST)
	c := time.Date(l.Year(), l.Month(), l.Day(), hour, minute, 0, 0, IST)
	if !c.After(l) {
		c = c.AddDate(0, 0, 1)
	}
	return c.UTC()
}

// TokenClaimExpiry reads the exp claim of a JWT-shaped token without verifying
// it. The claim is used only to shorten how long the gateway trusts a token,
// never to extend it.
func TokenClaimExpiry(token string) (time.Time, bool) {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return time.Time{}, false
	}
	payload, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(parts[1], "="))
	if err != nil {
		return time.Time{}, false
	}
	var claims struct {
		Exp json.Number `json:"exp"`
	}
	dec := json.NewDecoder(strings.NewReader(string(payload)))
	dec.UseNumber()
	if err := dec.Decode(&claims); err != nil {
		return time.Time{}, false
	}
	sec, err := claims.Exp.Int64()
	if err != nil || sec <= 0 {
		return time.Time{}, false
	}
	// Some issuers write milliseconds.
	if sec > 1e11 {
		sec /= 1000
	}
	return time.Unix(sec, 0).UTC(), true
}

// MaskIP hides the host part of an address: "203.0.113.10" becomes
// "203.0.x.x". Anything unparseable is fully masked.
func MaskIP(s string) string {
	s = strings.TrimSpace(s)
	if s == "" {
		return ""
	}
	if parts := strings.Split(s, "."); len(parts) == 4 {
		return parts[0] + "." + parts[1] + ".x.x"
	}
	if parts := strings.Split(s, ":"); len(parts) > 2 {
		return parts[0] + ":" + parts[1] + ":x"
	}
	return "masked"
}

func capability(name string, st contract.CapabilityStatus, evidence, detail string) contract.Capability {
	return contract.Capability{Name: name, Status: st, Evidence: evidence, Detail: detail}
}

// listCapabilities turns a broker's enabled-values list into capabilities.
func listCapabilities(prefix string, values []string, evidence string) []contract.Capability {
	out := make([]contract.Capability, 0, len(values))
	seen := map[string]bool{}
	for _, v := range values {
		v = strings.ToUpper(strings.TrimSpace(v))
		if v == "" || seen[v] || !brokerCodeRE.MatchString(v) {
			continue
		}
		seen[v] = true
		out = append(out, capability(prefix+"."+v, contract.CapabilitySupported, evidence, ""))
	}
	return out
}
