package monitor

import "time"

type Leg struct {
	Venue    string    `json:"venue"`
	Listing  string    `json:"listing_id"`
	QuoteID  string    `json:"quote_id"`
	Exchange time.Time `json:"exchange_ts"`
	Received time.Time `json:"receive_ts"`
	Ingested time.Time `json:"ingest_ts"`
	Price    int64     `json:"price_paise"`
	Size     int64     `json:"displayed_shares"`
	Fee      int64     `json:"fee_paise"`
}
type FeasibilityFlag string
type Discrepancy struct {
	Version  string            `json:"schema_version"`
	ID       string            `json:"id"`
	Match    MatchKey          `json:"match_key"`
	Observed time.Time         `json:"observed_at"`
	Buy      Leg               `json:"buy"`
	Sell     Leg               `json:"sell"`
	Quantity int64             `json:"shares"`
	Gross    int64             `json:"gross_paise"`
	Net      int64             `json:"estimated_net_paise"`
	AgeMS    int64             `json:"oldest_age_ms"`
	SkewMS   int64             `json:"exchange_skew_ms"`
	Flags    []FeasibilityFlag `json:"feasibility_flags"`
}

func fee(notional, bps int64) int64 { return (notional*bps + 9999) / 10000 }
func leg(q Quote, price, size, cost int64) Leg {
	return Leg{q.Venue, q.Listing, q.ID, q.Exchange, q.Receive, q.Ingest, price, size, cost}
}
func calculate(c Config, policyID string, p Pair, buy, sell Quote, seller Listing, age, skew time.Duration) Discrepancy {
	qty := min(c.Target, *buy.AskSize, *sell.BidSize)
	buyValue := qty * *buy.Ask
	sellValue := qty * *sell.Bid
	buyFee := fee(buyValue, *c.Fees.Buy)
	sellFee := fee(sellValue, *c.Fees.Sell)
	flags := []FeasibilityFlag{"settlement_unverified"}
	switch {
	case seller.Inventory == nil:
		flags = append(flags, "inventory_unknown", "short_sale_unverified")
	case *seller.Inventory < qty:
		flags = append(flags, "inventory_insufficient", "short_sale_unverified")
	default:
		flags = append(flags, "inventory_covers_size")
	}
	if qty < c.Target {
		flags = append(flags, "displayed_size_limited")
	}
	d := Discrepancy{
		Version: "monitor.discrepancy/v1", Match: p.Key(), Observed: buy.Ingest,
		Buy: leg(buy, *buy.Ask, *buy.AskSize, buyFee), Sell: leg(sell, *sell.Bid, *sell.BidSize, sellFee),
		Quantity: qty, Gross: sellValue - buyValue, Net: sellValue - buyValue - buyFee - sellFee,
		AgeMS: age.Milliseconds(), SkewMS: skew.Milliseconds(), Flags: flags,
	}
	if sell.Ingest.After(d.Observed) {
		d.Observed = sell.Ingest
	}
	d.ID = digest([]any{policyID, d})
	return d
}
