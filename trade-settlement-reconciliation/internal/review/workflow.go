package review

import (
	"bytes"
	"encoding/csv"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
)

// GenesisHash anchors the first evidence entry in every break's hash chain.
const GenesisHash = "0000000000000000000000000000000000000000000000000000000000000000"

// EvidenceInput holds operator input for appending immutable review evidence to a break.
type EvidenceInput struct {
	BreakID      string
	Reviewer     string
	Action       domain.ReviewAction
	Note         string
	DocumentHash string
	NowUTC       time.Time
}

// DeriveStatus computes the current BreakStatus solely from its immutable evidence log.
func DeriveStatus(chain []domain.ReviewEvidence) domain.BreakStatus {
	status := domain.BreakOpen
	for _, ev := range chain {
		switch ev.Action {
		case domain.ActionStartReview:
			if status == domain.BreakOpen {
				status = domain.BreakUnderReview
			}
		case domain.ActionClassifyRounding, domain.ActionExplain:
			status = domain.BreakExplained
		case domain.ActionEscalate:
			status = domain.BreakEscalated
		case domain.ActionClose:
			status = domain.BreakClosedWithEvidence
		}
	}
	return status
}

// BuildNextEvidence validates the review action and builds the next hash-chained ReviewEvidence entry.
func BuildNextEvidence(existing []domain.ReviewEvidence, in EvidenceInput) (domain.ReviewEvidence, error) {
	if strings.TrimSpace(in.BreakID) == "" {
		return domain.ReviewEvidence{}, domain.NewFieldError(domain.ErrInvalidInput, "break_id", "break_id is required")
	}
	if strings.TrimSpace(in.Reviewer) == "" {
		return domain.ReviewEvidence{}, domain.NewFieldError(domain.ErrInvalidInput, "reviewer", "reviewer identity is required")
	}
	if strings.TrimSpace(in.Note) == "" {
		return domain.ReviewEvidence{}, domain.NewFieldError(domain.ErrInvalidInput, "note", "non-empty evidence note is required")
	}
	if bad, cls := obs.ContainsSensitivePII(in.Note); bad {
		return domain.ReviewEvidence{}, domain.NewError(domain.ErrRedactionViolation, fmt.Sprintf("evidence note contains sensitive PII (%s); redact before saving", cls))
	}

	switch in.Action {
	case domain.ActionStartReview, domain.ActionComment, domain.ActionAttachEvidence,
		domain.ActionClassifyRounding, domain.ActionExplain, domain.ActionEscalate, domain.ActionClose:
	default:
		return domain.ReviewEvidence{}, domain.NewFieldError(domain.ErrInvalidInput, "action", fmt.Sprintf("unsupported review action %q", in.Action))
	}

	if err := VerifyChain(existing); err != nil {
		return domain.ReviewEvidence{}, err
	}

	curStatus := DeriveStatus(existing)
	if curStatus == domain.BreakClosedWithEvidence {
		return domain.ReviewEvidence{}, domain.NewError(domain.ErrImmutableRecord, "break is already CLOSED_WITH_EVIDENCE; historical closed breaks cannot be mutated")
	}

	prevHash := GenesisHash
	seq := 1
	if len(existing) > 0 {
		last := existing[len(existing)-1]
		prevHash = last.EntryHash
		seq = last.SequenceNo + 1
	}

	now := in.NowUTC
	if now.IsZero() {
		now = time.Now().UTC()
	}
	ev := domain.ReviewEvidence{
		SchemaVersion:        domain.SchemaVersion,
		EvidenceID:           domain.StableID("EVID", in.BreakID, fmt.Sprintf("%d", seq), in.Reviewer, now.UTC().Format(time.RFC3339Nano)),
		BreakID:              in.BreakID,
		SequenceNo:           seq,
		Reviewer:             strings.TrimSpace(in.Reviewer),
		Action:               in.Action,
		Note:                 strings.TrimSpace(in.Note),
		DocumentHash:         strings.TrimSpace(in.DocumentHash),
		PreviousEvidenceHash: prevHash,
		RecordedAtUTC:        now.UTC(),
	}
	ev.EntryHash = ev.ComputeEntryHash()
	return ev, nil
}

