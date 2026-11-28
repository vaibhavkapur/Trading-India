/**
 * The parts of the service contracts that the console reads.
 *
 * These mirror `src/atp_india/domain/models.py` and the gate's Go structs.
 * Money is an integer number of paise; times are RFC 3339 UTC strings.
 */

export interface Instrument {
  instrument_key: string;
  exchange: string;
  segment: string;
  symbol: string;
  series: string | null;
  isin: string | null;
  name: string;
  lot_size: number;
  tick_size_paise: number;
}

export interface QuoteRef {
  bid_paise: number;
  ask_paise: number;
  ltp_paise: number;
  exchange_ts: string;
  received_at: string;
  source: string;
}

export interface OrderProposal {
  schema_version: string;
  proposal_id: string;
  intent_id: string;
  correlation_id: string;
  account_id: string;
  principal_id: string;
  agent_id: string;
  mode: string;
  instrument: Instrument;
  side: "BUY" | "SELL";
  product: string;
  order_type: string;
  validity: string;
  quantity: number;
  limit_price_paise: number | null;
  price_basis: string;
  notional_paise: number;
  reference_quote: QuoteRef;
  evidence: Record<string, unknown> | null;
  evidence_digest: string;
  supersedes: string | null;
  created_at: string;
  expires_at: string;
  terms_hash: string;
}

export interface Check {
  code: string;
  category: string;
  passed: boolean;
  detail: string;
  observed: string;
  limit: string;
}

export interface ChargeEstimate {
  schedule_id: string;
  schedule_version: string;
  synthetic: boolean;
  total_paise: number;
  breakdown: { code: string; amount_paise: number }[];
}

export interface PolicyDecision {
  decision_id: string;
  stage: string;
  result: "ALLOW" | "DENY";
  policy_id: string;
  policy_version: string;
  evaluated_at: string;
  quote_age_ms: number | null;
  checks: Check[];
  violations: string[];
  charges: ChargeEstimate | null;
}

export interface Approval {
  approval_id: string;
  approver_id: string;
  proposal_id: string;
  terms_hash: string;
  decision: string;
  status: string;
  issued_at: string;
  expires_at: string;
}

export interface Fill {
  fill_id: string;
  quantity: number;
  price_paise: number;
  exchange_ts: string;
  received_at: string;
}

export interface PaperExecution {
  execution_id: string;
  proposal_id: string;
  approval_id: string;
  terms_hash: string;
  environment: string;
  mode: string;
  outcome: string;
  status: string;
  instrument_key: string;
  side: string;
  product: string;
  quantity: number;
  limit_price_paise: number | null;
  filled_quantity: number;
  avg_fill_price_paise: number | null;
  charges_paise: number | null;
  venue_order_id: string | null;
  client_order_id: string;
  reject_reason: string;
  fills: Fill[];
  submitted_at: string;
  updated_at: string;
}

/**
 * The gate's proposal statuses (gate/internal/contract). `SUBMITTED` means the
 * approval was consumed and one order write was attempted; what came of it is
 * on the execution, not here. A status this console does not know is treated
 * like any other that is not `AWAITING_APPROVAL` or `APPROVED`: nothing can be
 * approved or sent.
 */
export type ProposalStatus =
  | "POLICY_DENIED"
  | "AWAITING_APPROVAL"
  | "APPROVED"
  | "REJECTED"
  | "SUBMITTED"
  | "EXPIRED"
  | "SUPERSEDED";

export interface ProposalView {
  proposal: OrderProposal;
  status: ProposalStatus;
  decision: PolicyDecision | null;
  decisions: PolicyDecision[];
  approval: Approval | null;
  execution: PaperExecution | null;
  registered_at: string;
  superseded_by: string;
}

export interface ClarificationOption {
  value: string;
  label: string;
}

export interface Clarification {
  code: string;
  field: "request" | "side" | "instrument" | "quantity" | "product" | "price";
  question: string;
  options: ClarificationOption[];
}

export interface AgentOutcome {
  status: "PROPOSED" | "POLICY_DENIED" | "NEEDS_CLARIFICATION" | "REFUSED" | "NO_ACTION";
  correlation_id: string;
  summary: string;
  clarification: Clarification | null;
  refusal: { code: string; message: string } | null;
  proposal: ProposalView | null;
  warnings: string[];
}

export interface Selections {
  instrument_key?: string;
  product?: string;
}

export interface IntentRequest {
  text: string;
  selections: Selections;
  supersedes: string | null;
}

export interface DecideResponse {
  proposal: ProposalView;
  approval: Approval | null;
  approval_token: string | null;
}

export interface GateHealth {
  status: string;
  mode: string;
  environment: string;
  clock_kind: string;
  now: string;
  kill_switch: boolean;
  policy_id: string;
  policy_version: string;
  audit: { ok: boolean; events: number; first_bad_seq: number | null };
}

export interface AuditEvent {
  seq: number;
  ts: string;
  actor: string;
  type: string;
  event_id: string;
}

export interface Reconstruction {
  proposal_id: string;
  correlation_id: string;
  complete: boolean;
  gaps: string[];
  chain: { ok: boolean; events: number; first_bad_seq: number | null };
  evidence_digest_matches: boolean;
  terms_hash_matches: boolean;
  intent: { request_text: string; planner: string } | null;
  decisions: { decision: PolicyDecision; replay_available: boolean; replay_matches: boolean }[];
  approval: Approval | null;
  execution: PaperExecution | null;
  refusals: AuditEvent[];
  timeline: AuditEvent[];
}
