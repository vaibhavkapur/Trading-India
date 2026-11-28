// Package synth generates deterministic, synthetic Indian-market cash-equity tick fixtures
// for offline testing, demos, and reproducible throughput benchmarks.
package synth

import (
	"fmt"
	"math/rand/v2"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
)

// InstrumentSpec defines a synthetic NSE/BSE cash-equity instrument with INR paise pricing.
type InstrumentSpec struct {
	ID         string
	Source     string
	BasePaise  int64 // e.g. 295000 = INR 2,950.00
	TickPaise  int64 // NSE/BSE standard tick size = 5 paise
	LotShares  int64
	HasSeq     bool
	HasEventTS bool
}

// DefaultUniverse returns a synthetic Indian NSE/BSE cash-equity universe.
func DefaultUniverse() []InstrumentSpec {
	return []InstrumentSpec{
		{ID: "NSE:CASH:SYNTHREL", Source: "zerodha", BasePaise: 295000, TickPaise: 5, LotShares: 1, HasSeq: true, HasEventTS: true},
		{ID: "NSE:CASH:SYNTHTCS", Source: "upstox", BasePaise: 412500, TickPaise: 5, LotShares: 1, HasSeq: true, HasEventTS: true},
		{ID: "NSE:CASH:SYNTHHDFC", Source: "groww", BasePaise: 171000, TickPaise: 5, LotShares: 1, HasSeq: false, HasEventTS: true},
		{ID: "BSE:CASH:SYNTHREL", Source: "dhan", BasePaise: 295010, TickPaise: 5, LotShares: 1, HasSeq: true, HasEventTS: false},
	}
}

// GeneratorOptions configures deterministic fixture generation.
type GeneratorOptions struct {
	Seed           int64
	Count          int
	EffectiveDate  string // YYYY-MM-DD in Asia/Kolkata (e.g. "2026-11-27")
	CaptureID      string
	IncludeEdgeOps bool // include equal-timestamp ties, duplicates, sequence gaps, and recorded gap markers
}