// VerifyChain validates sequential numbering, previous-hash linkage, and SHA-256 digests.
func VerifyChain(chain []domain.ReviewEvidence) error {
	expectedPrev := GenesisHash
	for i, ev := range chain {
		if ev.SequenceNo != i+1 {
			return domain.NewError(domain.ErrImmutableRecord, fmt.Sprintf("evidence sequence gap at index %d (got %d, want %d)", i, ev.SequenceNo, i+1))
		}
		if ev.PreviousEvidenceHash != expectedPrev {
			return domain.NewError(domain.ErrImmutableRecord, fmt.Sprintf("evidence chain broken at seq %d", ev.SequenceNo))
		}
		if ev.ComputeEntryHash() != ev.EntryHash {
			return domain.NewError(domain.ErrImmutableRecord, fmt.Sprintf("evidence hash tampered at seq %d", ev.SequenceNo))
		}
		expectedPrev = ev.EntryHash
	}
	return nil
}

// AuditExportBundle is a tamper-evident export of a reconciliation run with all review evidence.
type AuditExportBundle struct {
	SchemaVersion      string                   `json:"schema_version"`
	ExportedAtUTC      time.Time                `json:"exported_at_utc"`
	Run                domain.ReconciliationRun `json:"run"`
	Sources            []domain.SourceArtifact  `json:"sources"`
	EvidenceChainValid bool                     `json:"evidence_chain_valid"`
	PayloadSHA256      string                   `json:"payload_sha256"`
}

// BuildAuditExport combines the run, its immutable evidence chains, and source provenance,
// sealing the export with a SHA-256 digest.
func BuildAuditExport(run domain.ReconciliationRun, sources []domain.SourceArtifact, allEvidence map[string][]domain.ReviewEvidence, now time.Time) (AuditExportBundle, error) {
	if now.IsZero() {
		now = time.Now().UTC()
	}
	enriched := run
	enriched.Breaks = make([]domain.ReconciliationBreak, len(run.Breaks))
	for i, b := range run.Breaks {
		chain := allEvidence[b.BreakID]
		if err := VerifyChain(chain); err != nil {
			return AuditExportBundle{}, err
		}
		b.Evidence = chain
		b.Status = DeriveStatus(chain)
		enriched.Breaks[i] = b
	}

	canonicalPayload, err := json.Marshal(struct {
		Run     domain.ReconciliationRun `json:"run"`
		Sources []domain.SourceArtifact  `json:"sources"`
	}{Run: enriched, Sources: sources})
	if err != nil {
		return AuditExportBundle{}, err
	}

	return AuditExportBundle{
		SchemaVersion:      domain.SchemaVersion,
		ExportedAtUTC:      now.UTC(),
		Run:                enriched,
		Sources:            sources,
		EvidenceChainValid: true,
		PayloadSHA256:      domain.SHA256Hex(canonicalPayload),
	}, nil
}

// ExportBreaksCSV renders all reconciliation breaks and latest evidence status to CSV bytes.
func ExportBreaksCSV(run domain.ReconciliationRun) ([]byte, error) {
	var buf bytes.Buffer
	w := csv.NewWriter(&buf)
	header := []string{
		"break_id", "run_id", "category", "severity", "status", "broker", "exchange", "segment",
		"symbol", "isin", "trade_date", "expected_value", "observed_value", "variance",
		"tolerance_applied", "evidence_count", "latest_evidence_hash", "summary",
	}
	if err := w.Write(header); err != nil {
		return nil, err
	}
	for _, b := range run.Breaks {
		latestHash := ""
		if len(b.Evidence) > 0 {
			latestHash = b.Evidence[len(b.Evidence)-1].EntryHash
		}
		row := []string{
			b.BreakID, b.RunID, string(b.Category), string(b.Severity), string(b.Status),
			b.Broker, string(b.Exchange), string(b.Segment), b.Symbol, b.ISIN, b.TradeDate,
			b.ExpectedValue.String(), b.ObservedValue.String(), b.Variance.String(),
			b.ToleranceApplied.String(), fmt.Sprintf("%d", len(b.Evidence)), latestHash, b.Summary,
		}
		if err := w.Write(row); err != nil {
			return nil, err
		}
	}
	w.Flush()
	return buf.Bytes(), w.Error()
}
