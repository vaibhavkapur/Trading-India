// Package testkit builds small synthetic inputs for tests. Nothing here is
// real market or account data.
package testkit

import (
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/fixture"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Epoch is Friday 27 November 2026, 10:15:00 Asia/Kolkata: inside the regular
// cash session, on a whole second.
var Epoch = time.Date(2026, 11, 27, 4, 45, 0, 0, time.UTC)

// Instrument is a generated NSE cash instrument with identifiers for all four
// brokers.
func Instrument() domain.InstrumentRef {
	return domain.InstrumentRef{
		InstrumentID: "SYN-NSE-EQ-0001", Exchange: "NSE", Segment: "CASH", Symbol: "SYNTHA",
		TickSizePaise: 5, Synthetic: true, EffectiveFrom: "2026-01-01",
		BrokerKeys: map[domain.BrokerID]map[string]string{
			domain.Zerodha: {"exchange_tradingsymbol": "NSE:SYNTHA", "instrument_token": "900001"},
			domain.Upstox:  {"instrument_key": "NSE_EQ|INE000S01011", "response_key": "NSE_EQ:SYNTHA"},
			domain.Groww:   {"exchange": "NSE", "segment": "CASH", "trading_symbol": "SYNTHA"},
			domain.Dhan:    {"exchange_segment": "NSE_EQ", "security_id": "900001"},
		},
	}
}

// Dur converts to the JSON duration type.
func Dur(d time.Duration) domain.Duration { return domain.Duration(d) }

// RESTPlan is a REST plan with one request every interval.
func RESTPlan(id string, op domain.Operation, interval, warmup, window time.Duration) domain.ProbePlan {
	return domain.ProbePlan{
		SchemaVersion: domain.SchemaProbePlan, ID: id, Endpoint: op,
		Rate:    domain.Rate{MaxRequests: 1, Per: Dur(interval)},
		Window:  domain.Window{Duration: Dur(window), Warmup: Dur(warmup)},
		Timeout: Dur(time.Second), Connection: domain.ConnReuse,
	}
}

// StreamPlan is a tick-stream plan.
func StreamPlan(id string, warmup, window, staleAfter time.Duration) domain.ProbePlan {
	return domain.ProbePlan{
		SchemaVersion: domain.SchemaProbePlan, ID: id, Endpoint: domain.OpWSTicks,
		Rate:    domain.Rate{MaxRequests: 1, Per: Dur(time.Second)},
		Window:  domain.Window{Duration: Dur(window), Warmup: Dur(warmup)},
		Timeout: Dur(2 * time.Second),
		Stream:  &domain.StreamPlan{StaleAfter: Dur(staleAfter), BackoffInitial: Dur(500 * time.Millisecond), BackoffMax: Dur(4 * time.Second)},
	}
}

// Script is a broker script with a constant REST latency.
func Script(latency time.Duration) fixture.BrokerScript {
	return fixture.BrokerScript{
		REST: fixture.RESTScript{
			Latency: fixture.Latency{Base: Dur(latency)},
			Connect: Dur(5 * time.Millisecond), TLS: Dur(10 * time.Millisecond),
			SourceLag: Dur(300 * time.Millisecond),
		},
		Stream: fixture.StreamScript{
			TickInterval: Dur(500 * time.Millisecond),
			Delivery:     fixture.Latency{Base: Dur(20 * time.Millisecond)},
			Connect:      Dur(15 * time.Millisecond),
		},
	}
}

// Scenario wraps broker scripts into a scenario.
func Scenario(id string, scripts map[domain.BrokerID]fixture.BrokerScript) fixture.Scenario {
	return fixture.Scenario{SchemaVersion: domain.SchemaFaultScript, ID: id, Description: "test scenario", Brokers: scripts}
}
