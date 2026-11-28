# Indian F&O margin optimization

Estimate the margin for a hypothetical NIFTY options basket, compare it with an ordered broker-preview fixture, and rank affordable hedge additions. The default replay uses generated contracts, prices, lot sizes and portfolio observations. All amounts in JSON are integer INR paise.

## Quickstart

Use Python 3.12 with venv and make on macOS or Linux. From this directory run:

```sh
make setup
make demo
make check
```

Setup accepts `PYTHON=/path/to/python3.12`. The first install needs package-index access or a prepared wheelhouse. The demo and checks run offline. For a single request or a local API:

```sh
PYTHONPATH=src .venv/bin/python -m fo_margin estimate --request examples/spread.json
make serve
# In another terminal in this directory
curl -sS http://127.0.0.1:8000/v1/estimate -H 'Content-Type: application/json' --data-binary @examples/request.json
```

`GET /health` returns request counts, outcomes and aggregate processing time. The local server publishes its request schema at `/docs`.

## Reading the demo

At the fixture spot of ₹25,000, a 5% upward shock takes the index to ₹26,250. The 50-unit short 25,000 call then owes ₹62,500 on the stress grid. Its modeled requirement is **₹65,000** including a ₹2,500 short add-on. The independent preview fixture reports **₹67,000**. Its component breakdown attributes the full ₹2,000 difference to the short add-on.

Adding 50 units of the 25,200 call costs ₹2,250. The ₹200 strike gap caps the spread’s payout liability at ₹10,000 on this grid. Together with the short add-on, the **final modeled requirement is ₹14,750**. The short-first sequence still reaches ₹65,000 before the hedge arrives. Buying the hedge first gives the same final value and a ₹14,750 modeled peak. The gateway fixture contains only the short-first spread, so the reversed preview is unavailable.

`make report` writes the quote evidence, ranked alternatives, expiry flags and assumptions to `reports/demo.json`. It also checks seven amounts against hand calculations and writes `reports/validation.json`. The checked-in validation sample records the observed environment and results. [Validation sample](docs/validation.json)

## How it fits together

```text
Request → schema, freshness, expiry and whole-lot checks
          ├─ synthetic spot shocks → prefix peaks → constrained hedge ranking
          ├─ exact ordered preview fixture → source evidence
          └─ opt-in Kite basket preview using a current private instrument snapshot
                                 ↓
                 INR estimates, differences and coverage
```

The model is a synthetic stress approximation without exchange certification. It supports one index universe, flat starting portfolios, and one additional hedge instrument per alternative. The optional Kite adapter has mock transport coverage. Live account access and licensed official margin files remain unverified. The service is stateless. [Architecture](docs/architecture.md) · [Assumptions and provider coverage](docs/assumptions.md) · [Runbook](docs/runbook.md)
