# Worked example

Everything here is synthetic. The instruments, prices and account are invented, the venue is simulated, and no real order exists.

| File | What it is |
| --- | --- |
| [`buy-10-merubank.json`](buy-10-merubank.json) | A request, the agent's result, the approval and the execution |
| [`failure-over-limit.json`](failure-over-limit.json) | A request the gate denies |
| [`walkthrough.py`](walkthrough.py) | Drives a running gate and agent through the same flow over HTTP and checks each answer |

The two JSON files are written by `scripts/gen_web_testdata.py` from a real gate process, and a contract test checks they still match what the services produce. Regenerating them changes only the approval's random nonce.

## Buy 10 MERUBANK

Request, after the owner has answered the two clarifications (which listing, which product):

```json
{"text": "Buy 10 shares of MERUBANK", "selections": {"instrument_key": "NSE:MERUBANK", "product": "CNC"}}
```

Result: `PROPOSED`.

> BUY 10 NSE:MERUBANK CNC LIMIT at ₹2,450.50, notional ₹24,505.00; estimated charges ₹29.09. Passed 34 policy checks.

Where each value comes from:

| Value | Source |
| --- | --- |
| Instrument `NSE:MERUBANK`, ISIN `INE0SYN01018`, lot 1, tick ₹0.05 | `fixtures/instruments.json` |
| Limit ₹2,450.50 | The ask in `fixtures/quotes.json` (`ask_paise: 245050`). The user gave no price, so the agent used the touch for a buy; the proposal records `price_basis: TOUCH` |
| Reference last price ₹2,450.25 | `ltp_paise: 245025` in the same quote |
| Notional ₹24,505.00 | 10 × ₹2,450.50 = 2,450,500 paise |
| Quote age 400 ms | Fixture quotes are stamped 400 ms behind the fixture clock (`quote_age_ms` in `fixtures/quotes.json`); the limit is 5,000 ms |
| Created 05:00:00Z, expires 05:05:00Z | Fixture clock start `2026-11-27T05:00:00Z` (10:30 IST) plus the 300 s proposal lifetime in `config/policy.v1.json` |
| Charges ₹29.09 | `config/fees.synthetic.v1.json`, below |

Charges, for a CNC buy on turnover of 2,450,500 paise. Rates are parts per ten million; each component is rounded half-up to a paisa:

| Component | Rate | Calculation | Paise |
| --- | ---: | --- | ---: |
| `EXCHANGE_TXN` | 300 | 2,450,500 × 300 / 10⁷ = 73.515 | 74 |
| `SECURITIES_TXN_TAX` (CNC) | 10,000 | 2,450,500 × 10,000 / 10⁷ = 2,450.5 | 2,451 |
| `STAMP_DUTY` (CNC buy) | 1,500 | 2,450,500 × 1,500 / 10⁷ = 367.575 | 368 |
| `REGULATORY_FEE` | 10 | 2,450,500 × 10 / 10⁷ = 2.4505 | 2 |
| `GST` | 18% | of brokerage 0 + 74 + 2 = 76 → 13.68 | 14 |
| **Total** | | | **2,909** |

Brokerage is zero because the schedule charges it only on MIS. These rates are invented and must not be used to estimate real costs.

The owner approves with the terms hash shown, and the gate issues approval `apr_000001`. Redeeming it re-runs the checks and places one order:

| Value | Source |
| --- | --- |
| Outcome `ACKED`, status `COMPLETE` | The simulated venue fills a buy limit at or above the ask immediately |
| Filled 10 at ₹2,450.50 | The fixture ask |
| Charges ₹29.09 | Same schedule, applied to the filled turnover |
| Client order ID `ATP-apr_000001` | Derived from the approval, which is what makes a resend of the same approval the same order |
| Environment `PAPER_SIMULATED` | Always, in this build |

The approval token in the file is a placeholder; the real one is never written to disk.

## Failure: over the limit

```json
{"text": "Buy 100 NSE:MERUBANK CNC", "selections": {}}
```

Result: `POLICY_DENIED`. The proposal is registered and recorded, but it cannot be approved.

| Failed check | Observed | Limit | Why |
| --- | --- | --- | --- |
| `MAX_ORDER_NOTIONAL` | ₹2,45,050.00 | ₹2,00,000.00 | 100 × ₹2,450.50 |
| `MAX_POSITION_NOTIONAL` | ₹3,43,060.00 | ₹3,00,000.00 | 40 shares already held (`fixtures/portfolio.json`) at the last price ₹2,450.25 = ₹98,010.00, plus this order |

The other 32 checks pass, and the decision lists them all.

## Walkthrough script

With the gate and agent running (`make run-gate`, `make run-agent`):

```bash
python3 examples/walkthrough.py
```

It needs only the Python standard library. It checks nine steps and exits non-zero if any differs:

1. Both services are healthy and in fixture mode.
2. `Buy 10 shares of MERUBANK` gets a clarification offering `BSE:MERUBANK` and `NSE:MERUBANK`.
3. With the instrument and product chosen, the result is the proposal above.
4. The agent's token on `POST /v1/approvals` gets `403 SCOPE_DENIED`.
5. The owner's token with a wrong terms hash gets `409 TERMS_HASH_MISMATCH`.
6. The owner approves the real hash.
7. Redeeming the approval gives `ACKED`, `COMPLETE`, 10 filled at ₹2,450.50, charges ₹29.09.
8. Redeeming it again gets `409 APPROVAL_CONSUMED`, and the venue still has one order.
9. The audit reconstruction is complete, the hash chain verifies, and both policy decisions replay to the same result.

It places a simulated order, so run it against a fresh or reset gate if you want the same numbers each time. For the same scenarios without starting anything, use `make demo`.
