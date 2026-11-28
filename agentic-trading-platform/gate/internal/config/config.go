// Package config reads and validates the gate's environment. Validation is
// explicit and fails closed: an unknown mode, a missing secret or a weak
// token stops the process before it listens.
package config

import (
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
)

// Development placeholders. They are public, so they are accepted only in
// fixture mode, where no order is real, and only on a loopback listener.
const (
	DevAgentToken     = "dev-agent-token"          // pragma: allowlist secret
	DevApproverToken  = "dev-approver-token"       // pragma: allowlist secret
	DevAdminToken     = "dev-admin-token"          // pragma: allowlist secret
	DevApprovalSecret = "dev-only-approval-secret" // pragma: allowlist secret

	DefaultFixtureNow = "2026-11-27T05:00:00Z" // Friday 10:30 IST, inside the cash session
)

// Config is the validated runtime configuration.
type Config struct {
	Mode           string
	Addr           string
	DataDir        string
	FixturesDir    string
	PolicyFile     string
	FeesFile       string
	AgentID        string
	AgentToken     string
	ApproverToken  string
	AdminToken     string
	ApprovalSecret []byte
	FixtureNow     time.Time
	FixtureTicking bool
	// UsingDevCredentials is true when any placeholder credential is active.
	UsingDevCredentials bool
}

// Getenv abstracts os.Getenv so that tests do not mutate the process.
type Getenv func(string) string

func loopback(addr string) bool {
	host := addr
	if i := strings.LastIndex(addr, ":"); i >= 0 {
		host = addr[:i]
	}
	host = strings.Trim(host, "[]")
	return host == "127.0.0.1" || host == "localhost" || host == "::1"
}

// Load builds a Config from the environment.
func Load(getenv Getenv) (Config, error) {
	get := func(key, fallback string) string {
		if v := strings.TrimSpace(getenv(key)); v != "" {
			return v
		}
		return fallback
	}
	c := Config{
		Mode:        get("TRADING_MODE", contract.ModeFixture),
		Addr:        get("GATE_ADDR", "127.0.0.1:8080"),
		DataDir:     get("GATE_DATA_DIR", "data/gate"),
		FixturesDir: get("GATE_FIXTURES_DIR", "fixtures"),
		PolicyFile:  get("GATE_POLICY_FILE", "config/policy.v1.json"),
		FeesFile:    get("GATE_FEES_FILE", "config/fees.synthetic.v1.json"),
		AgentID:     get("GATE_AGENT_ID", "atp-agent"),
	}

	switch c.Mode {
	case contract.ModeFixture:
	case contract.ModePaper, contract.ModeSandbox, contract.ModeLiveReadOnly:
		return Config{}, fmt.Errorf("TRADING_MODE=%s is not implemented in this build: only fixture mode exists (%s)",
			c.Mode, contract.CodeModeNotImplemented)
	default:
		return Config{}, fmt.Errorf("TRADING_MODE=%q is not a supported mode; there is no live execution mode", c.Mode)
	}
	if !contract.ValidID(c.AgentID) {
		return Config{}, errors.New("GATE_AGENT_ID contains unsupported characters")
	}

	c.AgentToken = get("GATE_AGENT_TOKEN", DevAgentToken)
	c.ApproverToken = get("GATE_APPROVER_TOKEN", DevApproverToken)
	c.AdminToken = get("GATE_ADMIN_TOKEN", DevAdminToken)
	secret := get("GATE_APPROVAL_SECRET", DevApprovalSecret)
	c.ApprovalSecret = []byte(secret)
	c.UsingDevCredentials = c.AgentToken == DevAgentToken || c.ApproverToken == DevApproverToken ||
		c.AdminToken == DevAdminToken || secret == DevApprovalSecret

	if c.UsingDevCredentials && !loopback(c.Addr) {
		return Config{}, errors.New("the development credentials are public placeholders and may be used only on a loopback GATE_ADDR; set GATE_AGENT_TOKEN, GATE_APPROVER_TOKEN, GATE_ADMIN_TOKEN and GATE_APPROVAL_SECRET")
	}
	tokens := map[string]string{
		"GATE_AGENT_TOKEN": c.AgentToken, "GATE_APPROVER_TOKEN": c.ApproverToken, "GATE_ADMIN_TOKEN": c.AdminToken,
	}
	for name, tok := range tokens {
		if len(tok) < 12 {
			return Config{}, fmt.Errorf("%s must be at least 12 characters", name)
		}
	}
	// One credential must never carry two roles: that would let the agent's
	// token approve or execute.
	if c.AgentToken == c.ApproverToken || c.AgentToken == c.AdminToken || c.ApproverToken == c.AdminToken {
		return Config{}, errors.New("the agent, approver and admin tokens must all be different")
	}
	if len(c.ApprovalSecret) < 16 {
		return Config{}, errors.New("GATE_APPROVAL_SECRET must be at least 16 bytes")
	}

	now, err := time.Parse(time.RFC3339, get("FIXTURE_NOW", DefaultFixtureNow))
	if err != nil {
		return Config{}, fmt.Errorf("FIXTURE_NOW must be RFC 3339: %w", err)
	}
	c.FixtureNow = now.UTC()
	switch kind := get("FIXTURE_CLOCK", "ticking"); kind {
	case "ticking":
		c.FixtureTicking = true
	case "frozen":
	default:
		return Config{}, fmt.Errorf("FIXTURE_CLOCK must be 'ticking' or 'frozen', not %q", kind)
	}
	return c, nil
}
