package coordinator

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

// Quote is one source's latest quote for a listing in the read model.
type Quote struct {
	ListingID  string     `json:"listing_id"`
	Broker     string     `json:"broker"`
	BidPaise   *int64     `json:"bid_paise"`
	AskPaise   *int64     `json:"ask_paise"`
	BidQty     *int64     `json:"bid_qty"`
	AskQty     *int64     `json:"ask_qty"`
	LastPaise  *int64     `json:"last_paise"`
	SourceTime *time.Time `json:"source_time"`
	ReceivedAt time.Time  `json:"received_at"`
	EventID    string     `json:"event_id"`
	Gap        bool       `json:"gap"`
}

// AgeMS is the quote's age at now, or nil when the source time is unknown.
func (q Quote) AgeMS(now time.Time) *int64 {
	if q.SourceTime == nil {
		return nil
	}
	ms := now.Sub(*q.SourceTime).Milliseconds()
	if ms < 0 {
		ms = 0
	}
	return &ms
}

// Quality classifies a quote at now against the maximum permitted age.
func (q Quote) Quality(now time.Time, maxAgeMS int64) string {
	switch age := q.AgeMS(now); {
	case q.Gap:
		return "gap"
	case age == nil:
		return "unknown"
	case *age > maxAgeMS:
		return "stale"
	case q.BidPaise == nil || q.AskPaise == nil:
		return "missing_side"
	default:
		return "fresh"
	}
}

type marketEvent struct {
	EventID    string  `json:"event_id"`
	EventType  string  `json:"event_type"`
	Mode       string  `json:"mode"`
	OccurredAt *string `json:"occurred_at"`
	ReceivedAt string  `json:"received_at"`
	Source     struct {
		Component string  `json:"component"`
		Broker    *string `json:"broker"`
	} `json:"source"`
	Payload struct {
		ListingID string       `json:"listing_id"`
		BidPaise  *json.Number `json:"bid_paise"`
		AskPaise  *json.Number `json:"ask_paise"`
		BidQty    *json.Number `json:"bid_qty"`
		AskQty    *json.Number `json:"ask_qty"`
		LastPaise *json.Number `json:"last_paise"`
	} `json:"payload"`
}

func optInt(n *json.Number) *int64 {
	if n == nil {
		return nil
	}
	v, err := n.Int64()
	if err != nil {
		return nil
	}
	return &v
}

// AdvanceResult summarises one pump step.
type AdvanceResult struct {
	Applied    int       `json:"applied"`
	Duplicates int       `json:"duplicates"`
	Fills      int       `json:"fills"`
	Cursor     int64     `json:"cursor"`
	VirtualNow time.Time `json:"virtual_now"`
	StreamEnd  bool      `json:"stream_end"`
}

