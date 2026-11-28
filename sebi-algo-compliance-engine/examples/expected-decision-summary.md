# Example Compliance Evaluation Explained by Fixtures

## Input Request

See [order-evaluate-request.json](order-evaluate-request.json).

Key exact values derived from synthetic fixtures:
- **Instrument:** `FIXEQA` (`im1:NSE:CASH:EQ:isin-INE000A01001:::`) from `fixtures/instruments/instruments.json` — `active=true`, `tick_size_paise=5` (₹0.05), `lot_units=1`.
- **Price & Quantity:** `price_paise=245050` (₹2,450.50 — exact multiple of 5 paise), `quantity=10` (multiple of `lot_units=1`).
- **Exact Notional:** `245050 × 10 = 2,450,500 paise` (₹24,505.00), well below the v1 policy ceiling of `25,000,000 paise` (₹2,50,000.00).
- **Auth & Static IP:** Resolved from `fixtures/auth/sessions.json` for `acct_fix_upstox_01`: `status=active`, `daily_login_verified=true`, scopes include `orders.write`, `registered_static_ip=198.51.100.11` matching `source_ip=198.51.100.11` with `static_ip_verified=true`.
- **Algo Identification:** `algo_category=white_box`, `algo_tag=ALGO-WHITEBOX-01`, `algo_registration_id=NSE-ALGO-REG-2026-0001`.
- **Rate Windows:** Both `retail_ops_1s` (limit 10 ops/sec) and `retail_ops_60s` (limit 120 per-account / 150 cross-broker) decrement by 1 across `per_account` and `cross_broker_entity` scopes simultaneously.
- **Sandbox Dispatch:** Because `mode=sandbox` and `broker=upstox` has `sandbox_orders_supported=true` in `fixtures/sources/register.json`, the offline mock adapter `upstox_sandbox_offline_mock` returns a deterministic synthetic `sandbox_order_id` (`sbxupx_*`). Submitting the same `mode=sandbox` request for `zerodha`, `groww`, or `dhan` fails closed with `ERR_SANDBOX_UNSUPPORTED`.

## Example Verdict Fields

```json
{
  "schema_version": "sace.compliance_decision/v1",
  "mode": "sandbox",
  "broker": "upstox",
  "action": "place",
  "verdict": "ALLOW",
  "policy_version_id": "pol-sebi-retail-algo-2025-v1",
  "evaluated_at_utc": "2026-11-28T05:00:00Z",
  "evaluated_at_ist": "2026-11-28T10:30:00+05:30",
  "sandbox_dispatch": {
    "attempted": true,
    "accepted": true,
    "adapter_name": "upstox_sandbox_offline_mock"
  },
  "redacted": true
}
```
