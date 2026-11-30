// Package registry is the integration registry for the 30 sibling components.
//
// A component's status is derived from evidence, never declared: it is
// INTEGRATED only when its adapter descriptor exists, its three required tests
// (contract, common-scenario, error-path) have a recorded passing run, and
// that run was made against the pinned component tree and the current scenario
// manifest. Anything less is reported as MOCK_ONLY, BLOCKED or NOT_STARTED.
package registry

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
)

// Status values (plan section 4).
const (
	Integrated = "INTEGRATED"
	MockOnly   = "MOCK_ONLY"
	Blocked    = "BLOCKED"
	NotStarted = "NOT_STARTED"
)

// Inventory is the fixed list of the 30 sibling components and their phase.
var Inventory = []struct {
	Number int
	Name   string
	Phase  string
}{
	{1, "multi-broker-trading-gateway", "P0"}, {2, "smart-order-router", "P0"}, {3, "broker-api-benchmark", "P1"},
	{4, "order-management-system", "P0"}, {5, "broker-authentication-gateway", "P0"}, {6, "trading-terminal", "P0"},
	{7, "trade-settlement-reconciliation", "P1"}, {8, "multi-broker-mcp-gateway", "P0"}, {9, "agentic-trading-platform", "P0"},
	{10, "financial-research-agent", "P1"}, {11, "portfolio-intelligence-agent", "P1"}, {12, "options-strategy-assistant", "P2"},
	{13, "market-intelligence-agent", "P1"}, {14, "equity-backtesting-platform", "P1"}, {15, "statistical-arbitrage-engine", "P2"},
	{16, "factor-investing-engine", "P2"}, {17, "nse-bse-price-monitor", "P2"}, {18, "market-regime-detection", "P2"},
	{19, "paper-trading-platform", "P0"}, {20, "options-intelligence-platform", "P2"}, {21, "fo-margin-optimization", "P2"},
	{22, "options-backtesting-engine", "P2"}, {23, "volatility-surface-engine", "P2"}, {24, "market-data-aggregator", "P0"},
	{25, "market-microstructure-lab", "P2"}, {26, "instrument-master-service", "P0"}, {27, "tick-data-replay-engine", "P0"},
	{28, "sebi-algo-compliance-engine", "P0"}, {29, "cross-broker-portfolio-risk", "P0"}, {30, "trading-tax-cost-engine", "P0"},
}

// Descriptor is adapters/<component>/adapter.json.
type Descriptor struct {
	Name    string `json:"name"`
	License string `json:"license"`
	Runtime struct {
		Language    string `json:"language"`
		VersionPin  string `json:"version_pin"`
		Environment string `json:"environment"`
	} `json:"runtime"`
	Interface struct {
		Transport     string   `json:"transport"`
		EntryPoint    string   `json:"entry_point"`
		NativeSchemas []string `json:"native_schemas"`
		ScenarioInput string   `json:"scenario_input"`
	} `json:"interface"`
	DisabledNativePaths []string `json:"disabled_native_paths"`
	KnownGaps           []string `json:"known_gaps"`
	// BlockedReason, when set, declares a documented blocking compatibility gap.
	BlockedReason string `json:"blocked_reason,omitempty"`
	// Ops lists the adapter operations the flagship calls.
	Ops []string `json:"ops"`
}

// Evidence is reports/integration/<component>.json, written by scripts/integration_test.py.
type Evidence struct {
	Component            string                `json:"component"`
	TreeHash             string                `json:"tree_hash"`
	ScenarioManifestHash string                `json:"scenario_manifest_hash"`
	RanAt                string                `json:"ran_at"`
	Tests                map[string]TestResult `json:"tests"`
}

// TestResult is the outcome of one required test class.
type TestResult struct {
	Status string `json:"status"` // pass | fail | missing
	Ran    int    `json:"ran"`
	Detail string `json:"detail,omitempty"`
}

