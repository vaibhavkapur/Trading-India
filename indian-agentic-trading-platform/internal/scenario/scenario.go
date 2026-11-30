// Package scenario loads the shared synthetic scenario and verifies it against its manifest.
package scenario

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

// Manifest is manifest.json.
type Manifest struct {
	SchemaVersion string `json:"schema_version"`
	ScenarioID    string `json:"scenario_id"`
	Mode          string `json:"mode"`
	DataRights    string `json:"data_rights"`
	Seed          int64  `json:"seed"`
	MarketDate    string `json:"market_date"`
	VirtualClock  struct {
		Start        time.Time `json:"start"`
		SessionOpen  time.Time `json:"session_open"`
		SessionClose time.Time `json:"session_close"`
	} `json:"virtual_clock"`
	Revisions struct {
		Calendar   string `json:"calendar"`
		Risk       string `json:"risk"`
		Fees       string `json:"fees"`
		RateLimits string `json:"rate_limits"`
	} `json:"revisions"`
	Files []struct {
		Path      string `json:"path"`
		SHA256    string `json:"sha256"`
		Bytes     int64  `json:"bytes"`
		Committed bool   `json:"committed"`
	} `json:"files"`
	ManifestHash string `json:"manifest_hash"`
}

// Holding is an opening holding.
type Holding struct {
	ListingID   string `json:"listing_id"`
	ISIN        string `json:"isin"`
	Quantity    int64  `json:"quantity"`
	Free        int64  `json:"free_quantity"`
	Pledged     int64  `json:"pledged_quantity"`
	AvgCost     *int64 `json:"avg_cost_paise"`
	CostBasisOK bool   `json:"cost_basis_available"`
}

// Account is a scenario account.
type Account struct {
	AccountRef       string    `json:"account_ref"`
	Broker           string    `json:"broker"`
	Alias            string    `json:"alias"`
	WorkspaceID      string    `json:"workspace_id"`
	OpeningCashPaise int64     `json:"opening_cash_paise"`
	PaperExecution   bool      `json:"paper_execution"`
	Holdings         []Holding `json:"holdings"`
	PositionsOK      bool      `json:"positions_available"`
}

// Grant is AccountGrant/v1.
type Grant struct {
	SchemaVersion string     `json:"schema_version"`
	GrantID       string     `json:"grant_id"`
	GrantVersion  int        `json:"grant_version"`
	WorkspaceID   string     `json:"workspace_id"`
	OwnerID       string     `json:"owner_id"`
	Mode          string     `json:"mode"`
	Broker        string     `json:"broker"`
	AccountRef    string     `json:"account_ref"`
	AccountAlias  string     `json:"account_alias"`
	Capabilities  []string   `json:"capabilities"`
	IssuedAt      time.Time  `json:"issued_at"`
	ExpiresAt     time.Time  `json:"expires_at"`
	RevokedAt     *time.Time `json:"revoked_at"`
}

// Accounts is accounts.json.
type Accounts struct {
	Workspaces []struct {
		WorkspaceID string `json:"workspace_id"`
		Name        string `json:"name"`
	} `json:"workspaces"`
	Users []struct {
		UserID      string   `json:"user_id"`
		WorkspaceID string   `json:"workspace_id"`
		DisplayName string   `json:"display_name"`
		Roles       []string `json:"roles"`
	} `json:"users"`
	Accounts []Account `json:"accounts"`
	Grants   []Grant   `json:"grants"`
}

// Risk is the fixture risk policy.
type Risk struct {
	Revision                   string   `json:"revision"`
	MaxOrderNotionalPaise      int64    `json:"max_order_notional_paise"`
	MaxAccountGrossExposure    int64    `json:"max_account_gross_exposure_paise"`
	MaxDailyTurnoverPaise      int64    `json:"max_daily_turnover_paise"`
	MaxSingleNameConcentration int64    `json:"max_single_name_concentration_bps"`
	MaxQuoteAgeMS              int64    `json:"max_quote_age_ms"`
	MaxOpenOrdersPerAccount    int64    `json:"max_open_orders_per_account"`
	MaxOrderQuantity           int64    `json:"max_order_quantity"`
	AllowedOrderTypes          []string `json:"allowed_order_types"`
	AllowedProducts            []string `json:"allowed_products"`
	AllowedTIF                 []string `json:"allowed_tif"`
	ShortSelling               bool     `json:"short_selling"`
	Leverage                   bool     `json:"leverage"`
	LimitPriceBandBps          int64    `json:"limit_price_band_bps"`
	ProposalTTLSeconds         int64    `json:"proposal_ttl_seconds"`
	FeeCeilingBufferBps        int64    `json:"fee_ceiling_buffer_bps"`
}

