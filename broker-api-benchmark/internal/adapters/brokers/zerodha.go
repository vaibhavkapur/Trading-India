package brokers

import (
	"context"
	"encoding/json"
	"net/http"
	"net/url"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// zerodha implements Kite Connect v3 market quotes.
//
// Checked on DocsCheckedOn:
//   - https://kite.trade/docs/connect/v3/market-quotes/ (endpoints, fields)
//   - https://kite.trade/docs/connect/v3/exceptions/ (error types, rate limits)
type zerodha struct{}

const (
	kiteQuotesDoc = "https://kite.trade/docs/connect/v3/market-quotes/"
	kiteErrorsDoc = "https://kite.trade/docs/connect/v3/exceptions/"
	// kiteTimeLayout is the documented shape "2021-06-08 15:45:56".
	kiteTimeLayout = "2006-01-02 15:04:05"
)

func (zerodha) Profile() Profile {
	return Profile{
		Broker:           domain.Zerodha,
		LiveBaseURL:      "https://api.kite.trade",
		CredentialFields: []string{"api_key", "access_token"},
		InstrumentKeys:   []string{"exchange_tradingsymbol"},
		Endpoints: []Endpoint{
			{
				Operation: domain.OpQuoteLTP, Method: http.MethodGet, Path: "/quote/ltp", RateGroup: "quote",
				SourceTs:     domain.SourceTsNone,
				Verification: verified(kiteQuotesDoc, "Response carries instrument_token and last_price only."),
			},
			{
				Operation: domain.OpQuoteFull, Method: http.MethodGet, Path: "/quote", RateGroup: "quote",
				SourceTs: domain.SourceTsQuoteTime, SourceTsField: "timestamp", SourceTsResolution: domain.Duration(time.Second),
				Verification: verified(kiteQuotesDoc, "timestamp is \"the exchange timestamp of the quote packet\". "+
					"The documentation does not state its time zone; Asia/Kolkata is assumed."),
			},
		},
		RateGroups: []RateGroup{
			{Name: "quote", Budgets: []domain.RateBudget{budget(1, time.Second)},
				Verification: verified(kiteErrorsDoc, "Quote: 1 request per second.")},
			streamGroup(),
		},
		LiveStreamUnsupported: "Kite streams binary quote packets over wss://ws.kite.trade; no decoder is implemented.",
	}
}

func (z zerodha) BuildRequest(ctx context.Context, baseURL string, op domain.Operation, inst domain.InstrumentRef, cred Credential) (*http.Request, error) {
	ep, key, err := prepare(z.Profile(), op, inst, cred, "exchange_tradingsymbol")
	if err != nil {
		return nil, err
	}
	u := baseURL + ep.Path + "?" + url.Values{"i": {key}}.Encode()
	req, err := http.NewRequestWithContext(ctx, ep.Method, u, nil)
	if err != nil {
		return nil, domain.E(domain.CodeInvalidInput, "building request: %v", err)
	}
	req.Header.Set("X-Kite-Version", "3")
	req.Header.Set("Authorization", "token "+cred["api_key"].Reveal()+":"+cred["access_token"].Reveal())
	return req, nil
}

func (zerodha) Parse(op domain.Operation, inst domain.InstrumentRef, status int, header http.Header, body []byte) Parsed {
	p := Parsed{Status: ClassifyHTTP(status), RetryAfter: RetryAfter(header)}
	var env struct {
		Status    string `json:"status"`
		ErrorType string `json:"error_type"`
		Data      map[string]struct {
			Timestamp *string `json:"timestamp"`
		} `json:"data"`
	}
	jsonErr := json.Unmarshal(body, &env)
	if p.Status != domain.StatusOK {
		if jsonErr == nil {
			p.BrokerCode = env.ErrorType
			// Kite signals an expired or invalid session with HTTP 403 and
			// TokenException; other 403s are entitlement problems.
			switch env.ErrorType {
			case "TokenException":
				p.Status = domain.StatusAuthError
			case "PermissionException":
				p.Status = domain.StatusPermissionDenied
			}
		}
		return p
	}
	if jsonErr != nil || env.Status != "success" {
		p.Status = domain.StatusMalformedResponse
		return p
	}
	// "If there is no data available for a given key, the key will be absent
	// from the response."
	q, ok := env.Data[inst.BrokerKeys[domain.Zerodha]["exchange_tradingsymbol"]]
	if !ok {
		p.Status = domain.StatusNoData
		return p
	}
	if op == domain.OpQuoteFull && q.Timestamp != nil && *q.Timestamp != "" {
		p.sourceTs(time.ParseInLocation(kiteTimeLayout, *q.Timestamp, domain.IST))
	}
	return p
}

// prepare resolves the endpoint and the primary instrument key and checks the
// credential. It is shared by all adapters.
func prepare(p Profile, op domain.Operation, inst domain.InstrumentRef, cred Credential, keyName string) (Endpoint, string, error) {
	if op.IsStream() {
		return Endpoint{}, "", domain.EF(domain.CodeUnsupportedCapability, "endpoint", "%s is a streaming operation, not a REST request", op)
	}
	ep, err := p.Endpoint(op)
	if err != nil {
		return Endpoint{}, "", err
	}
	keys, err := inst.KeysFor(p.Broker)
	if err != nil {
		return Endpoint{}, "", err
	}
	for _, k := range p.InstrumentKeys {
		if keys[k] == "" {
			return Endpoint{}, "", domain.EF(domain.CodeMissingCapability, "instrument_id",
				"instrument %s lacks identifier %q for broker %s", inst.InstrumentID, k, p.Broker)
		}
	}
	if err := cred.Require(p); err != nil {
		return Endpoint{}, "", err
	}
	return ep, keys[keyName], nil
}