// RequiredTests are the test classes every integrated adapter must pass.
var RequiredTests = []string{"contract", "scenario", "error_path"}

// Entry is one row of the registry.
type Entry struct {
	Number     int         `json:"number"`
	Name       string      `json:"name"`
	Phase      string      `json:"phase"`
	Status     string      `json:"status"`
	Reason     string      `json:"reason"`
	TreeHash   string      `json:"tree_hash"`
	Descriptor *Descriptor `json:"descriptor,omitempty"`
	Evidence   *Evidence   `json:"evidence,omitempty"`
}

// Report is the whole registry.
type Report struct {
	SourceRevision       string         `json:"source_revision"`
	ScenarioManifestHash string         `json:"scenario_manifest_hash"`
	Counts               map[string]int `json:"counts"`
	Integrated           int            `json:"integrated"`
	Total                int            `json:"total"`
	Entries              []Entry        `json:"entries"`
}

// Root finds the flagship directory (IATP_ROOT, or the nearest parent holding plan.md and adapters/).
func Root() (string, error) {
	if r := os.Getenv("IATP_ROOT"); r != "" {
		return filepath.Abs(r)
	}
	dir, err := os.Getwd()
	if err != nil {
		return "", err
	}
	for {
		if exists(filepath.Join(dir, "adapters", "_lib")) && exists(filepath.Join(dir, "contracts", "schemas")) {
			return dir, nil
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return "", errors.New("registry: flagship root not found (set IATP_ROOT)")
		}
		dir = parent
	}
}

// SiblingRoot is the Trading-India checkout holding the 30 components.
func SiblingRoot(root string) string {
	if r := os.Getenv("TRADING_INDIA_ROOT"); r != "" {
		if filepath.IsAbs(r) {
			return r
		}
		return filepath.Join(root, r)
	}
	return filepath.Dir(root)
}

func exists(p string) bool { _, err := os.Stat(p); return err == nil }

func git(dir string, args ...string) (string, error) {
	cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		return "", fmt.Errorf("git %s: %v: %s", strings.Join(args, " "), err, strings.TrimSpace(stderr.String()))
	}
	return strings.TrimSpace(string(out)), nil
}

func scenarioHash(root string) string {
	scenario := os.Getenv("IATP_SCENARIO")
	if scenario == "" {
		scenario = "india-demo-v1"
	}
	raw, err := os.ReadFile(filepath.Join(root, "fixtures", "scenarios", scenario, "manifest.json"))
	if err != nil {
		return ""
	}
	var m struct {
		ManifestHash string `json:"manifest_hash"`
	}
	_ = json.Unmarshal(raw, &m)
	return m.ManifestHash
}

func readDescriptor(root, name string) (*Descriptor, error) {
	raw, err := os.ReadFile(filepath.Join(root, "adapters", name, "adapter.json"))
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var d Descriptor
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&d); err != nil {
		return nil, fmt.Errorf("adapters/%s/adapter.json: %w", name, err)
	}
	if d.Name != name {
		return nil, fmt.Errorf("adapters/%s/adapter.json: name is %q", name, d.Name)
	}
	return &d, nil
}

func readEvidence(root, name string) *Evidence {
	raw, err := os.ReadFile(filepath.Join(root, "reports", "integration", name+".json"))
	if err != nil {
		return nil
	}
	var e Evidence
	if json.Unmarshal(raw, &e) != nil {
		return nil
	}
	return &e
}

// classify derives a status from descriptor + evidence.
func classify(d *Descriptor, e *Evidence, treeHash, scenario string) (string, string) {
	if d == nil {
		return NotStarted, "no adapter descriptor"
	}
	if d.BlockedReason != "" {
		return Blocked, d.BlockedReason
	}
	if e == nil {
		return MockOnly, "adapter exists but no recorded test run"
	}
	if e.TreeHash != treeHash {
		return MockOnly, "recorded test run is for a different component revision"
	}
	if scenario == "" || e.ScenarioManifestHash != scenario {
		return MockOnly, "recorded test run is for a different scenario manifest"
	}
	for _, t := range RequiredTests {
		r, ok := e.Tests[t]
		if !ok || r.Status != "pass" || r.Ran == 0 {
			return MockOnly, fmt.Sprintf("required %s test has not passed", t)
		}
	}
	return Integrated, "contract, common-scenario and error-path tests passed against the pinned revision"
}