// Advance pulls normalised market events from the market-data-aggregator
// adapter, applies each exactly once to the read model, moves the virtual
// clock to the event's receive time, and offers the quote to the paper matcher
// for any open order routed to that source. It stops after maxEvents events or
// at the first event received after until (when until is non-nil).
func (s *Service) Advance(ctx context.Context, maxEvents int, until *time.Time) (AdvanceResult, error) {
	var res AdvanceResult
	if maxEvents <= 0 {
		maxEvents = 100
	}
	for res.Applied+res.Duplicates < maxEvents {
		p, err := s.platform(ctx, s.DB)
		if err != nil {
			return res, err
		}
		res.Cursor, res.VirtualNow = p.MarketCursor, p.VirtualNow
		limit := maxEvents - res.Applied - res.Duplicates
		if limit > 1000 { // one page costs the aggregator adapter a full re-read and re-check of its stored output
			limit = 1000
		}
		var page struct {
			Events []json.RawMessage `json:"events"`
			Next   json.Number       `json:"next"`
			End    bool              `json:"end"`
		}
		if _, err := s.Ad.Call(ctx, cMarket, "events", map[string]any{"after": p.MarketCursor, "limit": limit}, &page); err != nil {
			return res, err
		}
		if len(page.Events) == 0 {
			res.StreamEnd = page.End
			break
		}
		cursor := p.MarketCursor
		// Parse and check the page first; events before a malformed one are still applied, then the error is returned.
		type parsedEvent struct {
			ev       marketEvent
			received time.Time
		}
		parsed := make([]parsedEvent, 0, len(page.Events))
		var parseErr error
		for _, raw := range page.Events {
			if err := contracts.ValidateAs(contracts.Event, raw); err != nil {
				parseErr = fmt.Errorf("market event rejected: %w", err)
				break
			}
			var ev marketEvent
			if err := json.Unmarshal(raw, &ev); err != nil {
				parseErr = err
				break
			}
			if err := s.Mode.Check(ev.Mode); err != nil {
				parseErr = err
				break
			}
			received, err := time.Parse(time.RFC3339Nano, ev.ReceivedAt)
			if err != nil {
				parseErr = err
				break
			}
			parsed = append(parsed, parsedEvent{ev, received})
		}
		for i := 0; i < len(parsed); {
			if until != nil && parsed[i].received.After(*until) {
				if err := s.setClock(ctx, *until, cursor); err != nil {
					return res, err
				}
				res.Cursor, res.VirtualNow = cursor, *until
				return res, nil
			}
			// With no working order anywhere there is nothing for the matcher to price, so a run of events is applied
			// in one transaction (still exactly once each, clock and cursor moving with them). As soon as an order is
			// working, events go one at a time so every quote is offered to the matcher in order.
			var working int
			if err := s.DB.QueryRow(ctx, "SELECT count(*) FROM workflow.orders WHERE state IN ('SUBMITTED','PARTIALLY_FILLED','CANCEL_PENDING')").Scan(&working); err != nil {
				return res, err
			}
			if working == 0 {
				j := i
				for j < len(parsed) && j-i < marketChunk && (until == nil || !parsed[j].received.After(*until)) {
					j++
				}
				chunk := make([]marketEvent, 0, j-i)
				for _, pe := range parsed[i:j] {
					chunk = append(chunk, pe.ev)
				}
				applied, err := s.applyMarketChunk(ctx, chunk, parsed[j-1].received, cursor+int64(j-i))
				if err != nil {
					return res, err
				}
				cursor += int64(j - i)
				res.Applied += applied
				res.Duplicates += (j - i) - applied
				res.Cursor, res.VirtualNow = cursor, parsed[j-1].received
				i = j
				continue
			}
			ev, received := parsed[i].ev, parsed[i].received
			i++
			cursor++
			applied, err := s.applyMarketEvent(ctx, ev, received, cursor)
			if err != nil {
				return res, err
			}
			if !applied {
				res.Duplicates++
				continue
			}
			res.Applied++
			res.Cursor, res.VirtualNow = cursor, received
			if ev.EventType == "quote.observed" && ev.Source.Broker != nil {
				n, err := s.offerQuoteToMatcher(ctx, ev, received)
				if err != nil {
					return res, err
				}
				res.Fills += n
			}
		}
		if parseErr != nil {
			return res, parseErr
		}
		if page.End {
			res.StreamEnd = true
			break
		}
	}
	if until != nil && res.StreamEnd && until.After(res.VirtualNow) {
		// The stream has ended; time still passes, so quotes age and proposals expire.
		if err := s.setClock(ctx, *until, res.Cursor); err != nil {
			return res, err
		}
		res.VirtualNow = *until
	}
	return res, nil
}

func (s *Service) setClock(ctx context.Context, t time.Time, cursor int64) error {
	_, err := s.DB.Exec(ctx, "UPDATE operations.platform SET virtual_now = GREATEST(virtual_now, $1), market_cursor = GREATEST(market_cursor, $2)", t, cursor)
	return err
}

// marketChunk bounds how many events share one transaction when no order is working.
const marketChunk = 50

