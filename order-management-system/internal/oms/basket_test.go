package oms

import (
	"reflect"
	"testing"
)

func checkBasket(t *testing.T, s *Store) {
	t.Helper()
	spec := *place("example").Order
	request := BasketRequest{Version: 1, ID: "spread", Legs: []Leg{{"first", spec}, {"second", spec}, {"off-tick", spec}}}
	request.Legs[2].Order.Price++
	b, e := s.SubmitBasket(ctx, request)
	if e != nil || len(b.Legs) != 3 || b.Legs[2].Error != Invalid {
		t.Fatal(b, e)
	}
	for i := 0; i < 2; i++ {
		if b.Legs[i].OrderID == "" {
			t.Fatal(b)
		}
	}
	duplicate, e := s.SubmitBasket(ctx, request)
	if e != nil || !reflect.DeepEqual(b, duplicate) {
		t.Fatal(duplicate, e)
	}
	first, second := b.Legs[0].OrderID, b.Legs[1].OrderID
	ingest(t, s, snapshot(first, 1, "COMPLETE", 20))
	ingest(t, s, snapshot(second, 1, "REJECTED", 0))
	a, e := s.Get(ctx, first)
	if e != nil || a.Confirmed != 20 {
		t.Fatal(a, e)
	}
	z, e := s.Get(ctx, second)
	if e != nil || z.Status != "REJECTED" {
		t.Fatal(z, e)
	}
	saved, e := s.Basket(ctx, b.ID)
	if e != nil || !reflect.DeepEqual(b, saved) {
		t.Fatal(saved, e)
	}
	request.Legs[0].Order.Price += 10
	if _, e = s.SubmitBasket(ctx, request); e != Conflict {
		t.Fatal(e)
	}
	request.Legs[0].ID = request.Legs[1].ID
	if _, e = s.SubmitBasket(ctx, request); e != Invalid {
		t.Fatal(e)
	}
}
func TestBasketIndependentExecution(t *testing.T) { s, _ := local(t); checkBasket(t, s) }
