package adapters

import (
	"fmt"
	"strings"

	"trading-india/trade-settlement-reconciliation/internal/domain"
	"trading-india/trade-settlement-reconciliation/internal/obs"
)

// RedactionResult summarizes offline PII redaction applied to an optional personal statement.
type RedactionResult struct {
	OriginalSHA256  string   `json:"original_sha256"`
	RedactedSHA256  string   `json:"redacted_sha256"`
	RedactedChanged bool     `json:"redacted_changed"`
	DetectedClasses []string `json:"detected_classes,omitempty"`
}

// RedactStatementBytes scrubs sensitive Indian PII (PAN, email, phone, account secrets)
// offline before feeding personal statements into the local reconciliation engine.
// The returned bytes are safe to process locally and never transmitted over the network.
func RedactStatementBytes(raw []byte) ([]byte, RedactionResult) {
	origHash := domain.SHA256Hex(raw)
	text := string(raw)
	var detected []string
	if bad, cls := obs.ContainsSensitivePII(text); bad {
		detected = append(detected, cls)
	}
	scrubbed := obs.RedactString(text)
	// Keep scanning to catch multiple distinct PII classes in the report.
	for i := 0; i < 4; i++ {
		if bad, cls := obs.ContainsSensitivePII(scrubbed); bad {
			detected = append(detected, cls)
			scrubbed = obs.RedactString(scrubbed)
		} else {
			break
		}
	}
	out := []byte(scrubbed)
	redHash := domain.SHA256Hex(out)
	return out, RedactionResult{
		OriginalSHA256:  origHash,
		RedactedSHA256:  redHash,
		RedactedChanged: origHash != redHash,
		DetectedClasses: detected,
	}
}

// ParseRedactedTradesOffline redacts any residual PII in an offline statement first,
// then parses it using strict redaction validation so unredacted PII can never enter the ledger.
func ParseRedactedTradesOffline(raw []byte, opts ParseOptions) ([]domain.TradeRecord, domain.SourceArtifact, RedactionResult, error) {
	scrubbed, res := RedactStatementBytes(raw)
	opts.StrictRedaction = true
	if strings.TrimSpace(opts.SourceName) == "" {
		opts.SourceName = fmt.Sprintf("redacted:%s", opts.FileName)
	}
	trades, artifact, err := ParseTradesCSV(scrubbed, opts)
	if err != nil {
		return nil, domain.SourceArtifact{}, res, err
	}
	artifact.SourceType = domain.SourceRedactedStatementCSV
	return trades, artifact, res, nil
}