// Load builds the registry from the sibling checkout, adapter descriptors and recorded evidence.
func Load(root string) (*Report, error) {
	sib := SiblingRoot(root)
	// The revision recorded is the last commit that touched any of the 30 component directories, so a commit that
	// only changes the flagship (which lives in the same repository) does not change what the lock says was integrated.
	names := []string{"log", "-1", "--format=%H", "--"}
	for _, c := range Inventory {
		names = append(names, c.Name)
	}
	rev, err := git(sib, names...)
	if err != nil {
		return nil, err
	}
	rep := &Report{SourceRevision: rev, ScenarioManifestHash: scenarioHash(root), Counts: map[string]int{}, Total: len(Inventory)}
	for _, c := range Inventory {
		tree, err := git(sib, "rev-parse", "HEAD:"+c.Name)
		if err != nil {
			return nil, fmt.Errorf("component %s not found at %s: %w", c.Name, sib, err)
		}
		d, err := readDescriptor(root, c.Name)
		if err != nil {
			return nil, err
		}
		e := readEvidence(root, c.Name)
		status, reason := classify(d, e, tree, rep.ScenarioManifestHash)
		rep.Counts[status]++
		rep.Entries = append(rep.Entries, Entry{Number: c.Number, Name: c.Name, Phase: c.Phase, Status: status, Reason: reason,
			TreeHash: tree, Descriptor: d, Evidence: e})
	}
	rep.Integrated = rep.Counts[Integrated]
	return rep, nil
}

