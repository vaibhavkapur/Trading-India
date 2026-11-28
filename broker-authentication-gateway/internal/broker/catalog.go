package broker

import (
	"fmt"
	"net/url"
	"sort"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

// DocsCheckedOn is the date the broker documentation behind every Descriptor
// was last read. Recheck and update it before relying on a flow.
const DocsCheckedOn = "2026-11-28"

const unverifiedLive = "Wire format is exercised only against the offline fixture broker. It has not been run against the live broker or a real account."

// FlowDoc documents one way of obtaining a token and whether the gateway
// implements it.
type FlowDoc struct {
	Name      string `json:"name"`
	Supported bool   `json:"supported_by_gateway"`
	Summary   string `json:"summary"`
}

// Descriptor is the documented authorization profile of a broker: the M1
// deliverable in machine-readable form.
type Descriptor struct {
	Broker        contract.Broker          `json:"broker"`
	DisplayName   string                   `json:"display_name"`
	CheckedOn     string                   `json:"docs_checked_on"`
	StateBinding  StateBinding             `json:"state_binding"`
	Flows         []FlowDoc                `json:"flows"`
	TokenExpiry   string                   `json:"token_expiry"`
	Revocation    string                   `json:"revocation"`
	Sandbox       string                   `json:"sandbox"`
	StaticIP      string                   `json:"static_ip"`
	Prerequisites []string                 `json:"prerequisites"`
	NotAutomated  []string                 `json:"never_automated"`
	Modes         map[contract.Mode]string `json:"modes"`
	Sources       []string                 `json:"sources"`
	Verification  string                   `json:"verification"`
}

// ModeSupported reports whether a broker can be used in a mode at all.
func ModeSupported(b contract.Broker, m contract.Mode) bool {
	switch m {
	case contract.ModeFixture, contract.ModePaper, contract.ModeLiveReadOnly:
		return true
	case contract.ModeSandbox:
		// Only Upstox documents a sandbox.
		return b == contract.BrokerUpstox
	}
	return false
}

// DefaultEndpoints returns the broker's documented production or sandbox
// hosts. Offline modes have no default: they must be pointed at a loopback
// fixture broker.
func DefaultEndpoints(b contract.Broker, m contract.Mode) (Endpoints, bool) {
	if m.Offline() || !ModeSupported(b, m) {
		return Endpoints{}, false
	}
	switch b {
	case contract.BrokerUpstox:
		if m == contract.ModeSandbox {
			return Endpoints{APIBase: "https://api-sandbox.upstox.com"}, true
		}
		return Endpoints{AuthBase: "https://api.upstox.com", APIBase: "https://api.upstox.com"}, true
	case contract.BrokerZerodha:
		return Endpoints{AuthBase: "https://kite.zerodha.com", APIBase: "https://api.kite.trade"}, true
	case contract.BrokerDhan:
		return Endpoints{AuthBase: "https://auth.dhan.co", APIBase: "https://api.dhan.co"}, true
	case contract.BrokerGroww:
		return Endpoints{APIBase: "https://api.groww.in"}, true
	}
	return Endpoints{}, false
}

// FixtureEndpoints returns the endpoints for a broker on a fixture broker
// rooted at baseURL.
func FixtureEndpoints(b contract.Broker, baseURL string) Endpoints {
	root := strings.TrimSuffix(baseURL, "/") + "/" + string(b)
	return Endpoints{AuthBase: root, APIBase: root}
}

// Hosts lists the host[:port] values of a set of endpoints.
func (e Endpoints) Hosts() []string {
	var out []string
	for _, raw := range []string{e.AuthBase, e.APIBase} {
		if raw == "" {
			continue
		}
		if u, err := url.Parse(raw); err == nil && u.Host != "" && !contains(out, u.Host) {
			out = append(out, u.Host)
		}
	}
	return out
}

func contains(list []string, s string) bool {
	for _, v := range list {
		if v == s {
			return true
		}
	}
	return false
}

// New builds the connector for a broker in the configured mode.
func New(b contract.Broker, cfg Config) (Connector, error) {
	if !cfg.Mode.Valid() {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "unknown mode %q", cfg.Mode)
	}
	if !ModeSupported(b, cfg.Mode) {
		return nil, contract.Errorf(contract.CodeModeUnsupported, "%s has no documented %s environment", b, cfg.Mode)
	}
	if cfg.Endpoints.APIBase == "" {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "%s has no API endpoint configured for %s mode", b, cfg.Mode)
	}
	if cfg.HTTP == nil {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "%s connector needs an HTTP client", b)
	}
	if cfg.Now == nil {
		cfg.Now = time.Now
	}
	switch b {
	case contract.BrokerUpstox:
		return newUpstox(cfg), nil
	case contract.BrokerZerodha:
		return newZerodha(cfg), nil
	case contract.BrokerDhan:
		return newDhan(cfg), nil
	case contract.BrokerGroww:
		return newGroww(cfg), nil
	}
	return nil, contract.Errorf(contract.CodeUnknownBroker, "unknown broker %q", b)
}

