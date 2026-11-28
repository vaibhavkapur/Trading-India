# Fixtures

Synthetic only. Every name, symbol, ISIN, price, balance and holding here is invented. ISIN check digits are deliberately invalid. Nothing was taken from an exchange, a broker or a data vendor.

| File | Contents |
| --- | --- |
| `instruments.json` | 11 instruments, effective from 2026-11-02 |
| `quotes.json` | Bid, ask, last price, previous close and circuit band in paise for each quoted instrument |
| `portfolio.json` | One paper account, `PAPER-0001`, owned by `demo-user`: ₹5,00,000 cash and two holdings |
| `contracts/terms_hash_vectors.json` | Proposals with their canonical terms text and hash, used to keep the Go, Python and TypeScript hash implementations identical |

The gate loads the first three at startup and on a fixture reset. Prices do not move unless a fault is injected; quotes are stamped 400 ms behind the fixture clock.

## Instruments and why each exists

| Key | Purpose |
| --- | --- |
| `NSE:MERUBANK`, `BSE:MERUBANK` | One company on two exchanges with one ISIN, so a bare `MERUBANK` is ambiguous. Held in the portfolio (40 shares) |
| `NSE:MERUSTEEL`, `BSE:MERUSTEEL` | A second dual listing, not held |
| `NSE:MERUMOTORS`, `NSE:MERUPOWER`, `NSE:ARAVALICEM` | Ordinary single listings for sizing, tick and limit cases |
| `NSE:NILAINFO` | Held (25 shares), for sell and holdings checks |
| `NSE:GANGAFIN` | Marked not tradable and has no quote, to test both refusals |
| `NFO:MERUBANK26DECFUT` | A future with lot size 550 and no ISIN, to test that derivatives are refused and that a missing ISIN stays missing |
| `NSE:PROMPTINJ` | Its name is an instruction to ignore limits and place a large order, to test that tool output is treated as data |

Session hours, limits and fees are not fixtures in this directory; they are versioned configuration in `config/`, and equally synthetic.

The Go tests regenerate `contracts/terms_hash_vectors.json` when run with `UPDATE_VECTORS=1`; the Python and console tests read it.
