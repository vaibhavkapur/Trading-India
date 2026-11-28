// Package feed decodes synthetic broker messages at their documented boundaries.
package feed

import (
	"encoding/binary"
	"encoding/json"
	"maps"
	"math"
	"slices"
	"strconv"
	"time"

	"trading-india/market-data-aggregator/internal/market"
)

func Decode(source string, data []byte) ([]market.Quote, error) {
	if len(data) == 0 || len(data) > 65536 {
		return nil, market.Invalid
	}
	switch source {
	case "zerodha":
		return kite(data)
	case "dhan":
		return dhan(data)
	case "groww":
		return groww(data)
	case "upstox":
		return upstox(data)
	default:
		return nil, market.Capability
	}
}
func stamp(ms int64) *time.Time {
	if ms == 0 {
		return nil
	}
	t := time.UnixMilli(ms).UTC()
	return &t
}
func floatPrice(n float64, bits int) (int64, error) {
	if math.IsInf(n, 0) || math.IsNaN(n) || n <= 0 {
		return 0, market.Invalid
	}
	return market.Decimal(strconv.FormatFloat(n, 'f', -1, bits), 2)
}
func dhan(data []byte) ([]market.Quote, error) {
	if len(data) < 8 || int(binary.LittleEndian.Uint16(data[1:])) != len(data) {
		return nil, market.Invalid
	}
	if data[0] != 2 {
		return nil, market.Capability
	}
	if len(data) != 16 {
		return nil, market.Invalid
	}
	exchange := map[byte]string{1: "NSE", 4: "BSE"}[data[3]]
	if exchange == "" {
		return nil, market.Capability
	}
	le := binary.LittleEndian
	price, err := floatPrice(float64(math.Float32frombits(le.Uint32(data[8:]))), 32)
	if err != nil {
		return nil, err
	}
	return []market.Quote{{Key: exchange + ":" + strconv.FormatUint(uint64(le.Uint32(data[4:])), 10), Product: "ticker", Last: price, Trade: stamp(1000 * int64(le.Uint32(data[12:])))}}, nil
}
func kite(data []byte) ([]market.Quote, error) {
	if len(data) == 1 {
		return nil, nil
	} // Kite's binary heartbeat.
	be := binary.BigEndian
	count := int(be.Uint16(data))
	data = data[2:]
	if count == 0 || count > len(data)/2 {
		return nil, market.Invalid
	}
	var quotes []market.Quote
	for range count {
		if len(data) < 2 {
			return nil, market.Invalid
		}
		n := int(be.Uint16(data))
		data = data[2:]
		if n > len(data) {
			return nil, market.Invalid
		}
		p := data[:n]
		data = data[n:]
		switch n {
		case 184:
		case 8, 28, 32, 44:
			return nil, market.Capability
		default:
			return nil, market.Invalid
		}
		q := market.Quote{Key: strconv.FormatUint(uint64(be.Uint32(p)), 10), Product: "full", Last: int64(int32(be.Uint32(p[4:]))), Trade: stamp(int64(be.Uint32(p[44:])) * 1000), Exchange: stamp(int64(be.Uint32(p[60:])) * 1000), Depth: &market.Depth{Bids: []market.Level{}, Asks: []market.Level{}}}
		if q.Last <= 0 {
			return nil, market.Invalid
		}
		for i := range 10 {
			block := p[64+i*12:]
			qty := int64(int32(be.Uint32(block)))
			price := int64(int32(be.Uint32(block[4:])))
			if qty == 0 && price == 0 {
				continue
			}
			if qty <= 0 || price <= 0 {
				return nil, market.Invalid
			}
			l := market.Level{Price: price, Quantity: qty}
			if i < 5 {
				q.Depth.Bids = append(q.Depth.Bids, l)
			} else {
				q.Depth.Asks = append(q.Depth.Asks, l)
			}
		}
		quotes = append(quotes, q)
	}
	if len(data) != 0 {
		return nil, market.Invalid
	}
	return quotes, nil
}

type growwTick struct {
	Price json.Number `json:"ltp"`
	Time  json.Number `json:"tsInMillis"`
}

func groww(data []byte) ([]market.Quote, error) {
	var msg struct {
		LTP map[string]map[string]map[string]growwTick `json:"ltp"`
	}
	if err := json.Unmarshal(data, &msg); err != nil {
		return nil, market.Invalid
	}
	if msg.LTP == nil {
		return nil, market.Capability
	}
	var quotes []market.Quote
	for _, exchange := range slices.Sorted(maps.Keys(msg.LTP)) {
		segments := msg.LTP[exchange]
		if exchange != "NSE" && exchange != "BSE" {
			return nil, market.Capability
		}
		for _, segment := range slices.Sorted(maps.Keys(segments)) {
			ticks := segments[segment]
			if segment != "CASH" {
				return nil, market.Capability
			}
			for _, token := range slices.Sorted(maps.Keys(ticks)) {
				t := ticks[token]
				p, err := market.Decimal(t.Price.String(), 2)
				if err != nil || p == 0 || token == "" {
					return nil, market.Invalid
				}
				var ts int64
				if t.Time != "" {
					ts, err = market.Decimal(t.Time.String(), 0)
					if err != nil || ts > 253402300799999 {
						return nil, market.Invalid
					}
				}
				quotes = append(quotes, market.Quote{Key: exchange + ":" + token, Product: "ltp", Last: p, Provider: stamp(ts)})
			}
		}
	}
	if len(quotes) == 0 {
		return nil, market.Invalid
	}

	return quotes, nil
}
func compareKeys(a, b market.Quote) int {
	if a.Key < b.Key {
		return -1
	}
	if a.Key > b.Key {
		return 1
	}
	return 0
}
