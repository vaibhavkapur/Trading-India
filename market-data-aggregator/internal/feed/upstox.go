package feed

import (
	"encoding/binary"
	"math"
	"slices"
	"unicode/utf8"

	"trading-india/market-data-aggregator/internal/market"
)

// wireFields reads the four protobuf wire types used by FeedResponse v3.
// Only LTPC is negotiated. Unrecognized non-group fields can be skipped.
type field struct {
	number  int
	wire    byte
	integer uint64
	data    []byte
}

func wireFields(raw []byte) ([]field, error) {
	var out []field
	for len(raw) > 0 {
		tag, n := binary.Uvarint(raw)
		if n <= 0 || tag>>3 == 0 || tag>>3 > 536870911 {
			return nil, market.Invalid
		}
		raw = raw[n:]
		f := field{number: int(tag >> 3), wire: byte(tag & 7)}
		switch f.wire {
		case 0:
			f.integer, n = binary.Uvarint(raw)
			if n <= 0 {
				return nil, market.Invalid
			}
			raw = raw[n:]
		case 1, 5:
			width := 8
			if f.wire == 5 {
				width = 4
			}
			if len(raw) < width {
				return nil, market.Invalid
			}
			f.data = raw[:width]
			raw = raw[width:]
		case 2:
			size, n := binary.Uvarint(raw)
			if n <= 0 || size > uint64(len(raw)-n) {
				return nil, market.Invalid
			}
			raw = raw[n:]
			f.data = raw[:size]
			raw = raw[size:]
		default:
			return nil, market.Invalid
		}
		out = append(out, f)
	}
	return out, nil
}
func upstox(raw []byte) ([]market.Quote, error) {
	fields, err := wireFields(raw)
	if err != nil {
		return nil, err
	}
	var quotes []market.Quote
	var ms int64
	seen := map[string]bool{}
	for _, f := range fields {
		switch f.number {
		case 1:
			if f.wire != 0 {
				return nil, market.Invalid
			}
			if f.integer > 1 {
				return nil, market.Capability
			}
		case 2:
			if f.wire != 2 {
				return nil, market.Invalid
			}
			q, err := feedEntry(f.data)
			if err != nil {
				return nil, err
			}
			if seen[q.Key] {
				return nil, market.Invalid
			}
			seen[q.Key] = true
			quotes = append(quotes, q)
		case 3:
			if f.wire != 0 || f.integer > 253402300799999 {
				return nil, market.Invalid
			}
			ms = int64(f.integer)
		}
	}
	if len(quotes) == 0 {
		return nil, market.Invalid
	}
	for i := range quotes {
		quotes[i].Provider = stamp(ms)
	}
	slices.SortFunc(quotes, compareKeys)
	return quotes, nil
}
func feedEntry(raw []byte) (market.Quote, error) {
	var q market.Quote
	fields, err := wireFields(raw)
	if err != nil {
		return q, err
	}
	for _, f := range fields {
		switch f.number {
		case 1:
			if f.wire != 2 || !utf8.Valid(f.data) {
				return q, market.Invalid
			}
			q.Key = string(f.data)
		case 2:
			if f.wire != 2 {
				return q, market.Invalid
			}
			if err = ltpcFeed(f.data, &q); err != nil {
				return q, err
			}
		}
	}
	if q.Key == "" || q.Last <= 0 {
		return q, market.Invalid
	}
	q.Product = "ltpc"
	return q, nil
}
func ltpcFeed(raw []byte, q *market.Quote) error {
	fields, err := wireFields(raw)
	if err != nil {
		return err
	}
	for _, f := range fields {
		switch f.number {
		case 1:
			if f.wire != 2 {
				return market.Invalid
			}
			ticks, err := wireFields(f.data)
			if err != nil {
				return err
			}
			for _, t := range ticks {
				switch t.number {
				case 1:
					if t.wire != 1 {
						return market.Invalid
					}
					q.Last, err = floatPrice(math.Float64frombits(binary.LittleEndian.Uint64(t.data)), 64)
					if err != nil {
						return err
					}
				case 2:
					if t.wire != 0 || t.integer > 253402300799999 {
						return market.Invalid
					}
					q.Trade = stamp(int64(t.integer))
				}
			}
		case 2, 3:
			return market.Capability
		case 4:
			if f.wire != 0 {
				return market.Invalid
			}
			if f.integer != 0 {
				return market.Capability
			}
		}
	}
	return nil
}