// RateLimits are the fixture order-rate windows.
type RateLimits struct {
	Revision        string `json:"revision"`
	OrdersPerSecond int64  `json:"orders_per_second_per_account"`
	OrdersPerMinute int64  `json:"orders_per_minute_per_account"`
}

// Policy is policy.json.
type Policy struct {
	Risk       Risk       `json:"risk"`
	RateLimits RateLimits `json:"rate_limits"`
	Fees       struct {
		Revision string `json:"revision"`
	} `json:"fees"`
	Compliance struct {
		PolicyID string `json:"policy_id"`
	} `json:"compliance"`
}

// Security is one entry of instruments.json securities.
type Security struct {
	Symbol           string `json:"symbol"`
	ISIN             string `json:"isin"`
	Name             string `json:"name"`
	Sector           string `json:"sector"`
	ExecutionCatalog bool   `json:"execution_catalog"`
}

// Scenario is the loaded scenario.
type Scenario struct {
	Dir        string
	Manifest   Manifest
	Accounts   Accounts
	Policy     Policy
	Securities []Security
}

// Load reads and verifies a scenario directory. Every committed file must
// match the manifest hash, and the manifest must match its own hash.
func Load(root, id string) (*Scenario, error) {
	dir := filepath.Join(root, "fixtures", "scenarios", id)
	s := &Scenario{Dir: dir}
	raw, err := os.ReadFile(filepath.Join(dir, "manifest.json"))
	if err != nil {
		return nil, err
	}
	if err := json.Unmarshal(raw, &s.Manifest); err != nil {
		return nil, err
	}
	var generic map[string]any
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	if err := dec.Decode(&generic); err != nil {
		return nil, err
	}
	stated, _ := generic["manifest_hash"].(string)
	delete(generic, "manifest_hash")
	got, err := canon.HashValue(generic)
	if err != nil {
		return nil, err
	}
	if got != stated || stated == "" {
		return nil, fmt.Errorf("scenario %s: manifest hash mismatch (stated %s, computed %s)", id, stated, got)
	}
	if s.Manifest.Mode != "fixture" || s.Manifest.DataRights != "synthetic" {
		return nil, fmt.Errorf("scenario %s: only synthetic fixture scenarios are loadable", id)
	}
	for _, f := range s.Manifest.Files {
		b, err := os.ReadFile(filepath.Join(dir, f.Path))
		if err != nil {
			if !f.Committed && os.IsNotExist(err) {
				continue // large generated research files are produced by `make setup`
			}
			return nil, err
		}
		sum := sha256.Sum256(b)
		if hex.EncodeToString(sum[:]) != f.SHA256 {
			return nil, fmt.Errorf("scenario %s: %s does not match its manifest hash", id, f.Path)
		}
	}
	for name, dst := range map[string]any{"accounts.json": &s.Accounts, "policy.json": &s.Policy} {
		if err := readJSON(filepath.Join(dir, name), dst); err != nil {
			return nil, err
		}
	}
	var inst struct {
		Securities []Security `json:"securities"`
	}
	if err := readJSON(filepath.Join(dir, "instruments.json"), &inst); err != nil {
		return nil, err
	}
	s.Securities = inst.Securities
	return s, nil
}

// Security looks a security up by ISIN.
func (s *Scenario) Security(isin string) (Security, bool) {
	for _, sec := range s.Securities {
		if sec.ISIN == isin {
			return sec, true
		}
	}
	return Security{}, false
}

func readJSON(path string, dst any) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	return json.Unmarshal(raw, dst)
}