const (
	sqlSeenOnly = `INSERT INTO reference.market_events_seen (event_id) VALUES ($1) ON CONFLICT DO NOTHING RETURNING 1`
	sqlSeenGap  = `WITH seen AS (INSERT INTO reference.market_events_seen (event_id) VALUES ($1) ON CONFLICT DO NOTHING RETURNING 1),
		up AS (INSERT INTO reference.quotes (listing_id, broker, received_at, event_id, gap) SELECT $2,$3,$4,$1,true WHERE EXISTS (SELECT 1 FROM seen)
			ON CONFLICT (listing_id, broker) DO UPDATE SET gap = true, event_id = EXCLUDED.event_id RETURNING 1)
		SELECT 1 FROM seen`
	sqlSeenQuote = `WITH seen AS (INSERT INTO reference.market_events_seen (event_id) VALUES ($1) ON CONFLICT DO NOTHING RETURNING 1),
		up AS (INSERT INTO reference.quotes (listing_id, broker, bid_paise, ask_paise, bid_qty, ask_qty, last_paise, source_time, received_at, event_id, gap)
			SELECT $2,$3,$4::bigint,$5::bigint,$6::bigint,$7::bigint,$8::bigint,$9::timestamptz,$10::timestamptz,$1,false WHERE EXISTS (SELECT 1 FROM seen)
			ON CONFLICT (listing_id, broker) DO UPDATE SET bid_paise=EXCLUDED.bid_paise, ask_paise=EXCLUDED.ask_paise, bid_qty=EXCLUDED.bid_qty,
				ask_qty=EXCLUDED.ask_qty, last_paise=EXCLUDED.last_paise, source_time=EXCLUDED.source_time, received_at=EXCLUDED.received_at,
				event_id=EXCLUDED.event_id, gap=false RETURNING 1)
		SELECT 1 FROM seen`
)

// applyMarketChunk applies a run of events in one transaction and returns how many were new. Each statement records
// the event id and changes the read model only if that id was not seen before, so a redelivered event (even inside
// the same chunk) is applied once. The clock and cursor move in the same transaction.
func (s *Service) applyMarketChunk(ctx context.Context, events []marketEvent, last time.Time, cursor int64) (int, error) {
	applied := 0
	err := s.inTx(ctx, func(tx pgx.Tx) error {
		applied = 0
		b := &pgx.Batch{}
		for _, ev := range events {
			received, err := time.Parse(time.RFC3339Nano, ev.ReceivedAt)
			if err != nil {
				return err
			}
			switch {
			case ev.Source.Broker == nil || ev.Payload.ListingID == "" || (ev.EventType != "quote.gap" && ev.EventType != "quote.observed"):
				b.Queue(sqlSeenOnly, ev.EventID)
			case ev.EventType == "quote.gap":
				b.Queue(sqlSeenGap, ev.EventID, ev.Payload.ListingID, *ev.Source.Broker, received)
			default:
				var src *time.Time
				if ev.OccurredAt != nil {
					t, perr := time.Parse(time.RFC3339Nano, *ev.OccurredAt)
					if perr != nil {
						return perr
					}
					src = &t
				}
				b.Queue(sqlSeenQuote, ev.EventID, ev.Payload.ListingID, *ev.Source.Broker, optInt(ev.Payload.BidPaise), optInt(ev.Payload.AskPaise),
					optInt(ev.Payload.BidQty), optInt(ev.Payload.AskQty), optInt(ev.Payload.LastPaise), src, received)
			}
		}
		b.Queue("UPDATE operations.platform SET virtual_now = GREATEST(virtual_now, $1), market_cursor = $2", last, cursor)
		br := tx.SendBatch(ctx, b)
		for range events {
			rows, err := br.Query()
			if err != nil {
				_ = br.Close()
				return err
			}
			if rows.Next() {
				applied++
			}
			rows.Close()
			if err := rows.Err(); err != nil {
				_ = br.Close()
				return err
			}
		}
		if _, err := br.Exec(); err != nil {
			_ = br.Close()
			return err
		}
		return br.Close()
	})
	return applied, err
}

