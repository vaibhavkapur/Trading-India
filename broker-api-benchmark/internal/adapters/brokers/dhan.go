package brokers

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"strconv"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// dhan implements the DhanHQ v2 market-quote endpoints.
//
// NOT VERIFIED. On DocsCheckedOn the DhanHQ documentation site rendered only
// its landing page to a non-interactive fetch, so the shapes below are
// recalled from earlier documentation and marked unverified. The adapter runs
// against the fixture mock only; live_read_only refuses unverified endpoints.
type dhan struct{}

const (
	dhanDoc = "https://dhanhq.co/docs/v2/market-quote/"
	// dhanTimeLayout is the recalled shape "27/11/2026 10:15:29".
	dhanTimeLayout = "02/01/2006 15:04:05"
	dhanNote       = "Recalled from earlier documentation; the reference page could not be retrieved on " + DocsCheckedOn + "."
)

func (dhan) Profile() Profile {
	return Profile{
		Broker:           domain.Dhan,
		LiveBaseURL:      "https://api.dhan.co",
		CredentialFields: []string{"client_id", "access_token"},
		InstrumentKeys:   []string{"exchange_segment", "security_id"},
		Endpoints: []Endpoint{
			{
				// A POST that only reads: the instrument list is sent in the body.
				Operation: domain.OpQuoteLTP, Method: http.MethodPost, Path: "/v2/marketfeed/ltp", RateGroup: "quote",
				SourceTs:     domain.SourceTsNone,
				Verification: unverified(dhanDoc, dhanNote),
			},
			{
				Operation: domain.OpQuoteFull, Method: http.MethodPost, Path: "/v2/marketfeed/quote", RateGroup: "quote",
				SourceTs: domain.SourceTsLastTradeTime, SourceTsField: "last_trade_time", SourceTsResolution: domain.Duration(time.Second),
				Verification: unverified(dhanDoc, dhanNote+" last_trade_time is assumed to be Asia/Kolkata."),
			},
		},
		RateGroups: []RateGroup{
			{Name: "quote", Budgets: []domain.RateBudget{budget(1, time.Second)},
				Verification: unverified(dhanDoc, dhanNote+" Quote APIs are recalled as 1 request per second.")},
			streamGroup(),
		},
		LiveStreamUnsupported: "The Dhan live market feed is a binary websocket protocol; no decoder is implemented.",
	}
}

func (d dhan) BuildRequest(ctx context.Context, baseURL string, op domain.Operation, inst domain.InstrumentRef, cred Credential) (*http.Request, error) {
	ep, secID, err := prepare(d.Profile(), op, inst, cred, "security_id")
	if err != nil {
		return nil, err
	}
	id, err := strconv.ParseInt(secID, 10, 64)
	if err != nil {
		return nil, domain.EF(domain.CodeInvalidInput, "instrument_id", "dhan security_id %q is not numeric", secID)
	}
	body, _ := json.Marshal(map[string][]int64{inst.BrokerKeys[domain.Dhan]["exchange_segment"]: {id}})
	req, err := http.NewRequestWithContext(ctx, ep.Method, baseURL+ep.Path, bytes.NewReader(body))
	if err != nil {
		return nil, domain.E(domain.CodeInvalidInput, "building request: %v", err)
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("access-token", cred["access_token"].Reveal())
	req.Header.Set("client-id", cred["client_id"].Reveal())
	return req, nil
}

func (dhan) Parse(op domain.Operation, inst domain.InstrumentRef, status int, header http.Header, body []byte) Parsed {
	p := Parsed{Status: ClassifyHTTP(status), RetryAfter: RetryAfter(header)}
	var env struct {
		Status    string `json:"status"`
		ErrorCode string `json:"errorCode"`
		Data      map[string]map[string]struct {
			LastTradeTime *string `json:"last_trade_time"`
		} `json:"data"`
	}
	jsonErr := json.Unmarshal(body, &env)
	if p.Status != domain.StatusOK {
		if jsonErr == nil {
			p.BrokerCode = env.ErrorCode
			switch env.ErrorCode {
			case "DH-901": // invalid or expired access token
				p.Status = domain.StatusAuthError
			case "DH-902": // no Data API subscription / access
				p.Status = domain.StatusPermissionDenied
			case "DH-904": // rate limit
				p.Status = domain.StatusRateLimited
			}
		}
		return p
	}
	if jsonErr != nil || env.Status != "success" {
		p.Status = domain.StatusMalformedResponse
		return p
	}
	k := inst.BrokerKeys[domain.Dhan]
	q, ok := env.Data[k["exchange_segment"]][k["security_id"]]
	if !ok {
		p.Status = domain.StatusNoData
		return p
	}
	if op == domain.OpQuoteFull && q.LastTradeTime != nil && *q.LastTradeTime != "" {
		p.sourceTs(time.ParseInLocation(dhanTimeLayout, *q.LastTradeTime, domain.IST))
	}
	return p
}
