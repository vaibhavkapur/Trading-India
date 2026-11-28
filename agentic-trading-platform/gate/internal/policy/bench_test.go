package policy_test

import (
	"testing"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/policy"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/testkit"
)

// BenchmarkEvaluateAllow measures one full policy evaluation of a clean
// delivery buy: every check runs and the fee estimate is computed.
func BenchmarkEvaluateAllow(b *testing.B) {
	bundle, fees, in := testkit.Bundle(b), testkit.Fees(b), inputs(b)
	if d := policy.Evaluate(bundle, fees, in); d.Result != contract.ResultAllow {
		b.Fatalf("workload is not a clean order: %v", d.Violations)
	}
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		policy.Evaluate(bundle, fees, in)
	}
}

// BenchmarkEvaluateDeny measures an evaluation in which several checks fail.
// Evaluation never stops at the first failure, so this is not a short path.
func BenchmarkEvaluateDeny(b *testing.B) {
	bundle, fees, in := testkit.Bundle(b), testkit.Fees(b), inputs(b)
	in.Proposal.Quantity = 100000
	in.Proposal.NotionalPaise = 100000 * 245050
	in.Quote = nil
	if d := policy.Evaluate(bundle, fees, in); d.Result != contract.ResultDeny || len(d.Violations) < 3 {
		b.Fatalf("workload should fail several checks: %v", d.Violations)
	}
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		policy.Evaluate(bundle, fees, in)
	}
}

// BenchmarkTermsHash measures canonicalising and hashing one proposal's terms.
func BenchmarkTermsHash(b *testing.B) {
	p := inputs(b).Proposal
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		contract.ComputeTermsHash(&p)
	}
}
