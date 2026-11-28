// Package store persists the redacted outcome of a run: the machine-readable
// summary, its Markdown rendering and a Prometheus text snapshot. Raw samples
// and response bodies are never written.
package store

import (
	"bytes"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/report"
)

// File names inside a run directory.
const (
	SummaryFile = "summary.json"
	ReportFile  = "report.md"
	MetricsFile = "metrics.prom"
)

// Files is what Save writes.
type Files struct {
	Summary report.Summary
	// Metrics is a Prometheus text exposition; it may be empty.
	Metrics []byte
	// Forbidden lists strings that must not appear in any stored file, for
	// example the credential values used by the run. Save refuses to write
	// if one does: a leak is a bug to be fixed, not something to mask.
	Forbidden []string
}

// MarshalSummary is the canonical encoding of a summary. Map keys are sorted
// by encoding/json, so equal summaries encode to equal bytes.
func MarshalSummary(s report.Summary) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetIndent("", "  ")
	enc.SetEscapeHTML(false)
	if err := enc.Encode(s); err != nil {
		return nil, domain.E(domain.CodeInternal, "encode summary: %v", err)
	}
	return buf.Bytes(), nil
}

// Exists reports whether root already holds something under the run ID.
func Exists(root, runID string) bool {
	_, err := os.Stat(filepath.Join(root, runID))
	return err == nil
}

// Save writes a run to root/<run_id>. The directory appears complete or not
// at all: files are written to a temporary directory that is then renamed. An
// existing run is kept unless overwrite is set.
func Save(root string, f Files, overwrite bool) (string, error) {
	id := f.Summary.Metadata.RunID
	if !domain.ValidID(id) {
		return "", domain.EF(domain.CodeInvalidInput, "run_id", "%q is not a valid identifier", id)
	}
	dir := filepath.Join(root, id)
	if _, err := os.Stat(dir); err == nil && !overwrite {
		return "", domain.EF(domain.CodeRunExists, "run_id", "%s already exists; choose another run_id or pass --overwrite", dir)
	} else if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return "", domain.E(domain.CodeSourceUnavailable, "%v", err)
	}

	summary, err := MarshalSummary(f.Summary)
	if err != nil {
		return "", err
	}
	files := []struct {
		name string
		data []byte
	}{
		{SummaryFile, summary},
		{ReportFile, []byte(report.Markdown(f.Summary))},
		{MetricsFile, f.Metrics},
	}
	for _, file := range files {
		for _, secret := range f.Forbidden {
			if secret != "" && bytes.Contains(file.data, []byte(secret)) {
				return "", domain.E(domain.CodeInternal, "refusing to store %s: it contains a credential value", file.name)
			}
		}
	}

	if err := os.MkdirAll(root, 0o755); err != nil {
		return "", domain.E(domain.CodeSourceUnavailable, "%v", err)
	}
	tmp, err := os.MkdirTemp(root, "."+id+".tmp-")
	if err != nil {
		return "", domain.E(domain.CodeSourceUnavailable, "%v", err)
	}
	defer os.RemoveAll(tmp)
	if err := os.Chmod(tmp, 0o755); err != nil {
		return "", domain.E(domain.CodeSourceUnavailable, "%v", err)
	}
	for _, file := range files {
		if err := os.WriteFile(filepath.Join(tmp, file.name), file.data, 0o644); err != nil {
			return "", domain.E(domain.CodeSourceUnavailable, "%v", err)
		}
	}
	if overwrite {
		if err := os.RemoveAll(dir); err != nil {
			return "", domain.E(domain.CodeSourceUnavailable, "%v", err)
		}
	}
	if err := os.Rename(tmp, dir); err != nil {
		return "", domain.E(domain.CodeSourceUnavailable, "%v", err)
	}
	return dir, nil
}

// Load reads the summary of a stored run. Unknown schema versions and unknown
// fields are rejected rather than half understood.
func Load(dir string) (report.Summary, error) {
	raw, err := os.ReadFile(filepath.Join(dir, SummaryFile))
	if err != nil {
		return report.Summary{}, domain.EF(domain.CodeSourceUnavailable, "run", "%v", err)
	}
	var head struct {
		SchemaVersion string `json:"schema_version"`
	}
	if err := json.Unmarshal(raw, &head); err != nil {
		return report.Summary{}, domain.EF(domain.CodeInvalidInput, "run", "%s: %v", dir, err)
	}
	if head.SchemaVersion != domain.SchemaReport {
		return report.Summary{}, domain.EF(domain.CodeUnsupportedSchema, "schema_version", "got %q, want %q", head.SchemaVersion, domain.SchemaReport)
	}
	var s report.Summary
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&s); err != nil {
		return report.Summary{}, domain.EF(domain.CodeInvalidInput, "run", "%s: %v", dir, err)
	}
	return s, nil
}
