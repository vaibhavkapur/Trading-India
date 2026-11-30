package contracts

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"
)

const planEnvelope = `{
  "schema_version": "platform.event/v1",
  "event_id": "evt_fixture_000001",
  "event_type": "quote.observed",
  "mode": "fixture",
  "workspace_id": "ws_demo",
  "scenario_id": "india-demo-v1",
  "correlation_id": "run_001",
  "causation_id": null,
  "occurred_at": "2026-11-26T03:45:00Z",
  "received_at": "2026-11-26T03:45:00.035Z",
  "source": {"component": "market-data-aggregator", "broker": "zerodha", "native_schema": "mda.market_event/v1"},
  "data_rights": "synthetic",
  "payload": {"listing_id": "fixture:NSE:CASH:EQ:DEMO", "bid_paise": 10000, "ask_paise": 10005, "exchange_sequence": null}
}`

func TestAllSixteenVersionsCompile(t *testing.T) {
	vs, err := Versions()
	if err != nil {
		t.Fatal(err)
	}
	if len(vs) != 16 {
		t.Fatalf("got %d schema versions: %v", len(vs), vs)
	}
}

func TestPlanEnvelopeIsValid(t *testing.T) {
	v, err := Validate([]byte(planEnvelope))
	if err != nil || v != Event {
		t.Fatalf("%s %v", v, err)
	}
}

func mutate(t *testing.T, doc string, f func(m map[string]any)) []byte {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal([]byte(doc), &m); err != nil {
		t.Fatal(err)
	}
	f(m)
	out, _ := json.Marshal(m)
	return out
}

func TestIncompatibleDocumentsRejected(t *testing.T) {
	cases := map[string]func(m map[string]any){
		"unknown field":       func(m map[string]any) { m["access_token"] = "x" },
		"live mode":           func(m map[string]any) { m["mode"] = "live" },
		"uncontrolled type":   func(m map[string]any) { m["event_type"] = "order.place_live" },
		"non-UTC timestamp":   func(m map[string]any) { m["received_at"] = "2026-11-26T09:15:00+05:30" },
		"missing received_at": func(m map[string]any) { delete(m, "received_at") },
		"invented broker":     func(m map[string]any) { m["source"].(map[string]any)["broker"] = "robinhood" },
		"bad data rights":     func(m map[string]any) { m["data_rights"] = "scraped" },
	}
	for name, f := range cases {
		if _, err := Validate(mutate(t, planEnvelope, f)); !errors.Is(err, ErrInvalid) {
			t.Errorf("%s: err = %v; want ErrInvalid", name, err)
		}
	}
	for _, v := range []string{"platform.event/v2", "mda.market_event/v1", ""} {
		doc := mutate(t, planEnvelope, func(m map[string]any) { m["schema_version"] = v })
		if _, err := Validate(doc); !errors.Is(err, ErrUnknownVersion) {
			t.Errorf("version %q: err = %v; want ErrUnknownVersion", v, err)
		}
	}
	// A valid event presented as another contract is rejected, not coerced.
	if err := ValidateAs(Fill, []byte(planEnvelope)); !errors.Is(err, ErrInvalid) {
		t.Errorf("cross-contract: %v", err)
	}
}

func TestUnitsAndNulls(t *testing.T) {
	snap := `{"schema_version":"platform.market_snapshot/v1","snapshot_id":"snap_1","mode":"fixture",
	 "listing_id":"fixture:NSE:CASH:EQ:DEMOBANK","as_of":"2026-11-26T03:45:01Z","data_rights":"synthetic","source_checksum":null,
	 "quotes":[{"source":{"component":"market-data-aggregator","broker":"zerodha","native_schema":null},
	   "bid_paise":10000,"ask_paise":null,"bid_qty":50,"ask_qty":null,"last_paise":null,"source_time":null,
	   "received_at":"2026-11-26T03:45:00.035Z","exchange_sequence":null,"age_ms":965,"quality":"missing_side"}]}`
	if err := ValidateAs(MarketSnapshot, []byte(snap)); err != nil {
		t.Fatalf("missing ask must be representable as null: %v", err)
	}
	for name, repl := range map[string][2]string{
		"float price":        {`"bid_paise":10000`, `"bid_paise":100.00`},
		"zero for missing":   {`"ask_paise":null`, `"ask_paise":0`},
		"string price":       {`"bid_paise":10000`, `"bid_paise":"100.00"`},
		"lowercase exchange": {`fixture:NSE:CASH`, `fixture:nse:CASH`},
	} {
		bad := strings.Replace(snap, repl[0], repl[1], 1)
		if bad == snap {
			t.Fatalf("%s: replacement did not apply", name)
		}
		if err := ValidateAs(MarketSnapshot, []byte(bad)); !errors.Is(err, ErrInvalid) {
			t.Errorf("%s accepted: %v", name, err)
		}
	}
}