// Table renders the registry for a terminal.
func (r *Report) Table() string {
	var b strings.Builder
	fmt.Fprintf(&b, "source revision %s\nscenario        %s\n\n", r.SourceRevision, r.ScenarioManifestHash)
	fmt.Fprintf(&b, "%-3s %-34s %-3s %-12s %s\n", "#", "component", "ph", "status", "reason")
	for _, e := range r.Entries {
		fmt.Fprintf(&b, "%-3d %-34s %-3s %-12s %s\n", e.Number, e.Name, e.Phase, e.Status, e.Reason)
	}
	keys := make([]string, 0, len(r.Counts))
	for k := range r.Counts {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	b.WriteString("\n")
	for _, k := range keys {
		fmt.Fprintf(&b, "%s=%d  ", k, r.Counts[k])
	}
	fmt.Fprintf(&b, "\nintegrated %d/%d\n", r.Integrated, r.Total)
	return b.String()
}

type lockComponent struct {
	Number  int    `json:"number"`
	Name    string `json:"name"`
	Phase   string `json:"phase"`
	Path    string `json:"path"`
	Tree    string `json:"tree_hash"`
	License string `json:"license"`
	Runtime struct {
		Language    string `json:"language"`
		VersionPin  string `json:"version_pin"`
		Environment string `json:"environment"`
	} `json:"runtime"`
	Interface struct {
		Transport     string   `json:"transport"`
		EntryPoint    string   `json:"entry_point"`
		NativeSchemas []string `json:"native_schemas"`
		ScenarioInput string   `json:"scenario_input"`
	} `json:"interface"`
	DisabledNativePaths []string `json:"disabled_native_paths"`
	KnownGaps           []string `json:"known_gaps"`
	Status              string   `json:"status"`
	Evidence            struct {
		ContractTest  *string `json:"contract_test"`
		ScenarioTest  *string `json:"scenario_test"`
		ErrorPathTest *string `json:"error_path_test"`
		AuditedAt     string  `json:"audited_at"`
	} `json:"evidence"`
}

type lockFile struct {
	SchemaVersion    string          `json:"schema_version"`
	SourceRepository string          `json:"source_repository"`
	SourceRevision   string          `json:"source_revision"`
	Components       []lockComponent `json:"components"`
}

// AuditedAt is the date of the source-level audit recorded in the lock.
const AuditedAt = "2026-11-29"

func buildLock(root string) (*lockFile, error) {
	rep, err := Load(root)
	if err != nil {
		return nil, err
	}
	lf := &lockFile{SchemaVersion: contracts.ComponentLock, SourceRepository: "https://github.com/vaibhavkapur/Trading-India", SourceRevision: rep.SourceRevision}
	for _, e := range rep.Entries {
		if e.Descriptor == nil {
			return nil, fmt.Errorf("component %s has no adapter descriptor; every one of the 30 needs a pinned entry", e.Name)
		}
		c := lockComponent{Number: e.Number, Name: e.Name, Phase: e.Phase, Path: "../" + e.Name, Tree: e.TreeHash,
			License: e.Descriptor.License, Status: e.Status, DisabledNativePaths: nonNil(e.Descriptor.DisabledNativePaths),
			KnownGaps: nonNil(e.Descriptor.KnownGaps)}
		c.Runtime = e.Descriptor.Runtime
		c.Interface = e.Descriptor.Interface
		c.Interface.NativeSchemas = nonNil(c.Interface.NativeSchemas)
		c.Evidence.AuditedAt = AuditedAt
		if e.Evidence != nil {
			set := func(k string) *string {
				if r, ok := e.Evidence.Tests[k]; ok && r.Status == "pass" {
					s := fmt.Sprintf("adapters/%s/test_adapter.py (%s, %d tests passed)", e.Name, k, r.Ran)
					return &s
				}
				return nil
			}
			c.Evidence.ContractTest, c.Evidence.ScenarioTest, c.Evidence.ErrorPathTest = set("contract"), set("scenario"), set("error_path")
		}
		lf.Components = append(lf.Components, c)
	}
	return lf, nil
}

func nonNil(s []string) []string {
	if s == nil {
		return []string{}
	}
	return s
}

// GenerateLock writes component-lock.json from the current checkout, descriptors and evidence.
func GenerateLock(root string) error {
	lf, err := buildLock(root)
	if err != nil {
		return err
	}
	raw, err := json.MarshalIndent(lf, "", " ")
	if err != nil {
		return err
	}
	if err := contracts.ValidateAs(contracts.ComponentLock, raw); err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(root, "component-lock.json"), append(raw, '\n'), 0o644)
}

// VerifyLock checks that the sibling checkout still matches the lock: same
// tree hash per component and no uncommitted changes to tracked files.
func VerifyLock(root string) error {
	raw, err := os.ReadFile(filepath.Join(root, "component-lock.json"))
	if err != nil {
		return err
	}
	if err := contracts.ValidateAs(contracts.ComponentLock, raw); err != nil {
		return err
	}
	var lf lockFile
	if err := json.Unmarshal(raw, &lf); err != nil {
		return err
	}
	sib := SiblingRoot(root)
	var problems []string
	for _, c := range lf.Components {
		tree, err := git(sib, "rev-parse", "HEAD:"+c.Name)
		if err != nil {
			problems = append(problems, err.Error())
			continue
		}
		if tree != c.Tree {
			problems = append(problems, fmt.Sprintf("%s: tree %s != locked %s", c.Name, tree, c.Tree))
		}
		dirty, err := git(sib, "status", "--porcelain", "--untracked-files=no", "--", c.Name)
		if err == nil && dirty != "" {
			problems = append(problems, fmt.Sprintf("%s: tracked files modified in the working tree", c.Name))
		}
	}
	if len(problems) > 0 {
		return fmt.Errorf("component lock mismatch:\n  %s", strings.Join(problems, "\n  "))
	}
	return nil
}

// Now is overridable in tests.
var Now = func() time.Time { return time.Now().UTC() }
