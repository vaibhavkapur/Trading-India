// Package contracts embeds the canonical, versioned JSON Schemas and validates
// documents against them. Unknown fields, wrong units and unknown schema
// versions are rejected explicitly; nothing is coerced.
package contracts

import (
	"bytes"
	"embed"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"sort"
	"strings"
	"sync"

	"github.com/santhosh-tekuri/jsonschema/v6"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

//go:embed schemas/*.json
var schemaFS embed.FS

const baseURL = "https://trading-india.invalid/contracts/"

// Canonical schema_version strings.
const (
	Event              = "platform.event/v1"
	AccountGrant       = "platform.account_grant/v1"
	InstrumentRef      = "platform.instrument_ref/v1"
	MarketSnapshot     = "platform.market_snapshot/v1"
	PortfolioSnapshot  = "platform.portfolio_snapshot/v1"
	ResearchArtifact   = "platform.research_artifact/v1"
	StrategyRun        = "platform.strategy_run/v1"
	TradeIntent        = "platform.trade_intent/v1"
	OrderProposal      = "platform.order_proposal/v1"
	ApprovalReceipt    = "platform.approval_receipt/v1"
	AuthorizedCommand  = "platform.authorized_command/v1"
	OrderEvent         = "platform.order_event/v1"
	Fill               = "platform.fill/v1"
	LedgerEntry        = "platform.ledger_entry/v1"
	ReconciliationCase = "platform.reconciliation_case/v1"
	ComponentLock      = "platform.component_lock/v1"
)

var (
	// ErrUnknownVersion is returned for a schema_version the platform does not define.
	ErrUnknownVersion = errors.New("contracts: unknown or missing schema_version")
	// ErrInvalid is returned when a document violates its schema.
	ErrInvalid = errors.New("contracts: document violates schema")
)

var (
	once     sync.Once
	compiled map[string]*jsonschema.Schema
	loadErr  error
)

func load() {
	compiled = map[string]*jsonschema.Schema{}
	c := jsonschema.NewCompiler()
	entries, err := fs.ReadDir(schemaFS, "schemas")
	if err != nil {
		loadErr = err
		return
	}
	var names []string
	for _, e := range entries {
		raw, err := schemaFS.ReadFile("schemas/" + e.Name())
		if err != nil {
			loadErr = err
			return
		}
		doc, err := jsonschema.UnmarshalJSON(bytes.NewReader(raw))
		if err != nil {
			loadErr = fmt.Errorf("%s: %w", e.Name(), err)
			return
		}
		if err := c.AddResource(baseURL+e.Name(), doc); err != nil {
			loadErr = fmt.Errorf("%s: %w", e.Name(), err)
			return
		}
		names = append(names, e.Name())
	}
	for _, n := range names {
		if n == "common.schema.json" {
			continue
		}
		s, err := c.Compile(baseURL + n)
		if err != nil {
			loadErr = fmt.Errorf("%s: %w", n, err)
			return
		}
		raw, _ := schemaFS.ReadFile("schemas/" + n)
		var head struct {
			Properties struct {
				SchemaVersion struct {
					Const string `json:"const"`
				} `json:"schema_version"`
			} `json:"properties"`
		}
		if err := json.Unmarshal(raw, &head); err != nil || head.Properties.SchemaVersion.Const == "" {
			loadErr = fmt.Errorf("%s: schema has no schema_version const", n)
			return
		}
		compiled[head.Properties.SchemaVersion.Const] = s
	}
}

// Versions lists every schema_version the platform defines.
func Versions() ([]string, error) {
	once.Do(load)
	if loadErr != nil {
		return nil, loadErr
	}
	out := make([]string, 0, len(compiled))
	for v := range compiled {
		out = append(out, v)
	}
	sort.Strings(out)
	return out, nil
}

// Validate checks a JSON document against the schema named by its own
// schema_version field.
func Validate(doc []byte) (string, error) {
	var head struct {
		SchemaVersion string `json:"schema_version"`
	}
	if err := json.Unmarshal(doc, &head); err != nil {
		return "", fmt.Errorf("%w: %v", ErrInvalid, err)
	}
	return head.SchemaVersion, ValidateAs(head.SchemaVersion, doc)
}

// ValidateAs checks a JSON document against a specific schema_version. A
// document whose own schema_version differs is rejected.
func ValidateAs(version string, doc []byte) error {
	once.Do(load)
	if loadErr != nil {
		return loadErr
	}
	s, ok := compiled[version]
	if !ok {
		return fmt.Errorf("%w: %q", ErrUnknownVersion, version)
	}
	// Every contract document must be canonicalisable: this rejects fractional
	// or exponent numbers (JSON Schema would accept 100.00 as an "integer"),
	// duplicate keys and trailing data before any schema rule is consulted.
	if _, err := canon.Bytes(doc); err != nil {
		return fmt.Errorf("%w: %v", ErrInvalid, err)
	}
	inst, err := jsonschema.UnmarshalJSON(bytes.NewReader(doc))
	if err != nil {
		return fmt.Errorf("%w: %v", ErrInvalid, err)
	}
	if err := s.Validate(inst); err != nil {
		return fmt.Errorf("%w (%s): %s", ErrInvalid, version, firstLines(err.Error(), 6))
	}
	return nil
}

// ValidateValue marshals v and validates it as version.
func ValidateValue(version string, v any) error {
	raw, err := json.Marshal(v)
	if err != nil {
		return fmt.Errorf("%w: %v", ErrInvalid, err)
	}
	return ValidateAs(version, raw)
}

func firstLines(s string, n int) string {
	lines := strings.Split(s, "\n")
	if len(lines) > n {
		lines = append(lines[:n], "...")
	}
	return strings.Join(lines, "\n")
}
