// Package brokers maps broker-neutral, read-only operations onto each
// broker's documented REST endpoints and classifies their responses.
//
// An adapter performs no I/O. It builds a request and parses a response; the
// probe package owns transport, timing and the read-only guard. The same
// adapter code therefore runs against the fixture mock and, when explicitly
// enabled, against a live host.
package brokers

import (
	"context"
	"log/slog"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// DocsCheckedOn is the date the official documentation was last read for the
// profiles in this package. See docs/assumptions.md for what was checked.
const DocsCheckedOn = "2026-11-28"

// Verification states.
const (
	Verified   = "verified"
	Unverified = "unverified"
)

// Verification records whether a fact was checked against official
// documentation, when, and where.
type Verification struct {
	Status    string `json:"status"`
	CheckedOn string `json:"checked_on,omitempty"`
	SourceURL string `json:"source_url,omitempty"`
	Notes     string `json:"notes,omitempty"`
}

// OK reports whether the fact was verified.
func (v Verification) OK() bool { return v.Status == Verified }

// Endpoint is one broker's implementation of an operation.
type Endpoint struct {
	Operation domain.Operation `json:"operation"`
	Method    string           `json:"method"`
	Path      string           `json:"path"`
	// RateGroup names the budget this endpoint draws from. Endpoints in the
	// same group share one limiter.
	RateGroup string `json:"rate_group"`
	// SourceTs is the kind of source timestamp the response carries, the
	// field it comes from and its resolution.
	SourceTs           domain.SourceTsKind `json:"source_ts"`
	SourceTsField      string              `json:"source_ts_field,omitempty"`
	SourceTsResolution domain.Duration     `json:"source_ts_resolution,omitempty"`
	Verification       Verification        `json:"verification"`
}

// String is "METHOD /path".
func (e Endpoint) String() string { return e.Method + " " + e.Path }

// RateGroup is a documented set of budgets shared by one or more endpoints.
type RateGroup struct {
	Name         string              `json:"name"`
	Budgets      []domain.RateBudget `json:"budgets"`
	Verification Verification        `json:"verification"`
}

// StreamGroup is the rate group of streaming connection attempts. No broker
// documents a reconnect rate, so its budget is a conservative fixture value.
const StreamGroup = "stream_connect"

// Profile is the static description of one broker.
type Profile struct {
	Broker      domain.BrokerID `json:"broker"`
	LiveBaseURL string          `json:"live_base_url"`
	// CredentialFields names the secrets the adapter needs.
	CredentialFields []string `json:"credential_fields"`
	// InstrumentKeys names the identifiers required in InstrumentRef.BrokerKeys.
	InstrumentKeys []string    `json:"instrument_keys"`
	Endpoints      []Endpoint  `json:"endpoints"`
	RateGroups     []RateGroup `json:"rate_groups"`
	// LiveStreamUnsupported explains why the live websocket feed is not
	// implemented for this broker.
	LiveStreamUnsupported string `json:"live_stream_unsupported"`
}

// Endpoint returns the endpoint for op.
func (p Profile) Endpoint(op domain.Operation) (Endpoint, error) {
	for _, e := range p.Endpoints {
		if e.Operation == op {
			return e, nil
		}
	}
	return Endpoint{}, domain.EF(domain.CodeMissingCapability, "endpoint", "broker %s has no endpoint for operation %s", p.Broker, op)
}

// Group returns the rate group with the given name.
func (p Profile) Group(name string) (RateGroup, error) {
	for _, g := range p.RateGroups {
		if g.Name == name {
			return g, nil
		}
	}
	return RateGroup{}, domain.E(domain.CodeInternal, "broker %s has no rate group %q", p.Broker, name)
}

// GroupFor returns the rate group an operation draws from.
func (p Profile) GroupFor(op domain.Operation) (RateGroup, error) {
	if op.IsStream() {
		return p.Group(StreamGroup)
	}
	e, err := p.Endpoint(op)
	if err != nil {
		return RateGroup{}, err
	}
	return p.Group(e.RateGroup)
}

// Secret is a credential value that redacts itself wherever it is printed,
// logged or serialised. Reveal is the only way to read it.
type Secret string

const redacted = "[REDACTED]"

// Reveal returns the secret value. Call it only when building a request.
func (s Secret) Reveal() string { return string(s) }

// String implements fmt.Stringer.
func (Secret) String() string { return redacted }

// GoString implements fmt.GoStringer.
func (Secret) GoString() string { return redacted }

// MarshalText implements encoding.TextMarshaler (and therefore JSON).
func (Secret) MarshalText() ([]byte, error) { return []byte(redacted), nil }

// LogValue implements slog.LogValuer.
func (Secret) LogValue() slog.Value { return slog.StringValue(redacted) }

// Credential holds the secrets of one broker session by field name.
type Credential map[string]Secret

// Require checks that every field the profile needs is present and non-empty.
func (c Credential) Require(p Profile) error {
	for _, f := range p.CredentialFields {
		if c[f] == "" {
			return domain.EF(domain.CodePermissionDenied, "credential."+f, "missing credential field for broker %s", p.Broker)
		}
	}
	return nil
}

// Parsed is what an adapter extracts from a response.
type Parsed struct {
	Status domain.Status
	// SourceTs is nil when the response carried no usable source timestamp.
	SourceTs *time.Time
	// SourceTsInvalid is set when a timestamp was present but unusable.
	SourceTsInvalid bool
	// RetryAfter is the server's backoff hint, or 0.
	RetryAfter time.Duration
	// BrokerCode is the broker's own error code or type, if any.
	BrokerCode string
}

// Adapter builds requests for and parses responses of one broker.
type Adapter interface {
	Profile() Profile
	// BuildRequest returns the read-only request that performs op for inst.
	BuildRequest(ctx context.Context, baseURL string, op domain.Operation, inst domain.InstrumentRef, cred Credential) (*http.Request, error)
	// Parse classifies the response of op and extracts its source timestamp.
	Parse(op domain.Operation, inst domain.InstrumentRef, status int, header http.Header, body []byte) Parsed
}

var registry = map[domain.BrokerID]Adapter{
	domain.Dhan:    dhan{},
	domain.Groww:   groww{},
	domain.Upstox:  upstox{},
	domain.Zerodha: zerodha{},
}

// Get returns the adapter of a broker.
func Get(b domain.BrokerID) (Adapter, error) {
	a, ok := registry[b]
	if !ok {
		return nil, domain.EF(domain.CodeInvalidInput, "broker", "unknown broker %q", b)
	}
	return a, nil
}

// ClassifyHTTP maps an HTTP status code to a probe status. Broker-specific
// error bodies may refine the result.
func ClassifyHTTP(code int) domain.Status {
	switch {
	case code >= 200 && code < 300:
		return domain.StatusOK
	case code == http.StatusUnauthorized:
		return domain.StatusAuthError
	case code == http.StatusForbidden:
		return domain.StatusPermissionDenied
	case code == http.StatusTooManyRequests:
		return domain.StatusRateLimited
	case code >= 400 && code < 500:
		return domain.StatusClientError
	case code >= 500 && code < 600:
		return domain.StatusServerError
	}
	return domain.StatusMalformedResponse
}

// maxRetryAfter caps a server-supplied backoff hint.
const maxRetryAfter = 5 * time.Minute

// RetryAfter reads a Retry-After header given in seconds. HTTP-date values
// are ignored because they would depend on wall-clock agreement.
func RetryAfter(h http.Header) time.Duration {
	v := strings.TrimSpace(h.Get("Retry-After"))
	if v == "" {
		return 0
	}
	secs, err := strconv.ParseFloat(v, 64)
	if err != nil || secs <= 0 {
		return 0
	}
	d := time.Duration(secs * float64(time.Second))
	if d > maxRetryAfter {
		d = maxRetryAfter
	}
	return d
}

// minPlausibleTs rejects sentinel timestamps such as 1970 or 1980 that some
// sources send when they have no value.
var minPlausibleTs = time.Date(2000, 1, 1, 0, 0, 0, 0, time.UTC)

// sourceTs fills the timestamp fields of p from a parse attempt.
func (p *Parsed) sourceTs(t time.Time, err error) {
	if err != nil || t.Before(minPlausibleTs) {
		p.SourceTsInvalid = true
		return
	}
	p.SourceTs = &t
}

func verified(url, notes string) Verification {
	return Verification{Status: Verified, CheckedOn: DocsCheckedOn, SourceURL: url, Notes: notes}
}

func unverified(url, notes string) Verification {
	return Verification{Status: Unverified, SourceURL: url, Notes: notes}
}

func budget(n int, w time.Duration) domain.RateBudget {
	return domain.RateBudget{MaxRequests: n, Window: domain.Duration(w)}
}

// streamGroup is the fixture-only budget for streaming connection attempts.
func streamGroup() RateGroup {
	return RateGroup{
		Name:    StreamGroup,
		Budgets: []domain.RateBudget{budget(1, time.Second)},
		Verification: unverified("", "No broker documents a websocket reconnect rate. "+
			"This conservative budget applies to the fixture feed only."),
	}
}

// OperationCapability is one row of the capability matrix.
type OperationCapability struct {
	Operation domain.Operation `json:"operation"`
	Endpoint  string           `json:"endpoint,omitempty"`
	RateGroup string           `json:"rate_group"`
	Fixture   bool             `json:"fixture"`
	// LiveReadOnly is true only for verified REST endpoints.
	LiveReadOnly bool                `json:"live_read_only"`
	Reason       string              `json:"reason,omitempty"`
	SourceTs     domain.SourceTsKind `json:"source_ts"`
	Verification *Verification       `json:"verification,omitempty"`
}

// BrokerCapabilities describes one broker in the capability matrix.
type BrokerCapabilities struct {
	Profile
	Operations []OperationCapability `json:"operations"`
}

// CapabilityMatrix is the dated statement of what each broker supports.
type CapabilityMatrix struct {
	SchemaVersion string               `json:"schema_version"`
	DocsCheckedOn string               `json:"docs_checked_on"`
	Brokers       []BrokerCapabilities `json:"brokers"`
}

// Matrix builds the capability matrix for all brokers.
func Matrix() CapabilityMatrix {
	m := CapabilityMatrix{SchemaVersion: domain.SchemaCapabilityMatrix, DocsCheckedOn: DocsCheckedOn}
	for _, b := range domain.AllBrokers() {
		p := registry[b].Profile()
		bc := BrokerCapabilities{Profile: p}
		for _, op := range []domain.Operation{domain.OpQuoteLTP, domain.OpQuoteFull, domain.OpWSTicks} {
			bc.Operations = append(bc.Operations, Capability(p, op))
		}
		m.Brokers = append(m.Brokers, bc)
	}
	sort.Slice(m.Brokers, func(i, j int) bool { return m.Brokers[i].Broker < m.Brokers[j].Broker })
	return m
}

// Capability reports how a broker supports an operation.
func Capability(p Profile, op domain.Operation) OperationCapability {
	if op.IsStream() {
		return OperationCapability{
			Operation: op, RateGroup: StreamGroup, Fixture: true, LiveReadOnly: false,
			Reason: p.LiveStreamUnsupported, SourceTs: domain.SourceTsQuoteTime,
		}
	}
	e, err := p.Endpoint(op)
	if err != nil {
		return OperationCapability{Operation: op, Reason: "no endpoint for this operation", SourceTs: domain.SourceTsNone}
	}
	c := OperationCapability{
		Operation: op, Endpoint: e.String(), RateGroup: e.RateGroup, Fixture: true,
		SourceTs: e.SourceTs, Verification: &e.Verification,
	}
	g, _ := p.Group(e.RateGroup)
	switch {
	case !e.Verification.OK():
		c.Reason = "endpoint not verified against official documentation"
	case !g.Verification.OK():
		c.Reason = "rate budget not verified against official documentation"
	default:
		c.LiveReadOnly = true
	}
	return c
}

// CheckLive fails unless op may be used against the broker's live host.
func CheckLive(p Profile, op domain.Operation) error {
	c := Capability(p, op)
	if c.LiveReadOnly {
		return nil
	}
	if op.IsStream() {
		return domain.EF(domain.CodeUnsupportedCapability, "endpoint", "broker %s: live %s is not supported: %s", p.Broker, op, c.Reason)
	}
	if c.Endpoint == "" {
		return domain.EF(domain.CodeMissingCapability, "endpoint", "broker %s: %s", p.Broker, c.Reason)
	}
	return domain.EF(domain.CodeUnverifiedCapability, "endpoint", "broker %s: %s (%s): %s", p.Broker, op, c.Endpoint, c.Reason)
}
