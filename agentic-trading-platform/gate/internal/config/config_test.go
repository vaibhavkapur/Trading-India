package config_test

import (
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/config"
)

func env(pairs map[string]string) config.Getenv {
	return func(k string) string { return pairs[k] }
}

func TestDefaultsAreFixtureModeOnLoopback(t *testing.T) {
	c, err := config.Load(env(nil))
	if err != nil {
		t.Fatal(err)
	}
	if c.Mode != "fixture" || c.Addr != "127.0.0.1:8080" || !c.UsingDevCredentials || !c.FixtureTicking {
		t.Fatalf("defaults %+v", c)
	}
	if !c.FixtureNow.Equal(time.Date(2026, 11, 27, 5, 0, 0, 0, time.UTC)) {
		t.Fatalf("fixture clock starts at %s", c.FixtureNow)
	}
}

func TestOnlyFixtureModeIsAccepted(t *testing.T) {
	for mode, wantText := range map[string]string{
		"paper":          "not implemented",
		"sandbox":        "not implemented",
		"live_read_only": "not implemented",
		"live":           "no live execution mode",
		"production":     "no live execution mode",
		"FIXTURE":        "no live execution mode", // modes are exact; nothing is guessed
	} {
		_, err := config.Load(env(map[string]string{"TRADING_MODE": mode}))
		if err == nil || !strings.Contains(err.Error(), wantText) {
			t.Errorf("TRADING_MODE=%s: %v", mode, err)
		}
	}
}

func TestCredentialRules(t *testing.T) {
	strong := map[string]string{
		"GATE_AGENT_TOKEN": "test-agent-token-0001", "GATE_APPROVER_TOKEN": "test-approver-token-0001",
		"GATE_ADMIN_TOKEN": "test-admin-token-0001", "GATE_APPROVAL_SECRET": "test-approval-secret-0001",
	}
	with := func(over map[string]string) config.Getenv {
		merged := map[string]string{}
		for k, v := range strong {
			merged[k] = v
		}
		for k, v := range over {
			merged[k] = v
		}
		return env(merged)
	}

	c, err := config.Load(with(map[string]string{"GATE_ADDR": "0.0.0.0:8080"}))
	if err != nil || c.UsingDevCredentials {
		t.Fatalf("own credentials on a public address should be accepted: %v", err)
	}

	for name, tc := range map[string]struct {
		getenv config.Getenv
		want   string
	}{
		"dev credentials off loopback":    {env(map[string]string{"GATE_ADDR": "0.0.0.0:8080"}), "loopback"},
		"one dev credential off loopback": {with(map[string]string{"GATE_ADDR": ":8080", "GATE_ADMIN_TOKEN": config.DevAdminToken}), "loopback"},
		"agent token equals approver":     {with(map[string]string{"GATE_APPROVER_TOKEN": strong["GATE_AGENT_TOKEN"]}), "different"},
		"agent token equals admin":        {with(map[string]string{"GATE_ADMIN_TOKEN": strong["GATE_AGENT_TOKEN"]}), "different"},
		"short token":                     {with(map[string]string{"GATE_AGENT_TOKEN": "short"}), "at least 12"},
		"short secret":                    {with(map[string]string{"GATE_APPROVAL_SECRET": "tiny"}), "at least 16"},
		"bad agent id":                    {with(map[string]string{"GATE_AGENT_ID": "agent with spaces"}), "GATE_AGENT_ID"},
		"bad fixture time":                {with(map[string]string{"FIXTURE_NOW": "yesterday"}), "RFC 3339"},
		"bad clock kind":                  {with(map[string]string{"FIXTURE_CLOCK": "fast"}), "FIXTURE_CLOCK"},
	} {
		if _, err := config.Load(tc.getenv); err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%s: %v", name, err)
		}
	}

	for _, addr := range []string{"127.0.0.1:9000", "localhost:9000", "[::1]:9000"} {
		if _, err := config.Load(env(map[string]string{"GATE_ADDR": addr})); err != nil {
			t.Errorf("%s is loopback and should accept dev credentials: %v", addr, err)
		}
	}
	frozen, err := config.Load(env(map[string]string{"FIXTURE_CLOCK": "frozen", "FIXTURE_NOW": "2026-12-01T10:00:00+05:30"}))
	if err != nil || frozen.FixtureTicking || !frozen.FixtureNow.Equal(time.Date(2026, 12, 1, 4, 30, 0, 0, time.UTC)) {
		t.Fatalf("frozen clock: %v %+v", err, frozen)
	}
}
