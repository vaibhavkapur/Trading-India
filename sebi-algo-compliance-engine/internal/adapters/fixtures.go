// Package adapters provides versioned fixture providers for prerequisite
// services (Broker Authentication Gateway and NSE-BSE Instrument Master Service).
// All fixture providers are completely offline and replaceable via interfaces.
package adapters

import (
	"context"
	"encoding/json"
	"os"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
)

// AuthProvider resolves authentication metadata for an account_ref_id.
type AuthProvider interface {
	LookupAuth(ctx context.Context, accountRefID string) (*domain.AuthContext, error)
}

// InstrumentProvider resolves instrument metadata for an instrument_id.
type InstrumentProvider interface {
	LookupInstrument(ctx context.Context, instrumentID string) (*domain.InstrumentSpec, error)
}

// FixtureAuthProvider serves synthetic BAG-compatible AuthContext records offline.
type FixtureAuthProvider struct {
	byAccount map[string]domain.AuthContext
}

// LoadFixtureAuth loads synthetic auth sessions from a JSON file.
func LoadFixtureAuth(path string) (*FixtureAuthProvider, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, domain.WrapError(domain.CodeSourceUnavailable, err, "read auth fixtures %s", path)
	}
	var items []domain.AuthContext
	if err := json.Unmarshal(raw, &items); err != nil {
		return nil, domain.WrapError(domain.CodeInvalidInput, err, "decode auth fixtures %s", path)
	}
	idx := make(map[string]domain.AuthContext, len(items))
	for _, it := range items {
		if it.SchemaVersion != domain.SchemaAuthFixture {
			return nil, domain.FieldError(domain.CodeInvalidInput, "schema_version", "unsupported auth fixture schema %q", it.SchemaVersion)
		}
		idx[it.AccountRefID] = it
	}
	return &FixtureAuthProvider{byAccount: idx}, nil
}

func (p *FixtureAuthProvider) LookupAuth(_ context.Context, accountRefID string) (*domain.AuthContext, error) {
	it, ok := p.byAccount[accountRefID]
	if !ok {
		return nil, domain.NewError(domain.CodeAuthInvalid, "no auth session found for account_ref_id")
	}
	cp := it
	return &cp, nil
}

// FixtureInstrumentProvider serves synthetic IMS-compatible InstrumentSpec records offline.
type FixtureInstrumentProvider struct {
	byID map[string]domain.InstrumentSpec
}

// LoadFixtureInstruments loads synthetic instrument master specs from a JSON file.
func LoadFixtureInstruments(path string) (*FixtureInstrumentProvider, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, domain.WrapError(domain.CodeSourceUnavailable, err, "read instrument fixtures %s", path)
	}
	var items []domain.InstrumentSpec
	if err := json.Unmarshal(raw, &items); err != nil {
		return nil, domain.WrapError(domain.CodeInvalidInput, err, "decode instrument fixtures %s", path)
	}
	idx := make(map[string]domain.InstrumentSpec, len(items))
	for _, it := range items {
		if it.SchemaVersion != domain.SchemaInstrumentFixture {
			return nil, domain.FieldError(domain.CodeInvalidInput, "schema_version", "unsupported instrument fixture schema %q", it.SchemaVersion)
		}
		idx[it.InstrumentID] = it
	}
	return &FixtureInstrumentProvider{byID: idx}, nil
}

func (p *FixtureInstrumentProvider) LookupInstrument(_ context.Context, instrumentID string) (*domain.InstrumentSpec, error) {
	it, ok := p.byID[instrumentID]
	if !ok {
		return nil, domain.NewError(domain.CodeSourceUnavailable, "instrument_id %q not found in instrument master", instrumentID)
	}
	cp := it
	return &cp, nil
}
