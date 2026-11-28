package gate

import (
	"encoding/json"
	"net/http"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/audit"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/policy"
)

// DecisionReplay is a recorded decision together with the result of running
// the policy function again on the inputs that were recorded with it.
type DecisionReplay struct {
	Decision        contract.PolicyDecision `json:"decision"`
	ReplayAvailable bool                    `json:"replay_available"`
	ReplayMatches   bool                    `json:"replay_matches"`
	Note            string                  `json:"note,omitempty"`
}

// Reconstruction rebuilds one decision from the audit log alone. It does not
// read the state store, so it shows what the log can prove by itself.
type Reconstruction struct {
	ProposalID            string                   `json:"proposal_id"`
	CorrelationID         string                   `json:"correlation_id"`
	Chain                 audit.VerifyResult       `json:"chain"`
	Intent                json.RawMessage          `json:"intent"`
	Proposal              *contract.OrderProposal  `json:"proposal"`
	EvidenceDigestMatches bool                     `json:"evidence_digest_matches"`
	TermsHashMatches      bool                     `json:"terms_hash_matches"`
	Decisions             []DecisionReplay         `json:"decisions"`
	Approval              *contract.Approval       `json:"approval"`
	ApprovalConsumed      bool                     `json:"approval_consumed"`
	Execution             *contract.PaperExecution `json:"execution"`
	Refusals              []audit.Event            `json:"refusals"`
	Timeline              []audit.Event            `json:"timeline"`
	// Complete is true when the log holds every link the outcome needs: an
	// intent, the proposal with matching digests, a decision whose replay
	// matches, and, if an order was sent, an approval and a passing
	// pre-execution decision that both precede it.
	Complete bool     `json:"complete"`
	Gaps     []string `json:"gaps"`
}

func sameOutcome(a, b contract.PolicyDecision) bool {
	strip := func(d contract.PolicyDecision) string {
		raw, _ := contract.MarshalJSON(map[string]any{
			"result": d.Result, "checks": d.Checks, "violations": d.Violations,
			"charges": d.Charges, "quote_age_ms": d.QuoteAgeMs, "stage": d.Stage,
		})
		return string(raw)
	}
	return strip(a) == strip(b)
}

