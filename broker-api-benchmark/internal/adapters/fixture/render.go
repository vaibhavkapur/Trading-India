package fixture

import (
	"fmt"
	"net/http"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Source timestamp rendering modes.
const (
	tsNormal = iota
	tsOmit
	tsBad
)

// synthPaise is a generated last price in paise. It moves in whole ticks and
// carries no market information.
func (m *Mock) synthPaise(n int) int64 {
	tick := m.inst.TickSizePaise
	if tick <= 0 {
		tick = 5
	}
	return 123450 + tick*int64(n%40)
}

// rupees renders fixed-point paise as a JSON number without using floats.
func rupees(paise int64) string { return fmt.Sprintf("%d.%02d", paise/100, paise%100) }

// successBody renders a synthetic response in the documented shape of the
// broker, holding only the fields the benchmark reads plus a price. src is
// the source time to stamp, at the resolution the broker documents.
func (m *Mock) successBody(op domain.Operation, src time.Time, tsMode, n int) string {
	k := m.inst.BrokerKeys[m.broker]
	price := rupees(m.synthPaise(n))
	ist := src.In(domain.IST)
	full := op == domain.OpQuoteFull

	switch m.broker {
	case domain.Zerodha:
		ts := ""
		if full {
			switch tsMode {
			case tsNormal:
				stamp := ist.Format("2006-01-02 15:04:05")
				ts = fmt.Sprintf(`"timestamp":%q,"last_trade_time":%q,`, stamp, stamp)
			case tsBad:
				ts = `"timestamp":"not-a-timestamp","last_trade_time":null,`
			default:
				ts = `"last_trade_time":null,`
			}
		}
		return fmt.Sprintf(`{"status":"success","data":{%q:{"instrument_token":%s,%s"last_price":%s}}}`,
			k["exchange_tradingsymbol"], orDefault(k["instrument_token"], "0"), ts, price)

	case domain.Upstox:
		ts := ""
		if full {
			switch tsMode {
			case tsNormal:
				ts = fmt.Sprintf(`"timestamp":%q,"last_trade_time":"%d",`, ist.Format("2006-01-02T15:04:05.000-07:00"), src.UnixMilli())
			case tsBad:
				ts = `"timestamp":"not-a-timestamp",`
			}
		}
		// Upstox keys the response by segment:symbol, not by the requested key.
		return fmt.Sprintf(`{"status":"success","data":{%q:{%s"instrument_token":%q,"last_price":%s}}}`,
			orDefault(k["response_key"], k["instrument_key"]), ts, k["instrument_key"], price)

	case domain.Groww:
		if !full {
			return fmt.Sprintf(`{"status":"SUCCESS","payload":{%q:%s}}`, k["exchange"]+"_"+k["trading_symbol"], price)
		}
		ts := ""
		switch tsMode {
		case tsNormal:
			ts = fmt.Sprintf(`"last_trade_time":%d,`, src.UnixMilli())
		case tsBad:
			ts = `"last_trade_time":0,`
		default:
			ts = `"last_trade_time":null,`
		}
		return fmt.Sprintf(`{"status":"SUCCESS","payload":{%s"last_price":%s}}`, ts, price)

	case domain.Dhan:
		ts := ""
		if full {
			switch tsMode {
			case tsNormal:
				ts = fmt.Sprintf(`"last_trade_time":%q,`, ist.Format("02/01/2006 15:04:05"))
			case tsBad:
				ts = `"last_trade_time":"01/01/1980 00:00:00",`
			}
		}
		return fmt.Sprintf(`{"data":{%q:{%q:{%s"last_price":%s}}},"status":"success"}`,
			k["exchange_segment"], k["security_id"], ts, price)
	}
	return `{}`
}

func orDefault(v, d string) string {
	if v == "" {
		return d
	}
	return v
}

// noDataBody renders a successful response that has no entry for the
// instrument.
func (m *Mock) noDataBody(op domain.Operation) string {
	switch m.broker {
	case domain.Zerodha, domain.Upstox:
		return `{"status":"success","data":{}}`
	case domain.Groww:
		if op == domain.OpQuoteLTP {
			return `{"status":"SUCCESS","payload":{}}`
		}
		return `{"status":"FAILURE","error":{"code":"GA004","message":"Requested entity does not exist","metadata":null}}`
	case domain.Dhan:
		return `{"data":{},"status":"success"}`
	}
	return `{}`
}

// errorBody renders the broker's error response for a failure kind. Codes
// that the documentation does not define are marked FIXTURE-.
func (m *Mock) errorBody(kind string) (int, string) {
	switch m.broker {
	case domain.Zerodha:
		kite := func(status int, msg, typ string) (int, string) {
			return status, fmt.Sprintf(`{"status":"error","message":%q,"error_type":%q}`, msg, typ)
		}
		switch kind {
		case FaultRateLimited:
			return kite(http.StatusTooManyRequests, "Too many requests", "NetworkException")
		case FaultAuthError:
			// Kite reports an invalid session as 403 with TokenException.
			return kite(http.StatusForbidden, "Incorrect api_key or access_token.", "TokenException")
		case FaultPermissionDenied:
			return kite(http.StatusForbidden, "Insufficient permission for that call.", "PermissionException")
		case FaultServerError:
			return kite(http.StatusServiceUnavailable, "Service unavailable", "NetworkException")
		case "bad_instrument":
			return http.StatusOK, m.noDataBody(domain.OpQuoteFull)
		case "method_not_allowed":
			return kite(http.StatusMethodNotAllowed, "Method not allowed", "GeneralException")
		}
		return kite(http.StatusNotFound, "Route not found", "GeneralException")

	case domain.Upstox:
		up := func(status int, code, msg string) (int, string) {
			return status, fmt.Sprintf(`{"status":"error","errors":[{"errorCode":%q,"message":%q}]}`, code, msg)
		}
		switch kind {
		case FaultRateLimited:
			return up(http.StatusTooManyRequests, "UDAPI10005", "Too Many Request Sent")
		case FaultAuthError:
			return up(http.StatusUnauthorized, "UDAPI100050", "Invalid token used to access API")
		case FaultPermissionDenied:
			return up(http.StatusForbidden, "FIXTURE-FORBIDDEN", "Not permitted")
		case FaultServerError:
			return up(http.StatusServiceUnavailable, "FIXTURE-UNAVAILABLE", "Service unavailable")
		case "bad_instrument":
			return up(http.StatusBadRequest, "UDAPI1087", "One of either symbol or instrument_key is invalid")
		case "method_not_allowed":
			return up(http.StatusMethodNotAllowed, "FIXTURE-METHOD", "Method not allowed")
		}
		return up(http.StatusNotFound, "FIXTURE-NOT-FOUND", "Resource not found")

	case domain.Groww:
		gr := func(status int, code, msg string) (int, string) {
			return status, fmt.Sprintf(`{"status":"FAILURE","error":{"code":%q,"message":%q,"metadata":null}}`, code, msg)
		}
		switch kind {
		case FaultRateLimited:
			return gr(http.StatusTooManyRequests, "GA003", "Unable to serve request currently")
		case FaultAuthError:
			return gr(http.StatusUnauthorized, "GA005", "User not authorised to perform this operation")
		case FaultPermissionDenied:
			return gr(http.StatusForbidden, "GA005", "User not authorised to perform this operation")
		case FaultServerError:
			return gr(http.StatusServiceUnavailable, "GA003", "Unable to serve request currently")
		case "bad_instrument":
			return gr(http.StatusBadRequest, "GA001", "Bad request")
		case "method_not_allowed":
			return gr(http.StatusMethodNotAllowed, "GA001", "Bad request")
		}
		return gr(http.StatusNotFound, "GA004", "Requested entity does not exist")

	case domain.Dhan:
		dh := func(status int, typ, code, msg string) (int, string) {
			return status, fmt.Sprintf(`{"errorType":%q,"errorCode":%q,"errorMessage":%q}`, typ, code, msg)
		}
		switch kind {
		case FaultRateLimited:
			return dh(http.StatusTooManyRequests, "Rate_Limit", "DH-904", "Rate limit exceeded")
		case FaultAuthError:
			return dh(http.StatusUnauthorized, "Invalid_Authentication", "DH-901", "Client ID or access token is invalid or expired")
		case FaultPermissionDenied:
			return dh(http.StatusForbidden, "Invalid_Access", "DH-902", "Data APIs are not subscribed")
		case FaultServerError:
			return dh(http.StatusInternalServerError, "Internal_Server_Error", "DH-908", "Internal server error")
		case "bad_instrument":
			return http.StatusOK, m.noDataBody(domain.OpQuoteFull)
		case "method_not_allowed":
			return dh(http.StatusMethodNotAllowed, "Input_Exception", "DH-905", "Method not allowed")
		}
		return dh(http.StatusNotFound, "Input_Exception", "DH-905", "Resource not found")
	}
	return http.StatusInternalServerError, `{}`
}