func (s *Service) applyMarketEvent(ctx context.Context, ev marketEvent, received time.Time, cursor int64) (bool, error) {
	applied := false
	err := s.inTx(ctx, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, "UPDATE operations.platform SET virtual_now = GREATEST(virtual_now, $1), market_cursor = $2", received, cursor); err != nil {
			return err
		}
		tag, err := tx.Exec(ctx, "INSERT INTO reference.market_events_seen (event_id) VALUES ($1) ON CONFLICT DO NOTHING", ev.EventID)
		if err != nil {
			return err
		}
		if tag.RowsAffected() == 0 {
			return nil // duplicate delivery: applied once only
		}
		applied = true
		if ev.Source.Broker == nil || ev.Payload.ListingID == "" {
			return nil
		}
		switch ev.EventType {
		case "quote.gap":
			_, err = tx.Exec(ctx, `INSERT INTO reference.quotes (listing_id, broker, received_at, event_id, gap) VALUES ($1,$2,$3,$4,true)
				ON CONFLICT (listing_id, broker) DO UPDATE SET gap = true, event_id = EXCLUDED.event_id`, ev.Payload.ListingID, *ev.Source.Broker, received, ev.EventID)
		case "quote.observed":
			var src *time.Time
			if ev.OccurredAt != nil {
				t, perr := time.Parse(time.RFC3339Nano, *ev.OccurredAt)
				if perr != nil {
					return perr
				}
				src = &t
			}
			_, err = tx.Exec(ctx, `INSERT INTO reference.quotes (listing_id, broker, bid_paise, ask_paise, bid_qty, ask_qty, last_paise, source_time, received_at, event_id, gap)
				VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,false)
				ON CONFLICT (listing_id, broker) DO UPDATE SET bid_paise=EXCLUDED.bid_paise, ask_paise=EXCLUDED.ask_paise, bid_qty=EXCLUDED.bid_qty,
					ask_qty=EXCLUDED.ask_qty, last_paise=EXCLUDED.last_paise, source_time=EXCLUDED.source_time, received_at=EXCLUDED.received_at,
					event_id=EXCLUDED.event_id, gap=false`,
				ev.Payload.ListingID, *ev.Source.Broker, optInt(ev.Payload.BidPaise), optInt(ev.Payload.AskPaise), optInt(ev.Payload.BidQty),
				optInt(ev.Payload.AskQty), optInt(ev.Payload.LastPaise), src, received, ev.EventID)
		}
		return err
	})
	return applied, err
}

// Quotes returns the read-model quotes for a listing (all sources).
func (s *Service) Quotes(ctx context.Context, q querier, listingID string) ([]Quote, error) {
	rows, err := q.Query(ctx, `SELECT listing_id, broker, bid_paise, ask_paise, bid_qty, ask_qty, last_paise, source_time, received_at, event_id, gap
		FROM reference.quotes WHERE listing_id = $1 ORDER BY broker`, listingID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Quote
	for rows.Next() {
		var x Quote
		if err := rows.Scan(&x.ListingID, &x.Broker, &x.BidPaise, &x.AskPaise, &x.BidQty, &x.AskQty, &x.LastPaise, &x.SourceTime, &x.ReceivedAt, &x.EventID, &x.Gap); err != nil {
			return nil, err
		}
		out = append(out, x)
	}
	return out, rows.Err()
}

// Snapshot builds a MarketSnapshot/v1 for a listing at the virtual clock.
// Missing sides stay null; nothing is carried forward or invented.
func (s *Service) Snapshot(ctx context.Context, q querier, listingID string, now time.Time) (map[string]any, []Quote, error) {
	quotes, err := s.Quotes(ctx, q, listingID)
	if err != nil {
		return nil, nil, err
	}
	rows := make([]any, 0, len(quotes))
	for _, x := range quotes {
		var st any
		if x.SourceTime != nil {
			st = utc(*x.SourceTime)
		}
		rows = append(rows, map[string]any{
			"source":    map[string]any{"component": cMarket, "broker": x.Broker, "native_schema": nil},
			"bid_paise": x.BidPaise, "ask_paise": x.AskPaise, "bid_qty": x.BidQty, "ask_qty": x.AskQty, "last_paise": x.LastPaise,
			"source_time": st, "received_at": utc(x.ReceivedAt), "exchange_sequence": nil, "age_ms": x.AgeMS(now),
			"quality": x.Quality(now, s.Sc.Policy.Risk.MaxQuoteAgeMS),
		})
	}
	doc := map[string]any{"schema_version": contracts.MarketSnapshot, "snapshot_id": "snap_pending", "mode": string(s.Mode),
		"listing_id": listingID, "as_of": utc(now), "quotes": rows, "data_rights": "synthetic", "source_checksum": nil}
	h, err := canon.HashValue(doc)
	if err != nil {
		return nil, nil, err
	}
	doc["snapshot_id"] = "snap_" + h[len("sha256:"):len("sha256:")+20]
	doc["source_checksum"] = h
	if err := contracts.ValidateValue(contracts.MarketSnapshot, doc); err != nil {
		return nil, nil, err
	}
	return doc, quotes, nil
}

// quoteFor returns the quote of one broker source for a listing.
func quoteFor(quotes []Quote, broker string) (Quote, bool) {
	for _, q := range quotes {
		if q.Broker == broker {
			return q, true
		}
	}
	return Quote{}, false
}

var errNoQuote = errors.New("no quote")
