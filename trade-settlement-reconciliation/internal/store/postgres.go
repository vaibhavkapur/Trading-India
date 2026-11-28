package store

import (
	"context"
	"encoding/json"
	"fmt"
	"os/exec"
	"strings"

	"trading-india/trade-settlement-reconciliation/internal/domain"
)

// PostgresStore persists normalized ledger records and immutable evidence in PostgreSQL
// using the operator's psql client and libpq environment variables (PGSERVICE/PGHOST/etc.)
// so credentials never appear on command-line arguments.
type PostgresStore struct {
	PSQLBin string
}

// NewPostgresStore creates a PostgresStore using psqlBin (default "psql").
func NewPostgresStore(psqlBin string) *PostgresStore {
	if strings.TrimSpace(psqlBin) == "" {
		psqlBin = "psql"
	}
	return &PostgresStore{PSQLBin: psqlBin}
}

func (p *PostgresStore) execSQL(ctx context.Context, query string) (string, error) {
	cmd := exec.CommandContext(ctx, p.PSQLBin, "-X", "-qAt", "--no-password", "-v", "ON_ERROR_STOP=1")
	cmd.Stdin = strings.NewReader(query)
	out, err := cmd.CombinedOutput()
	if err != nil {
		msg := strings.TrimSpace(string(out))
		if strings.Contains(msg, "IMMUTABLE_RECORD") {
			return "", domain.NewError(domain.ErrImmutableRecord, msg)
		}
		return "", domain.NewError(domain.ErrSourceUnavailable, "PostgreSQL operation failed; verify connection, schema, and permissions")
	}
	return strings.TrimSpace(string(out)), nil
}

func sqlLit(s string) string {
	return "'" + strings.ReplaceAll(s, "'", "''") + "'"
}

func (p *PostgresStore) ApplyMigration(ctx context.Context, migrationSQL string) error {
	_, err := p.execSQL(ctx, migrationSQL)
	return err
}

