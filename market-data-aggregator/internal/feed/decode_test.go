package feed

import (
	"bytes"
	"encoding/binary"
	"testing"

	"trading-india/market-data-aggregator/fixtures"
	"trading-india/market-data-aggregator/internal/market"
)

func sample(t *testing.T, file string) []byte {
	t.Helper()
	b, err := fixtures.Files.ReadFile("v1/" + file)
	if err != nil {
		t.Fatal(err)
	}
	return b
}
func TestBrokerContracts(t *testing.T) {
	cases := []struct {
		source, file, key         string
		price                     int64
		exchange, provider, trade bool
	}{
		{"zerodha", "kite.bin", "768001", 12505, true, false, true}, {"groww", "groww.json", "NSE:3000", 12510, false, true, false}, {"upstox", "upstox.pb", "NSE_EQ|SYNTH0000001", 12515, false, true, true}, {"dhan", "dhan.bin", "BSE:8001", 12525, false, false, true},
	}
	for _, c := range cases {
		t.Run(c.source, func(t *testing.T) {
			qs, err := Decode(c.source, sample(t, c.file))
			if err != nil || len(qs) != 1 {
				t.Fatal(qs, err)
			}
			q := qs[0]
			if q.Key != c.key || q.Last != c.price || (q.Exchange != nil) != c.exchange || (q.Provider != nil) != c.provider || (q.Trade != nil) != c.trade {
				t.Fatal(q)
			}
			if c.source == "zerodha" {
				if len(q.Depth.Bids) != 1 || q.Depth.Bids[0] != (market.Level{Price: 12500, Quantity: 10}) || len(q.Depth.Asks) != 1 || q.Depth.Asks[0].Quantity != 20 {
					t.Fatal(q.Depth)
				}
			} else if q.Depth != nil {
				t.Fatal(q.Depth)
			}
		})
	}
}
func TestMalformedAndUnsupported(t *testing.T) {
	dhan := sample(t, "dhan.bin")
	dhan[0] = 8
	for _, c := range []struct {
		src  string
		data []byte
		want error
	}{
		{"dhan", dhan, market.Capability}, {"dhan", dhan[:10], market.Invalid}, {"zerodha", sample(t, "bad.bin"), market.Invalid}, {"zerodha", make([]byte, 65537), market.Invalid},
		{"groww", []byte(`{"ltp":{"NSE":{"FNO":{}}}}`), market.Capability}, {"groww", []byte(`{"ltp":{"NSE":{"CASH":{"x":{"ltp":1.234}}}}}`), market.Invalid},
		{"upstox", []byte{0x08, 2}, market.Capability}, {"upstox", []byte{0x12, 0xff}, market.Invalid}, {"upstox", []byte{0x09, 0}, market.Invalid}, {"other", []byte{0}, market.Capability},
	} {
		if qs, err := Decode(c.src, c.data); err != c.want || len(qs) != 0 {
			t.Fatalf("%s: %v %v", c.src, qs, err)
		}
	}
}
func TestKiteAtomicBatchAndHeartbeat(t *testing.T) {
	if q, err := Decode("zerodha", []byte{0}); err != nil || len(q) != 0 {
		t.Fatal(q, err)
	}
	p := sample(t, "kite.bin")
	b := append(bytes.Clone(p), p[2:]...)
	binary.BigEndian.PutUint16(b, 2)
	if qs, err := Decode("zerodha", b); err != nil || len(qs) != 2 {
		t.Fatal(qs, err)
	}
	if qs, err := Decode("zerodha", b[:len(b)-1]); err != market.Invalid || len(qs) != 0 {
		t.Fatal(qs, err)
	}
}
func TestAbsentGrowwClock(t *testing.T) {
	qs, err := Decode("groww", []byte(`{"ltp":{"BSE":{"CASH":{"7":{"ltp":123.70}}}}}`))
	if err != nil || qs[0].Provider != nil || qs[0].Last != 12370 {
		t.Fatal(qs, err)
	}
}
func FuzzDecode(f *testing.F) {
	f.Add([]byte{0, 1, 0})
	f.Add([]byte(`{"ltp":{}}`))
	f.Fuzz(func(t *testing.T, data []byte) {
		for src := range market.Profiles {
			_, _ = Decode(src, data)
		}
	})
}
