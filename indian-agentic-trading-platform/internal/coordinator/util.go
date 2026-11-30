package coordinator

import (
	"bytes"
	"encoding/json"

	"github.com/jackc/pgx/v5/pgconn"
)

type pgconnCommandTag = pgconn.CommandTag

func bytesReader(b []byte) *bytes.Reader { return bytes.NewReader(b) }

// toMap converts any JSON-encodable value into a generic map with exact numbers.
func toMap(v any) (map[string]any, error) {
	raw, err := json.Marshal(v)
	if err != nil {
		return nil, err
	}
	var m map[string]any
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	return m, dec.Decode(&m)
}

func num(n json.Number) int64 {
	v, _ := n.Int64()
	return v
}
