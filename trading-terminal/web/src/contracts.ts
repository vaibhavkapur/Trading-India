// Authoritative v1 TypeScript contracts mirroring internal/domain/contracts.go.

export type SchemaVersion = 'v1';

export type ExecutionMode = 'fixture' | 'paper' | 'sandbox' | 'live_read_only';

export type FreshnessLevel = 'FRESH' | 'DELAYED' | 'STALE' | 'UNKNOWN';

export type SessionState =
  | 'PRE_OPEN'
  | 'OPEN'
  | 'CLOSING'
  | 'POST_CLOSE'
  | 'CLOSED'
  | 'HOLIDAY';

export type ErrorCode =
  | 'INVALID_INPUT'
  | 'UNSUPPORTED_CAPABILITY'
  | 'STALE_INPUT'
  | 'UNAUTHORIZED'
  | 'FORBIDDEN_ACCOUNT_ACCESS'
  | 'SOURCE_UNAVAILABLE'
  | 'LIVE_WRITE_UNAVAILABLE'
  | 'PREVIEW_TERMS_MUTATED'
  | 'APPROVAL_EXPIRED'
  | 'APPROVAL_ALREADY_USED'
  | 'RISK_CHECK_FAILED'
  | 'VALIDATION_FAILED'
  | 'SESSION_CLOSED'
  | 'RATE_LIMITED'
  | 'NOT_FOUND';

export interface DomainError {
  code: ErrorCode;
  message: string;
  field?: string;
  detail?: string;
}

export interface Provenance {
  source: string;
  feed_mode: string;
  sequence: number;
  broker_token?: string;
}

export interface Account {
  account_id: string;
  broker: string;
  display_name: string;
  client_code_masked: string;
  segments: string[];
  allowed_modes: string[];
  sandbox_supported: boolean;
  live_write_allowed: boolean;
  capability_as_of: string;
  notes?: string;
}

export interface Instrument {
  instrument_id: string;
  symbol: string;
  name: string;
  exchange: string;
  segment: string;
  isin: string;
  lot_size: number;
  tick_size_paise: number;
  allowed_products: string[];
  lower_circuit_paise: number;
  upper_circuit_paise: number;
  tokens: Record<string, string>;
}

export interface Watchlist {
  schema_version: SchemaVersion;
  watchlist_id: string;
  account_id: string;
  name: string;
  as_of: string;
  items: Instrument[];
}

export interface ExchangeSession {
  schema_version: SchemaVersion;
  exchange: string;
  timezone: string;
  state: SessionState;
  evaluated_at: string;
  local_time_ist: string;
  accepts_orders: boolean;
  reason?: string;
}

export interface QuoteView {
  schema_version: SchemaVersion;
  quote_id: string;
  instrument_id: string;
  exchange: string;
  symbol: string;
  as_of: string;
  ingested_at: string;
  provenance: Provenance;
  last_traded_price_paise: number | null;
  bid_paise: number | null;
  ask_paise: number | null;
  prev_close_paise: number | null;
  change_paise: number | null;
  change_bps: number | null;
  volume: number | null;
  freshness: FreshnessLevel;
  stale_reason?: string;
  age_ms: number | null;
  session_state: SessionState;
  price_dependent_actions_enabled: boolean;
}

export interface Holding {
  account_id: string;
  instrument_id: string;
  symbol: string;
  exchange: string;
  quantity: number;
  t1_quantity: number;
  average_price_paise: number;
  last_price_paise: number | null;
  market_value_paise: number | null;
  unrealized_pnl_paise: number | null;
  quote_freshness: FreshnessLevel;
}

export interface Position {
  account_id: string;
  instrument_id: string;
  symbol: string;
  exchange: string;
  product: string;
  net_quantity: number;
  average_price_paise: number;
  last_price_paise: number | null;
  unrealized_pnl_paise: number | null;
  realized_pnl_paise: number;
  quote_freshness: FreshnessLevel;
}

export interface PortfolioView {
  schema_version: SchemaVersion;
  portfolio_id: string;
  account_id: string;
  broker: string;
  as_of: string;
  ingested_at: string;
  provenance: Provenance;
  currency: string;
  available_margin_paise: number | null;
  used_margin_paise: number | null;
  cash_balance_paise: number | null;
  holdings: Holding[];
  positions: Position[];
  total_holdings_value_paise: number | null;
  total_unrealized_pnl_paise: number | null;
  warnings?: string[];
}