func (p *PostgresStore) checkDuplicateSource(ctx context.Context, sha string) (*domain.SourceArtifact, error) {
	q := fmt.Sprintf("SELECT payload_json::text FROM source_artifacts WHERE content_sha256 = %s LIMIT 1;", sqlLit(sha))
	out, err := p.execSQL(ctx, q)
	if err != nil {
		return nil, err
	}
	if out == "" {
		return nil, nil
	}
	var art domain.SourceArtifact
	if err := json.Unmarshal([]byte(out), &art); err != nil {
		return nil, domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	return &art, nil
}

func (p *PostgresStore) IngestTrades(ctx context.Context, artifact domain.SourceArtifact, trades []domain.TradeRecord) (IngestResult, error) {
	if existing, err := p.checkDuplicateSource(ctx, artifact.ContentSHA256); err != nil {
		return IngestResult{}, err
	} else if existing != nil {
		return IngestResult{Duplicate: true, Artifact: *existing, RecordsDuplicate: len(trades)}, nil
	}

	var sb strings.Builder
	sb.WriteString("BEGIN;\n")
	artJSON, _ := json.Marshal(artifact)
	fmt.Fprintf(&sb,
		"INSERT INTO source_artifacts (source_id, schema_version, source_type, broker, file_name, content_sha256, record_count, effective_date, observation_time_utc, first_ingested_utc, execution_mode, payload_json) VALUES (%s,%s,%s,%s,%s,%s,%d,%s,%s,%s,%s,%s::jsonb);\n",
		sqlLit(artifact.SourceID), sqlLit(artifact.SchemaVersion), sqlLit(string(artifact.SourceType)), sqlLit(artifact.Broker),
		sqlLit(artifact.FileName), sqlLit(artifact.ContentSHA256), artifact.RecordCount, sqlLit(artifact.EffectiveDate),
		sqlLit(artifact.ObservationTime.UTC().Format("2006-01-02T15:04:05.999999Z")),
		sqlLit(artifact.FirstIngestedTime.UTC().Format("2006-01-02T15:04:05.999999Z")),
		sqlLit(string(artifact.ExecutionMode)), sqlLit(string(artJSON)),
	)
	for _, t := range trades {
		tj, _ := json.Marshal(t)
		charges := "NULL"
		if t.TotalCharges.Set {
			charges = t.TotalCharges.Value.String()
		}
		fmt.Fprintf(&sb,
			"INSERT INTO trade_records (trade_id, schema_version, broker, exchange, segment, symbol, isin, side, quantity, instrument_unit, currency, price, gross_amount, total_charges, trade_date, source_hash, ingestion_time_utc, payload_json) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%d,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb);\n",
			sqlLit(t.TradeID), sqlLit(t.SchemaVersion), sqlLit(t.Broker), sqlLit(string(t.Exchange)), sqlLit(string(t.Segment)),
			sqlLit(t.Symbol), sqlLit(t.ISIN), sqlLit(string(t.Side)), t.Quantity, sqlLit(string(t.InstrumentUnit)),
			sqlLit(t.Currency), t.Price.String(), t.GrossAmount.String(), charges, sqlLit(t.TradeDate), sqlLit(t.SourceHash),
			sqlLit(t.IngestionTime.UTC().Format("2006-01-02T15:04:05.999999Z")), sqlLit(string(tj)),
		)
	}
	sb.WriteString("COMMIT;\n")
	if _, err := p.execSQL(ctx, sb.String()); err != nil {
		return IngestResult{}, err
	}
	return IngestResult{Duplicate: false, Artifact: artifact, RecordsPersisted: len(trades)}, nil
}

func (p *PostgresStore) IngestContractNotes(ctx context.Context, artifact domain.SourceArtifact, lines []domain.ContractNoteLine) (IngestResult, error) {
	if existing, err := p.checkDuplicateSource(ctx, artifact.ContentSHA256); err != nil {
		return IngestResult{}, err
	} else if existing != nil {
		return IngestResult{Duplicate: true, Artifact: *existing, RecordsDuplicate: len(lines)}, nil
	}

	var sb strings.Builder
	sb.WriteString("BEGIN;\n")
	artJSON, _ := json.Marshal(artifact)
	fmt.Fprintf(&sb,
		"INSERT INTO source_artifacts (source_id, schema_version, source_type, broker, file_name, content_sha256, record_count, effective_date, observation_time_utc, first_ingested_utc, execution_mode, payload_json) VALUES (%s,%s,%s,%s,%s,%s,%d,%s,%s,%s,%s,%s::jsonb);\n",
		sqlLit(artifact.SourceID), sqlLit(artifact.SchemaVersion), sqlLit(string(artifact.SourceType)), sqlLit(artifact.Broker),
		sqlLit(artifact.FileName), sqlLit(artifact.ContentSHA256), artifact.RecordCount, sqlLit(artifact.EffectiveDate),
		sqlLit(artifact.ObservationTime.UTC().Format("2006-01-02T15:04:05.999999Z")),
		sqlLit(artifact.FirstIngestedTime.UTC().Format("2006-01-02T15:04:05.999999Z")),
		sqlLit(string(artifact.ExecutionMode)), sqlLit(string(artJSON)),
	)
	for _, l := range lines {
		lj, _ := json.Marshal(l)
		charges := "NULL"
		if l.TotalCharges.Set {
			charges = l.TotalCharges.Value.String()
		}
		netAmt := "NULL"
		if l.NetAmount.Set {
			netAmt = l.NetAmount.Value.String()
		}
		settleDate := "NULL"
		if l.SettlementDate != "" {
			settleDate = sqlLit(l.SettlementDate)
		}
		fmt.Fprintf(&sb,
			"INSERT INTO contract_note_lines (line_id, schema_version, contract_note_no, line_no, broker, exchange, segment, symbol, isin, side, quantity, currency, price, gross_amount, total_charges, net_amount, trade_date, settlement_date, source_hash, ingestion_time_utc, payload_json) VALUES (%s,%s,%s,%d,%s,%s,%s,%s,%s,%s,%d,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb);\n",
			sqlLit(l.LineID), sqlLit(l.SchemaVersion), sqlLit(l.ContractNoteNo), l.LineNo, sqlLit(l.Broker), sqlLit(string(l.Exchange)),
			sqlLit(string(l.Segment)), sqlLit(l.Symbol), sqlLit(l.ISIN), sqlLit(string(l.Side)), l.Quantity, sqlLit(l.Currency),
			l.Price.String(), l.GrossAmount.String(), charges, netAmt, sqlLit(l.TradeDate), settleDate, sqlLit(l.SourceHash),
			sqlLit(l.IngestionTime.UTC().Format("2006-01-02T15:04:05.999999Z")), sqlLit(string(lj)),
		)
	}
	sb.WriteString("COMMIT;\n")
	if _, err := p.execSQL(ctx, sb.String()); err != nil {
		return IngestResult{}, err
	}
	return IngestResult{Duplicate: false, Artifact: artifact, RecordsPersisted: len(lines)}, nil
}

func (p *PostgresStore) IngestCashLedger(ctx context.Context, artifact domain.SourceArtifact, entries []domain.CashLedgerEntry) (IngestResult, error) {
	if existing, err := p.checkDuplicateSource(ctx, artifact.ContentSHA256); err != nil {
		return IngestResult{}, err
	} else if existing != nil {
		return IngestResult{Duplicate: true, Artifact: *existing, RecordsDuplicate: len(entries)}, nil
	}

	var sb strings.Builder
	sb.WriteString("BEGIN;\n")
	artJSON, _ := json.Marshal(artifact)
	fmt.Fprintf(&sb,
		"INSERT INTO source_artifacts (source_id, schema_version, source_type, broker, file_name, content_sha256, record_count, effective_date, observation_time_utc, first_ingested_utc, execution_mode, payload_json) VALUES (%s,%s,%s,%s,%s,%s,%d,%s,%s,%s,%s,%s::jsonb);\n",
		sqlLit(artifact.SourceID), sqlLit(artifact.SchemaVersion), sqlLit(string(artifact.SourceType)), sqlLit(artifact.Broker),
		sqlLit(artifact.FileName), sqlLit(artifact.ContentSHA256), artifact.RecordCount, sqlLit(artifact.EffectiveDate),
		sqlLit(artifact.ObservationTime.UTC().Format("2006-01-02T15:04:05.999999Z")),
		sqlLit(artifact.FirstIngestedTime.UTC().Format("2006-01-02T15:04:05.999999Z")),
		sqlLit(string(artifact.ExecutionMode)), sqlLit(string(artJSON)),
	)
	for _, e := range entries {
		ej, _ := json.Marshal(e)
		debit := "NULL"
		if e.Debit.Set {
			debit = e.Debit.Value.String()
		}
		credit := "NULL"
		if e.Credit.Set {
			credit = e.Credit.Value.String()
		}
		running := "NULL"
		if e.RunningBalance.Set {
			running = e.RunningBalance.Value.String()
		}
		fmt.Fprintf(&sb,
			"INSERT INTO cash_ledger_entries (entry_id, schema_version, broker, posting_date, value_date, category, currency, debit, credit, signed_amount, running_balance, reference_id, source_hash, ingestion_time_utc, payload_json) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb);\n",
			sqlLit(e.EntryID), sqlLit(e.SchemaVersion), sqlLit(e.Broker), sqlLit(e.PostingDate), sqlLit(e.ValueDate),
			sqlLit(string(e.Category)), sqlLit(e.Currency), debit, credit, e.SignedAmount.String(), running,
			sqlLit(e.ReferenceID), sqlLit(e.SourceHash),
			sqlLit(e.IngestionTime.UTC().Format("2006-01-02T15:04:05.999999Z")), sqlLit(string(ej)),
		)
	}
	sb.WriteString("COMMIT;\n")
	if _, err := p.execSQL(ctx, sb.String()); err != nil {
		return IngestResult{}, err
	}
	return IngestResult{Duplicate: false, Artifact: artifact, RecordsPersisted: len(entries)}, nil
}

func (p *PostgresStore) OverwriteTrade(_ context.Context, trade domain.TradeRecord) error {
	return domain.NewError(domain.ErrImmutableRecord,
		fmt.Sprintf("cannot overwrite historical trade %q: PostgreSQL schema enforces BEFORE UPDATE OR DELETE immutability", trade.TradeID))
}

func (p *PostgresStore) ListSources(ctx context.Context) ([]domain.SourceArtifact, error) {
	out, err := p.execSQL(ctx, "SELECT COALESCE(json_agg(payload_json ORDER BY source_id), '[]'::json)::text FROM source_artifacts;")
	if err != nil {
		return nil, err
	}
	var res []domain.SourceArtifact
	return res, json.Unmarshal([]byte(out), &res)
}

func (p *PostgresStore) ListTrades(ctx context.Context) ([]domain.TradeRecord, error) {
	out, err := p.execSQL(ctx, "SELECT COALESCE(json_agg(payload_json ORDER BY trade_id), '[]'::json)::text FROM trade_records;")
	if err != nil {
		return nil, err
	}
	var res []domain.TradeRecord
	return res, json.Unmarshal([]byte(out), &res)
}

func (p *PostgresStore) ListContractNotes(ctx context.Context) ([]domain.ContractNoteLine, error) {
	out, err := p.execSQL(ctx, "SELECT COALESCE(json_agg(payload_json ORDER BY line_id), '[]'::json)::text FROM contract_note_lines;")
	if err != nil {
		return nil, err
	}
	var res []domain.ContractNoteLine
	return res, json.Unmarshal([]byte(out), &res)
}

func (p *PostgresStore) ListCashLedger(ctx context.Context) ([]domain.CashLedgerEntry, error) {
	out, err := p.execSQL(ctx, "SELECT COALESCE(json_agg(payload_json ORDER BY entry_id), '[]'::json)::text FROM cash_ledger_entries;")
	if err != nil {
		return nil, err
	}
	var res []domain.CashLedgerEntry
	return res, json.Unmarshal([]byte(out), &res)
}

func (p *PostgresStore) SaveRun(ctx context.Context, run domain.ReconciliationRun) error {
	rj, _ := json.Marshal(run)
	q := fmt.Sprintf(
		"INSERT INTO reconciliation_runs (run_id, schema_version, correlation_id, execution_mode, as_of_date, calendar_version, total_breaks, completed_at_utc, payload_json) VALUES (%s,%s,%s,%s,%s,%s,%d,%s,%s::jsonb) ON CONFLICT (run_id) DO NOTHING;",
		sqlLit(run.RunID), sqlLit(run.SchemaVersion), sqlLit(run.CorrelationID), sqlLit(string(run.ExecutionMode)),
		sqlLit(run.AsOfDate), sqlLit(run.CalendarVersion), run.TotalBreaks,
		sqlLit(run.CompletedAtUTC.UTC().Format("2006-01-02T15:04:05.999999Z")), sqlLit(string(rj)),
	)
	_, err := p.execSQL(ctx, q)
	return err
}

func (p *PostgresStore) ListRuns(ctx context.Context) ([]domain.ReconciliationRun, error) {
	out, err := p.execSQL(ctx, "SELECT COALESCE(json_agg(payload_json ORDER BY completed_at_utc), '[]'::json)::text FROM reconciliation_runs;")
	if err != nil {
		return nil, err
	}
	var res []domain.ReconciliationRun
	return res, json.Unmarshal([]byte(out), &res)
}

func (p *PostgresStore) LatestRun(ctx context.Context) (*domain.ReconciliationRun, error) {
	out, err := p.execSQL(ctx, "SELECT payload_json::text FROM reconciliation_runs ORDER BY completed_at_utc DESC LIMIT 1;")
	if err != nil {
		return nil, err
	}
	if out == "" {
		return nil, nil
	}
	var r domain.ReconciliationRun
	if err := json.Unmarshal([]byte(out), &r); err != nil {
		return nil, err
	}
	return &r, nil
}

func (p *PostgresStore) AppendEvidence(ctx context.Context, ev domain.ReviewEvidence) error {
	ej, _ := json.Marshal(ev)
	q := fmt.Sprintf(
		"INSERT INTO review_evidence (evidence_id, schema_version, break_id, sequence_no, reviewer, action, note, document_hash, previous_hash, entry_hash, recorded_at_utc, payload_json) VALUES (%s,%s,%s,%d,%s,%s,%s,%s,%s,%s,%s,%s::jsonb);",
		sqlLit(ev.EvidenceID), sqlLit(ev.SchemaVersion), sqlLit(ev.BreakID), ev.SequenceNo,
		sqlLit(ev.Reviewer), sqlLit(string(ev.Action)), sqlLit(ev.Note), sqlLit(ev.DocumentHash),
		sqlLit(ev.PreviousEvidenceHash), sqlLit(ev.EntryHash),
		sqlLit(ev.RecordedAtUTC.UTC().Format("2006-01-02T15:04:05.999999Z")), sqlLit(string(ej)),
	)
	_, err := p.execSQL(ctx, q)
	return err
}

func (p *PostgresStore) ListEvidence(ctx context.Context, breakID string) ([]domain.ReviewEvidence, error) {
	q := fmt.Sprintf("SELECT COALESCE(json_agg(payload_json ORDER BY sequence_no), '[]'::json)::text FROM review_evidence WHERE break_id = %s;", sqlLit(breakID))
	out, err := p.execSQL(ctx, q)
	if err != nil {
		return nil, err
	}
	var res []domain.ReviewEvidence
	return res, json.Unmarshal([]byte(out), &res)
}

func (p *PostgresStore) AllEvidence(ctx context.Context) (map[string][]domain.ReviewEvidence, error) {
	out, err := p.execSQL(ctx, "SELECT COALESCE(json_agg(payload_json ORDER BY break_id, sequence_no), '[]'::json)::text FROM review_evidence;")
	if err != nil {
		return nil, err
	}
	var flat []domain.ReviewEvidence
	if err := json.Unmarshal([]byte(out), &flat); err != nil {
		return nil, err
	}
	grouped := make(map[string][]domain.ReviewEvidence)
	for _, ev := range flat {
		grouped[ev.BreakID] = append(grouped[ev.BreakID], ev)
	}
	return grouped, nil
}
