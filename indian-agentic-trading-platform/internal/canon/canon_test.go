package canon

import (
	"encoding/json"
	"errors"
	"os"
	"testing"
)

type vectors struct {
	Scheme  string `json:"scheme"`
	Valid   []struct{ Name, Input, Canonical string }
	Invalid []struct{ Name, Input string }
}

func TestVectors(t *testing.T) {
	raw, err := os.ReadFile("../../contracts/canon-vectors.json")
	if err != nil {
		t.Fatal(err)
	}
	var v vectors
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	if v.Scheme != Scheme {
		t.Fatalf("vector scheme %q != %q", v.Scheme, Scheme)
	}
	for _, c := range v.Valid {
		got, err := Bytes([]byte(c.Input))
		if err != nil || string(got) != c.Canonical {
			t.Errorf("%s: got %s, %v; want %s", c.Name, got, err, c.Canonical)
		}
		again, err := Bytes(got)
		if err != nil || string(again) != string(got) {
			t.Errorf("%s: not idempotent", c.Name)
		}
	}
	for _, c := range v.Invalid {
		if _, err := Bytes([]byte(c.Input)); !errors.Is(err, ErrNotCanonicalisable) {
			t.Errorf("%s: err = %v; want rejection", c.Name, err)
		}
	}
}

func TestHashStableAcrossKeyOrder(t *testing.T) {
	a, _ := Hash([]byte(`{"qty":10,"side":"BUY"}`))
	b, _ := Hash([]byte(`{ "side":"BUY", "qty":10 }`))
	if a != b || len(a) != len("sha256:")+64 {
		t.Fatalf("hashes differ or malformed: %s %s", a, b)
	}
	c, _ := Hash([]byte(`{"qty":11,"side":"BUY"}`))
	if a == c {
		t.Fatal("different terms produced the same hash")
	}
}

func TestMarshalRejectsFloats(t *testing.T) {
	if _, err := Marshal(map[string]any{"p": 1.5}); !errors.Is(err, ErrNotCanonicalisable) {
		t.Fatalf("float accepted: %v", err)
	}
}