export interface OrderTicket {
  schema_version: SchemaVersion;
  ticket_id?: string;
  account_id: string;
  broker?: string;
  instrument_id: string;
  exchange?: string;
  symbol?: string;
  side: 'BUY' | 'SELL';
  order_type: 'LIMIT' | 'MARKET';
  product: 'CNC' | 'MIS';
  quantity: number;
  limit_price_paise: number | null;
  execution_mode: ExecutionMode;
  client_request_id?: string;
  created_at?: string;
}

export interface ChargeBreakdown {
  fee_schedule_version: string;
  brokerage_paise: number;
  stt_paise: number;
  exchange_txn_paise: number;
  sebi_charges_paise: number;
  stamp_duty_paise: number;
  gst_paise: number;
  total_charges_paise: number;
}

export interface RiskCheckResult {
  name: string;
  passed: boolean;
  code?: ErrorCode;
  message: string;
}

export interface RiskPreview {
  schema_version: SchemaVersion;
  preview_id: string;
  account_id: string;
  ticket_hash: string;
  ticket: OrderTicket;
  quote_as_of: string;
  quote_freshness: FreshnessLevel;
  reference_price_paise: number | null;
  gross_value_paise: number | null;
  charges: ChargeBreakdown | null;
  margin_required_paise: number | null;
  available_margin_paise: number | null;
  post_trade_margin_paise: number | null;
  net_order_value_paise: number | null;
  risk_checks: RiskCheckResult[];
  approval_eligible: boolean;
  blocking_errors?: DomainError[];
  warnings?: string[];
  expires_at: string;
  created_at: string;
  provenance: Provenance;
}

export interface ApprovalReceipt {
  schema_version: SchemaVersion;
  receipt_id: string;
  preview_id: string;
  account_id: string;
  ticket_hash: string;
  preview_digest: string;
  reference_price_paise: number;
  margin_required_paise: number;
  total_charges_paise: number;
  execution_mode: ExecutionMode;
  approved_by: string;
  approved_at: string;
  expires_at: string;
  used: boolean;
  immutable_terms: OrderTicket;
}

export interface OrderBlotterEntry {
  schema_version: SchemaVersion;
  order_id: string;
  receipt_id: string;
  preview_id: string;
  account_id: string;
  broker: string;
  instrument_id: string;
  exchange: string;
  symbol: string;
  side: 'BUY' | 'SELL';
  order_type: 'LIMIT' | 'MARKET';
  product: 'CNC' | 'MIS';
  quantity: number;
  limit_price_paise: number | null;
  reference_price_paise: number;
  filled_quantity: number;
  avg_fill_price_paise: number | null;
  status: 'SUBMITTED' | 'ACKNOWLEDGED' | 'FILLED' | 'CANCELED' | 'REJECTED';
  execution_mode: ExecutionMode;
  paper_only: boolean;
  sandbox_endpoint?: string;
  broker_order_ref?: string;
  total_charges_paise: number;
  margin_blocked_paise: number;
  created_at: string;
  updated_at: string;
  provenance: Provenance;
  correlation_id: string;
}

export interface AuditEvent {
  schema_version: SchemaVersion;
  event_id: string;
  sequence: number;
  timestamp: string;
  correlation_id: string;
  account_id: string;
  account_ref: string;
  action: string;
  outcome: string;
  error_code?: ErrorCode;
  details?: Record<string, string>;
}

export interface SnapshotPayload {
  schema_version: SchemaVersion;
  snapshot_id: string;
  sequence: number;
  generated_at: string;
  execution_mode: ExecutionMode;
  account: Account;
  session: ExchangeSession;
  watchlist: Watchlist;
  quotes: QuoteView[];
  portfolio: PortfolioView;
  blotter: OrderBlotterEntry[];
}

export interface WSMessage<T = unknown> {
  schema_version: SchemaVersion;
  type: 'snapshot' | 'quote_update' | 'session_update' | 'blotter_update' | 'heartbeat' | 'error';
  sequence: number;
  sent_at: string;
  account_id?: string;
  payload: T;
}
