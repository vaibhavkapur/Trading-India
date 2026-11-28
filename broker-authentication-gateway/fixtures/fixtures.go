// Package fixtures embeds the synthetic broker data used by the offline
// fixture broker, the demo and the tests. Everything in it is generated; none
// of it came from a broker, an account or a licensed feed.
package fixtures

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"time"
)

//go:embed brokers.json
var brokersJSON []byte

// App is a fixture API app.
type App struct {
	ClientID       string `json:"client_id"`
	ClientSecret   string `json:"client_secret"`
	BrokerClientID string `json:"broker_client_id,omitempty"`
}

// Broker is one synthetic broker account.
type Broker struct {
	App         App            `json:"app"`
	UserID      string         `json:"user_id"`
	Profile     map[string]any `json:"profile,omitempty"`
	StaticIP    map[string]any `json:"static_ip,omitempty"`
	KeyApproved bool           `json:"key_approved,omitempty"`
}

// Brokers is the fixture file.
type Brokers struct {
	SchemaVersion string            `json:"schema_version"`
	Synthetic     bool              `json:"synthetic"`
	Note          string            `json:"note"`
	Seed          string            `json:"seed"`
	ClockStart    time.Time         `json:"clock_start"`
	Brokers       map[string]Broker `json:"brokers"`
}

// Load parses the embedded fixture file and refuses anything not marked
// synthetic.
func Load() (Brokers, error) {
	var b Brokers
	if err := json.Unmarshal(brokersJSON, &b); err != nil {
		return Brokers{}, fmt.Errorf("fixtures: brokers.json is invalid: %w", err)
	}
	if b.SchemaVersion != "bag.fixture_brokers/v1" || !b.Synthetic {
		return Brokers{}, fmt.Errorf("fixtures: brokers.json must be schema bag.fixture_brokers/v1 and marked synthetic")
	}
	return b, nil
}
