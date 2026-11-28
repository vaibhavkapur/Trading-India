package brokers

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/url"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// groww implements the Groww Trading API live-data endpoints.
//
// Checked on DocsCheckedOn:
//   - https://groww.in/trade-api/docs/curl/live-data (endpoints, fields)
//   - https://groww.in/trade-api/docs/curl (headers, error codes, rate limits)
type groww struct{}

const (
	growwLiveDoc  = "https://groww.in/trade-api/docs/curl/live-data"
	growwIntroDoc = "https://groww.in/trade-api/docs/curl"
)

func (groww) Profile() Profile {
	return Profile{
		Broker:           domain.Groww,
		LiveBaseURL:      "https://api.groww.in",
		CredentialFields: []string{"access_token"},
		InstrumentKeys:   []string{"exchange", "segment", "trading_symbol"},
		Endpoints: []Endpoint{
			{
				Operation: domain.OpQuoteLTP, Method: http.MethodGet, Path: "/v1/live-data/ltp", RateGroup: "live_data",
				SourceTs:     domain.SourceTsNone,
				Verification: verified(growwLiveDoc, "Payload maps EXCHANGE_SYMBOL to a price only."),
			},
			{
				Operation: domain.OpQuoteFull, Method: http.MethodGet, Path: "/v1/live-data/quote", RateGroup: "live_data",
				SourceTs: domain.SourceTsLastTradeTime, SourceTsField: "last_trade_time", SourceTsResolution: domain.Duration(time.Millisecond),
				Verification: verified(growwLiveDoc, "last_trade_time is epoch milliseconds. "+
					"The quote carries no quote-packet timestamp."),
			},
		},
		RateGroups: []RateGroup{
			{Name: "live_data", Budgets: []domain.RateBudget{budget(10, time.Second), budget(300, time.Minute)},
				Verification: verified(growwIntroDoc, "Live Data (Market Quote, LTP, OHLC): 10 per second and 300 per minute, shared by the type.")},
			streamGroup(),
		},
		LiveStreamUnsupported: "The Groww feed is consumed through the vendor SDK; no client is implemented.",
	}
}

func (g groww) BuildRequest(ctx context.Context, baseURL string, op domain.Operation, inst domain.InstrumentRef, cred Credential) (*http.Request, error) {
	ep, _, err := prepare(g.Profile(), op, inst, cred, "trading_symbol")
	if err != nil {
		return nil, err
	}
	k := inst.BrokerKeys[domain.Groww]
	q := url.Values{"segment": {k["segment"]}}
	if op == domain.OpQuoteLTP {
		q.Set("exchange_symbols", growwExchangeSymbol(k))
	} else {
		q.Set("exchange", k["exchange"])
		q.Set("trading_symbol", k["trading_symbol"])
	}
	req, err := http.NewRequestWithContext(ctx, ep.Method, baseURL+ep.Path+"?"+q.Encode(), nil)
	if err != nil {
		return nil, domain.E(domain.CodeInvalidInput, "building request: %v", err)
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Authorization", "Bearer "+cred["access_token"].Reveal())
	req.Header.Set("X-API-VERSION", "1.0")
	return req, nil
}

func growwExchangeSymbol(k map[string]string) string {
	return k["exchange"] + "_" + k["trading_symbol"]
}

func (groww) Parse(op domain.Operation, inst domain.InstrumentRef, status int, header http.Header, body []byte) Parsed {
	p := Parsed{Status: ClassifyHTTP(status), RetryAfter: RetryAfter(header)}
	var env struct {
		Status  string          `json:"status"`
		Payload json.RawMessage `json:"payload"`
		Error   *struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	jsonErr := json.Unmarshal(body, &env)
	if jsonErr == nil && env.Error != nil {
		p.BrokerCode = env.Error.Code
	}
	if p.Status != domain.StatusOK {
		// GA005 is "User not authorised to perform this operation". An HTTP
		// 401 stays an authentication failure whatever the code says.
		if p.BrokerCode == "GA005" && p.Status != domain.StatusAuthError {
			p.Status = domain.StatusPermissionDenied
		}
		return p
	}
	if jsonErr != nil {
		p.Status = domain.StatusMalformedResponse
		return p
	}
	if env.Status != "SUCCESS" {
		// A failure reported with a 2xx status is classified by its code.
		switch p.BrokerCode {
		case "GA005":
			p.Status = domain.StatusPermissionDenied
		case "GA004": // "Requested entity does not exist"
			p.Status = domain.StatusNoData
		case "GA001": // "Bad request"
			p.Status = domain.StatusClientError
		case "GA000", "GA003", "GA006":
			p.Status = domain.StatusServerError
		default:
			p.Status = domain.StatusMalformedResponse
		}
		return p
	}
	dec := json.NewDecoder(bytes.NewReader(env.Payload))
	dec.UseNumber()
	if op == domain.OpQuoteLTP {
		var prices map[string]json.Number
		if err := dec.Decode(&prices); err != nil {
			p.Status = domain.StatusMalformedResponse
			return p
		}
		if _, ok := prices[growwExchangeSymbol(inst.BrokerKeys[domain.Groww])]; !ok {
			p.Status = domain.StatusNoData
		}
		return p
	}
	var quote struct {
		LastTradeTime *json.Number `json:"last_trade_time"`
	}
	if err := dec.Decode(&quote); err != nil {
		p.Status = domain.StatusMalformedResponse
		return p
	}
	if quote.LastTradeTime != nil {
		ms, err := quote.LastTradeTime.Int64()
		p.sourceTs(time.UnixMilli(ms).UTC(), err)
	}
	return p
}
