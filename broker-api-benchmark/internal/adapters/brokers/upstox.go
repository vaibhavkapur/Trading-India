package brokers

import (
	"context"
	"encoding/json"
	"net/http"
	"net/url"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// upstox implements Upstox market quotes (API v2).
//
// Checked on DocsCheckedOn:
//   - https://upstox.com/developer/api-documentation/get-full-market-quote/
//   - https://upstox.com/developer/api-documentation/ltp/
//   - https://upstox.com/developer/api-documentation/rate-limiting/
type upstox struct{}

const (
	upstoxFullDoc = "https://upstox.com/developer/api-documentation/get-full-market-quote/"
	upstoxLTPDoc  = "https://upstox.com/developer/api-documentation/ltp/"
	upstoxRateDoc = "https://upstox.com/developer/api-documentation/rate-limiting/"
)

func (upstox) Profile() Profile {
	// "Limits apply per API and per user, so heavy use of one API does not
	// slow down another": each endpoint has its own group.
	standard := []domain.RateBudget{budget(50, time.Second), budget(500, time.Minute), budget(2000, 30*time.Minute)}
	rate := verified(upstoxRateDoc, "Standard APIs: 50 per second, 500 per minute, 2,000 per 30 minutes, applied per API.")
	return Profile{
		Broker:           domain.Upstox,
		LiveBaseURL:      "https://api.upstox.com",
		CredentialFields: []string{"access_token"},
		InstrumentKeys:   []string{"instrument_key"},
		Endpoints: []Endpoint{
			{
				Operation: domain.OpQuoteLTP, Method: http.MethodGet, Path: "/v2/market-quote/ltp", RateGroup: "market_quote_ltp",
				SourceTs: domain.SourceTsNone,
				Verification: verified(upstoxLTPDoc, "Documented as deprecated in favour of LTP Quotes V3, "+
					"whose reference page could not be retrieved. Response carries last_price and instrument_token only."),
			},
			{
				Operation: domain.OpQuoteFull, Method: http.MethodGet, Path: "/v2/market-quote/quotes", RateGroup: "market_quote_full",
				SourceTs: domain.SourceTsQuoteTime, SourceTsField: "timestamp", SourceTsResolution: domain.Duration(time.Millisecond),
				Verification: verified(upstoxFullDoc, "timestamp is the time \"at which the feeds was updated\", "+
					"RFC 3339 with milliseconds and offset. Response keys differ from the requested instrument_key; "+
					"entries are matched on instrument_token."),
			},
		},
		RateGroups: []RateGroup{
			{Name: "market_quote_ltp", Budgets: standard, Verification: rate},
			{Name: "market_quote_full", Budgets: standard, Verification: rate},
			streamGroup(),
		},
		LiveStreamUnsupported: "Market Data Feed V3 is protobuf over an authorised websocket URL; no decoder is implemented.",
	}
}

func (x upstox) BuildRequest(ctx context.Context, baseURL string, op domain.Operation, inst domain.InstrumentRef, cred Credential) (*http.Request, error) {
	ep, key, err := prepare(x.Profile(), op, inst, cred, "instrument_key")
	if err != nil {
		return nil, err
	}
	u := baseURL + ep.Path + "?" + url.Values{"instrument_key": {key}}.Encode()
	req, err := http.NewRequestWithContext(ctx, ep.Method, u, nil)
	if err != nil {
		return nil, domain.E(domain.CodeInvalidInput, "building request: %v", err)
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Authorization", "Bearer "+cred["access_token"].Reveal())
	return req, nil
}

func (upstox) Parse(op domain.Operation, inst domain.InstrumentRef, status int, header http.Header, body []byte) Parsed {
	p := Parsed{Status: ClassifyHTTP(status), RetryAfter: RetryAfter(header)}
	var env struct {
		Status string `json:"status"`
		Data   map[string]struct {
			Timestamp       *string `json:"timestamp"`
			InstrumentToken string  `json:"instrument_token"`
		} `json:"data"`
		Errors []struct {
			ErrorCode string `json:"errorCode"`
		} `json:"errors"`
	}
	jsonErr := json.Unmarshal(body, &env)
	if p.Status != domain.StatusOK {
		if jsonErr == nil && len(env.Errors) > 0 {
			p.BrokerCode = env.Errors[0].ErrorCode
			switch p.BrokerCode {
			case "UDAPI10005": // documented: too many requests
				p.Status = domain.StatusRateLimited
			case "UDAPI100050": // invalid token (not re-verified; HTTP 401 already classifies it)
				p.Status = domain.StatusAuthError
			}
		}
		return p
	}
	if jsonErr != nil || env.Status != "success" {
		p.Status = domain.StatusMalformedResponse
		return p
	}
	want := inst.BrokerKeys[domain.Upstox]["instrument_key"]
	for _, q := range env.Data {
		if q.InstrumentToken != want {
			continue
		}
		if op == domain.OpQuoteFull && q.Timestamp != nil && *q.Timestamp != "" {
			p.sourceTs(time.Parse(time.RFC3339Nano, *q.Timestamp))
		}
		return p
	}
	p.Status = domain.StatusNoData
	return p
}
