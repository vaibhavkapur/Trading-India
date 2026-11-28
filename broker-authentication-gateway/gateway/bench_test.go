package gateway

import (
	"net/http"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

// Benchmarks. They measure the gateway's own overhead against the in-memory
// synthetic broker, with the file store and the encrypted file vault on the
// local filesystem and the fixed fixture clock. They say nothing about a real
// broker's latency. `make report` records them with the environment.

func benchEnv(b *testing.B) (*env, contract.ScopedHandle) {
	b.Helper()
	e := newEnv(b)
	acct := e.account(contract.BrokerUpstox, "main")
	e.login(acct)
	h := e.handle(acct, "reader", contract.ScopeProfileRead)
	return e, h
}

// BenchmarkAccessDecision is one authorization decision for a permitted read:
// handle lookup, consumer and mode match, token status and expiry, host
// allowlist, endpoint classification, scope check and vault decryption of the
// credential. Nothing is sent.
func BenchmarkAccessDecision(b *testing.B) {
	e, h := benchEnv(b)
	u := apiURL(contract.BrokerUpstox, "/v2/user/profile")
	ar := fixtureAR("reader")
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		if d := e.gw.Check(e.ctx, h.ID, ar, http.MethodGet, u); !d.Allowed {
			b.Fatalf("denied: %s", d.Code)
		}
	}
}

// BenchmarkAccessDenied is a request the handle's scopes do not cover. It is
// refused before the credential is decrypted. Repeated denials are coalesced
// in the audit trail.
func BenchmarkAccessDenied(b *testing.B) {
	e, h := benchEnv(b)
	u := apiURL(contract.BrokerUpstox, "/v2/order/place")
	ar := fixtureAR("reader")
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		if d := e.gw.Check(e.ctx, h.ID, ar, http.MethodPost, u); d.Allowed {
			b.Fatal("a write was allowed")
		}
	}
}

// BenchmarkConsumerRoundTrip is a consumer's GET through its handle: the
// decision, request signing and the in-memory broker's response.
func BenchmarkConsumerRoundTrip(b *testing.B) {
	e, h := benchEnv(b)
	u := apiURL(contract.BrokerUpstox, "/v2/user/profile")
	ar := fixtureAR("reader")
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		if status, code := e.call(h, ar, http.MethodGet, u); status != http.StatusOK {
			b.Fatalf("status %d code %s", status, code)
		}
	}
}

// BenchmarkLoginRoundTrip is a whole redirect login: start, the simulated
// user's consent on the broker page, callback validation, token exchange,
// vault write and metadata write. Each iteration supersedes the previous
// token, so the state file grows by one token record per iteration.
func BenchmarkLoginRoundTrip(b *testing.B) {
	e := newEnv(b)
	acct := e.account(contract.BrokerUpstox, "main")
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		e.login(acct)
	}
}