// GenerateEvents creates a deterministic slice of unsealed RecordedEvents (monotonic ordinals 1..N).
func GenerateEvents(opts GeneratorOptions) []domain.RecordedEvent {
	if opts.Count <= 0 {
		opts.Count = 40
	}
	if opts.EffectiveDate == "" {
		opts.EffectiveDate = "2026-11-27"
	}
	if opts.CaptureID == "" {
		opts.CaptureID = fmt.Sprintf("synth_capture_seed_%d", opts.Seed)
	}

	// Start at 09:15:00.000 IST on EffectiveDate (03:45:00.000 UTC).
	day, err := time.ParseInLocation(time.DateOnly, opts.EffectiveDate, domain.IST)
	if err != nil {
		day = time.Date(2026, 11, 27, 0, 0, 0, 0, domain.IST)
	}
	baseIST := time.Date(day.Year(), day.Month(), day.Day(), 9, 15, 0, 0, domain.IST)
	curUTC := baseIST.UTC()

	rng := rand.New(rand.NewPCG(uint64(opts.Seed), uint64(opts.Seed^0x5a5a5a5a)))
	universe := DefaultUniverse()
	prices := make([]int64, len(universe))
	seqs := make([]uint64, len(universe))
	vols := make([]int64, len(universe))
	for i, u := range universe {
		prices[i] = u.BasePaise
		seqs[i] = 1000
		vols[i] = 10000
	}

	prov := domain.Provenance{
		DataRights:          domain.RightsSynthetic,
		Synthetic:           true,
		CaptureID:           opts.CaptureID,
		SourceSchemaVersion: domain.SchemaEventV1,
		Seed:                opts.Seed,
		GeneratorVersion:    "synth-v1",
	}

	events := make([]domain.RecordedEvent, 0, opts.Count)
	var ord uint64

	for i := 0; i < opts.Count; i++ {
		ord++
		uIdx := i % len(universe)
		spec := universe[uIdx]

		// Step clock forward by 10..250ms unless creating an intentional equal-timestamp tie cluster.
		stepMS := int64(10 + rng.IntN(240))
		if opts.IncludeEdgeOps && (i == 6 || i == 7 || i == 8) {
			// Exact equal-timestamp tie cluster across multiple instruments/sources!
			stepMS = 0
		} else if opts.IncludeEdgeOps && i == 22 {
			// Deliberate 6.5-second time gap (exceeds default 5s threshold).
			stepMS = 6500
		}
		curUTC = curUTC.Add(time.Duration(stepMS) * time.Millisecond)

		// Deliberate recorded GapMarker at index 18.
		if opts.IncludeEdgeOps && i == 18 {
			gapStart := curUTC.Add(-400 * time.Millisecond)
			gapEnd := curUTC
			gap := &domain.GapMarker{
				SchemaVersion:     domain.SchemaGapV1,
				GapID:             domain.ComputeGapID("zerodha", "NSE:CASH:SYNTHREL", domain.GapReasonSourceDisconnect, ord, gapStart, gapEnd),
				Source:            "zerodha",
				Instrument:        "NSE:CASH:SYNTHREL",
				Reason:            domain.GapReasonSourceDisconnect,
				GapStartTS:        gapStart,
				GapEndTS:          gapEnd,
				DetectedAtOrdinal: ord,
				Details:           "synthetic upstream websocket reconnect window",
			}
			events = append(events, domain.RecordedEvent{
				SchemaVersion: domain.SchemaEventV1,
				Ordinal:       ord,
				EventTS:       domain.PtrTime(curUTC),
				ReceiveTS:     curUTC.Add(5 * time.Millisecond),
				IngestTS:      curUTC.Add(8 * time.Millisecond),
				Source:        "zerodha",
				Instrument:    "NSE:CASH:SYNTHREL",
				EffectiveDate: opts.EffectiveDate,
				ExecutionMode: domain.ModeFixture,
				Kind:          domain.KindGapMarker,
				Provenance:    prov,
				Gap:           gap,
			})
			continue
		}

		// Deliberate duplicate event at index 14 (replays exact previous zerodha sequence).
		if opts.IncludeEdgeOps && i == 14 && len(events) >= 4 {
			dup := events[len(events)-4]
			dup.Ordinal = ord
			dup.ID = ""
			dup.PrevHash = ""
			dup.RecordHash = ""
			dup.IngestTS = dup.ReceiveTS.Add(12 * time.Millisecond)
			events = append(events, dup)
			continue
		}

		// Price random walk in exact 5-paise ticks.
		deltaTicks := int64(rng.IntN(5) - 2)
		nextPrice := prices[uIdx] + deltaTicks*spec.TickPaise
		if nextPrice < 1000 {
			nextPrice = spec.BasePaise
		}
		prices[uIdx] = nextPrice

		seqs[uIdx]++
		// Deliberate sequence gap of 3 missing packets at index 12!
		if opts.IncludeEdgeOps && i == 12 && spec.HasSeq {
			seqs[uIdx] += 3
		}

		var seqPtr *uint64
		if spec.HasSeq {
			s := seqs[uIdx]
			seqPtr = &s
		}

		var evTS *time.Time
		if spec.HasEventTS {
			evTS = domain.PtrTime(curUTC)
		}

		netLag := time.Duration(2+rng.IntN(18)) * time.Millisecond
		recvTS := curUTC.Add(netLag)
		ingTS := recvTS.Add(time.Duration(1+rng.IntN(4)) * time.Millisecond)

		bid := nextPrice - spec.TickPaise
		ask := nextPrice + spec.TickPaise
		bidQty := int64(10 + rng.IntN(250))
		askQty := int64(10 + rng.IntN(250))
		tradeQty := int64(1 + rng.IntN(50))
		vols[uIdx] += tradeQty

		kind := domain.KindQuote
		payload := &domain.MarketPayload{
			Currency:  "INR",
			PriceUnit: "paise",
			QtyUnit:   "shares",
			LastPaise: domain.PtrInt64(nextPrice),
			BidPaise:  domain.PtrInt64(bid),
			AskPaise:  domain.PtrInt64(ask),
			BidQty:    domain.PtrInt64(bidQty),
			AskQty:    domain.PtrInt64(askQty),
			Volume:    domain.PtrInt64(vols[uIdx]),
		}
		if i%5 == 0 {
			kind = domain.KindTrade
			payload.TradeQty = domain.PtrInt64(tradeQty)
		} else if i%7 == 0 && spec.Source == "zerodha" {
			kind = domain.KindDepth
			payload.Depth = &domain.Depth{
				Bids: []domain.Level{
					{PricePaise: bid, QuantityShares: bidQty},
					{PricePaise: bid - spec.TickPaise, QuantityShares: bidQty + 25},
				},
				Asks: []domain.Level{
					{PricePaise: ask, QuantityShares: askQty},
					{PricePaise: ask + spec.TickPaise, QuantityShares: askQty + 30},
				},
			}
		}

		events = append(events, domain.RecordedEvent{
			SchemaVersion: domain.SchemaEventV1,
			Ordinal:       ord,
			EventTS:       evTS,
			ReceiveTS:     recvTS,
			IngestTS:      ingTS,
			SourceSeq:     seqPtr,
			Source:        spec.Source,
			Instrument:    spec.ID,
			EffectiveDate: opts.EffectiveDate,
			ExecutionMode: domain.ModeFixture,
			Kind:          kind,
			Provenance:    prov,
			Payload:       payload,
		})
	}

	return events
}