// Descriptors returns the documented profile of every broker, sorted by name.
func Descriptors() []Descriptor {
	cfg := Config{Mode: contract.ModeFixture}
	out := []Descriptor{
		newDhan(cfg).Descriptor(),
		newGroww(cfg).Descriptor(),
		newUpstox(cfg).Descriptor(),
		newZerodha(cfg).Descriptor(),
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Broker < out[j].Broker })
	return out
}

// MatrixMarkdown renders the dated capability matrix. docs/broker-matrix.md is
// generated from it and a test keeps the two in step.
func MatrixMarkdown() string {
	var b strings.Builder
	ds := Descriptors()
	fmt.Fprintf(&b, "# Broker authorization matrix\n\n")
	fmt.Fprintf(&b, "Generated by `authgateway brokers --markdown` from the connector descriptors. Documentation checked on %s. Do not edit by hand.\n\n", DocsCheckedOn)
	fmt.Fprintf(&b, "%s\n\n", unverifiedLive)

	fmt.Fprintf(&b, "## Mode support\n\n| Broker | fixture | paper | sandbox | live_read_only |\n|---|---|---|---|---|\n")
	for _, d := range ds {
		fmt.Fprintf(&b, "| %s |", d.Broker)
		for _, m := range contract.Modes() {
			fmt.Fprintf(&b, " %s |", d.Modes[m])
		}
		b.WriteString("\n")
	}

	fmt.Fprintf(&b, "\n## Session rules\n\n| Broker | Callback binding | Token expiry | Revocation | Sandbox | Static IP |\n|---|---|---|---|---|---|\n")
	for _, d := range ds {
		fmt.Fprintf(&b, "| %s | `%s` | %s | %s | %s | %s |\n", d.Broker, d.StateBinding, d.TokenExpiry, d.Revocation, d.Sandbox, d.StaticIP)
	}

	for _, d := range ds {
		fmt.Fprintf(&b, "\n## %s (`%s`)\n\n### Flows\n\n| Flow | Implemented | How it works |\n|---|---|---|\n", d.DisplayName, d.Broker)
		for _, f := range d.Flows {
			impl := "no"
			if f.Supported {
				impl = "yes"
			}
			fmt.Fprintf(&b, "| `%s` | %s | %s |\n", f.Name, impl, f.Summary)
		}
		b.WriteString("\n### Prerequisites\n\n")
		for _, p := range d.Prerequisites {
			fmt.Fprintf(&b, "- %s\n", p)
		}
		b.WriteString("\n### Never automated\n\n")
		for _, p := range d.NotAutomated {
			fmt.Fprintf(&b, "- %s\n", p)
		}
		b.WriteString("\n### Sources\n\n")
		for _, s := range d.Sources {
			fmt.Fprintf(&b, "- <%s>\n", s)
		}
		fmt.Fprintf(&b, "\n### Verification\n\n%s\n", d.Verification)
	}
	return b.String()
}
