package oms

import (
	"context"
	"time"
)

func (a *API) diagnostics(ctx context.Context) (any, error) {
	orders, e := a.Store.Orders(ctx)
	if e != nil {
		return nil, e
	}
	var latest *time.Time
	observed := 0
	issues := map[string]int{}
	for _, o := range orders {
		if o.Observed != nil {
			observed++
			if latest == nil || o.Observed.After(*latest) {
				latest = o.Observed
			}
		}
		if o.Issue != "" {
			issues[o.Issue]++
		}
	}
	work, e := a.Store.Outstanding(ctx)
	if e != nil {
		return nil, e
	}
	states := map[string]int{}
	for _, w := range work {
		states[w.State]++
	}
	m := a.Metrics.snapshot()
	m["evidence_coverage"] = map[string]int{"orders": len(orders), "observed": observed}
	m["latest_broker_observation"] = latest
	m["reconciliation_reasons"] = issues
	m["outbox_states"] = states
	m["catalog_age_seconds_at_fixture_clock"] = int64(Observation.Sub(a.Store.Catalog.Observed) / time.Second)
	return m, nil
}
