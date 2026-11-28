package fixture

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"

	"trading-india/smart-order-router/internal/domain"
)

type AccountsFile struct {
	SchemaVersion   string                  `json:"schema_version"`
	GeneratedAtUTC  string                  `json:"generated_at_utc"`
	Synthetic       bool                    `json:"synthetic"`
	EntityRateLimit *domain.EntityRateLimit `json:"entity_rate_limit"`
	Accounts        []domain.BrokerAccount  `json:"accounts"`
}

type HealthFile struct {
	SchemaVersion  string                `json:"schema_version"`
	GeneratedAtUTC string                `json:"generated_at_utc"`
	Synthetic      bool                  `json:"synthetic"`
	Brokers        []domain.BrokerHealth `json:"brokers"`
}

type FeesFile struct {
	SchemaVersion  string               `json:"schema_version"`
	GeneratedAtUTC string               `json:"generated_at_utc"`
	Synthetic      bool                 `json:"synthetic"`
	Schedules      []domain.FeeSchedule `json:"schedules"`
}

type QuotesFile struct {
	SchemaVersion  string               `json:"schema_version"`
	GeneratedAtUTC string               `json:"generated_at_utc"`
	Synthetic      bool                 `json:"synthetic"`
	Quotes         []domain.BrokerQuote `json:"quotes"`
}

type CorpusFile struct {
	SchemaVersion  string                `json:"schema_version"`
	Seed           int64                 `json:"seed"`
	GeneratedAtUTC string                `json:"generated_at_utc"`
	Synthetic      bool                  `json:"synthetic"`
	Description    string                `json:"description"`
	Orders         []domain.RouteRequest `json:"orders"`
}

// LoadSnapshot reads and validates all offline synthetic fixtures from dir.
func LoadSnapshot(dir string) (domain.RoutingSnapshot, error) {
	var acctFile AccountsFile
	if err := readJSON(filepath.Join(dir, "accounts.json"), &acctFile); err != nil {
		return domain.RoutingSnapshot{}, err
	}
	if acctFile.SchemaVersion != domain.AccountsSchemaVersionV1 {
		return domain.RoutingSnapshot{}, fmt.Errorf("accounts.json: unsupported schema_version %q", acctFile.SchemaVersion)
	}
	if !acctFile.Synthetic {
		return domain.RoutingSnapshot{}, fmt.Errorf("accounts.json: fixture must be explicitly marked synthetic=true")
	}

	var healthFile HealthFile
	if err := readJSON(filepath.Join(dir, "health.json"), &healthFile); err != nil {
		return domain.RoutingSnapshot{}, err
	}
	if healthFile.SchemaVersion != domain.HealthSchemaVersionV1 {
		return domain.RoutingSnapshot{}, fmt.Errorf("health.json: unsupported schema_version %q", healthFile.SchemaVersion)
	}

	var feesFile FeesFile
	if err := readJSON(filepath.Join(dir, "fees.json"), &feesFile); err != nil {
		return domain.RoutingSnapshot{}, err
	}
	if feesFile.SchemaVersion != domain.FeesSchemaVersionV1 {
		return domain.RoutingSnapshot{}, fmt.Errorf("fees.json: unsupported schema_version %q", feesFile.SchemaVersion)
	}

	var quotesFile QuotesFile
	if err := readJSON(filepath.Join(dir, "quotes.json"), &quotesFile); err != nil {
		return domain.RoutingSnapshot{}, err
	}
	if quotesFile.SchemaVersion != domain.QuotesSchemaVersionV1 {
		return domain.RoutingSnapshot{}, fmt.Errorf("quotes.json: unsupported schema_version %q", quotesFile.SchemaVersion)
	}

	return domain.RoutingSnapshot{
		EntityRateLimit: acctFile.EntityRateLimit,
		Accounts:        acctFile.Accounts,
		Health:          healthFile.Brokers,
		Quotes:          quotesFile.Quotes,
		FeeSchedules:    feesFile.Schedules,
	}, nil
}

// LoadCorpus reads the seeded synthetic order corpus for baseline replay.
func LoadCorpus(dir string) (CorpusFile, error) {
	var corpus CorpusFile
	if err := readJSON(filepath.Join(dir, "corpus.json"), &corpus); err != nil {
		return CorpusFile{}, err
	}
	if corpus.SchemaVersion != domain.CorpusSchemaVersionV1 {
		return CorpusFile{}, fmt.Errorf("corpus.json: unsupported schema_version %q", corpus.SchemaVersion)
	}
	if !corpus.Synthetic {
		return CorpusFile{}, fmt.Errorf("corpus.json: fixture must be marked synthetic=true")
	}
	return corpus, nil
}

func readJSON(path string, target any) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return fmt.Errorf("read %s: %w", path, err)
	}
	if err := json.Unmarshal(raw, target); err != nil {
		return fmt.Errorf("decode %s: %w", path, err)
	}
	return nil
}