// Reconstruct answers "why did this order happen, or not happen" from the
// audit log. Each recorded policy decision is re-derived from its recorded
// inputs; a mismatch means the record does not explain the decision.
func (s *Service) Reconstruct(pr Principal, proposalID string) (Reconstruction, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.authorize(pr, ScopeAuditRead, "read the audit log", "", proposalID); e != nil {
		return Reconstruction{}, e
	}
	own := s.audit.Query(audit.Filter{ProposalID: proposalID})
	if len(own) == 0 {
		return Reconstruction{}, contract.E(http.StatusNotFound, contract.CodeNotFound, "the audit log has no events for this proposal")
	}
	out := Reconstruction{
		ProposalID: proposalID, CorrelationID: own[0].CorrelationID, Chain: s.audit.Verify(),
		Decisions: []DecisionReplay{}, Refusals: []audit.Event{}, Timeline: []audit.Event{}, Gaps: []string{},
	}

	// The agent's steps before a proposal exists carry only the correlation
	// ID, so the timeline is the union of both, in log order.
	seen := map[int64]bool{}
	for _, e := range s.audit.Query(audit.Filter{CorrelationID: out.CorrelationID}) {
		if e.ProposalID == "" || e.ProposalID == proposalID {
			out.Timeline = append(out.Timeline, e)
			seen[e.Seq] = true
		}
	}
	for _, e := range own {
		if !seen[e.Seq] {
			out.Timeline = append(out.Timeline, e)
		}
	}
	for i := 1; i < len(out.Timeline); i++ {
		for j := i; j > 0 && out.Timeline[j].Seq < out.Timeline[j-1].Seq; j-- {
			out.Timeline[j], out.Timeline[j-1] = out.Timeline[j-1], out.Timeline[j]
		}
	}

	var approvalSeq, executionSeq, preExecAllowSeq int64
	for _, e := range out.Timeline {
		switch e.Type {
		case "agent.intent.received":
			out.Intent = e.Payload
		case "proposal.registered":
			var body struct {
				Proposal     contract.OrderProposal `json:"proposal"`
				EvidenceJSON string                 `json:"evidence_json"`
			}
			if json.Unmarshal(e.Payload, &body) == nil {
				p := body.Proposal
				p.Evidence = json.RawMessage(body.EvidenceJSON)
				out.Proposal = &p
				out.EvidenceDigestMatches = contract.Digest(p.Evidence) == p.EvidenceDigest
				out.TermsHashMatches = contract.ComputeTermsHash(&p) == p.TermsHash
			}
		case "policy.evaluated":
			var body struct {
				Decision contract.PolicyDecision `json:"decision"`
			}
			if json.Unmarshal(e.Payload, &body) != nil {
				continue
			}
			replay := DecisionReplay{Decision: body.Decision}
			if body.Decision.PolicyHash == s.bundle.Hash && body.Decision.FeeScheduleHash == s.fees.Hash {
				replay.ReplayAvailable = true
				replay.ReplayMatches = sameOutcome(body.Decision, policy.Evaluate(s.bundle, s.fees, body.Decision.Inputs))
			} else {
				replay.Note = "decided under a policy or fee schedule version that is not the one loaded now"
			}
			out.Decisions = append(out.Decisions, replay)
			if body.Decision.Stage == contract.StagePreExecution && body.Decision.Result == contract.ResultAllow {
				preExecAllowSeq = e.Seq
			}
		case "approval.granted", "approval.rejected":
			var body struct {
				Approval contract.Approval `json:"approval"`
			}
			if json.Unmarshal(e.Payload, &body) == nil {
				a := body.Approval
				out.Approval = &a
				approvalSeq = e.Seq
			}
		case "approval.consumed":
			out.ApprovalConsumed = true
		case "execution.acknowledged", "execution.rejected", "execution.outcome_unknown",
			"execution.not_placed", "execution.reconciled", "execution.updated":
			var body struct {
				Execution contract.PaperExecution `json:"execution"`
			}
			if json.Unmarshal(e.Payload, &body) == nil {
				x := body.Execution
				out.Execution = &x
				if executionSeq == 0 {
					executionSeq = e.Seq
				}
			}
		case "execution.refused", "approval.refused", "auth.denied", "proposal.refused":
			out.Refusals = append(out.Refusals, e)
		}
	}

	gap := func(cond bool, msg string) {
		if cond {
			out.Gaps = append(out.Gaps, msg)
		}
	}
	gap(!out.Chain.OK, "the audit chain does not verify")
	gap(out.Intent == nil, "no agent.intent.received event")
	gap(out.Proposal == nil, "no proposal.registered event")
	gap(out.Proposal != nil && !out.EvidenceDigestMatches, "recorded evidence does not match its digest")
	gap(out.Proposal != nil && !out.TermsHashMatches, "recorded terms do not match the terms hash")
	gap(len(out.Decisions) == 0, "no policy.evaluated event")
	for _, d := range out.Decisions {
		gap(d.ReplayAvailable && !d.ReplayMatches, "decision "+d.Decision.DecisionID+" is not reproduced by its recorded inputs")
	}
	if out.Execution != nil {
		gap(out.Approval == nil || out.Approval.Decision != contract.DecisionApprove, "an order was sent without a recorded approval")
		gap(!out.ApprovalConsumed, "an order was sent without a recorded approval consumption")
		gap(approvalSeq == 0 || approvalSeq > executionSeq, "the approval does not precede the order")
		gap(preExecAllowSeq == 0 || preExecAllowSeq > executionSeq, "no passing pre-execution decision precedes the order")
		gap(out.Approval != nil && out.Proposal != nil && out.Approval.TermsHash != out.Proposal.TermsHash,
			"the approval is bound to different terms than the proposal")
		gap(out.Proposal != nil && out.Execution.TermsHash != out.Proposal.TermsHash, "the order carries different terms than the proposal")
	}
	out.Complete = len(out.Gaps) == 0
	return out, nil
}
