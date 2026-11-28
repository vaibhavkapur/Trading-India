// Package killswitch implements a persistent, fail-closed halt mechanism
// capable of blocking fixture, paper, and sandbox order submissions globally
// or by broker, account, or algo tag.
package killswitch

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/redact"
)

// Controller manages and persists kill-switch state.
type Controller struct {
	mu        sync.RWMutex
	state     domain.KillSwitchState
	statePath string
}

// New creates a Controller, loading any persisted kill-switch state so restarts
// never silently clear an active emergency halt.
func New(statePath string) (*Controller, error) {
	c := &Controller{
		state: domain.KillSwitchState{
			SchemaVersion: domain.SchemaKillSwitchState,
			UpdatedAtUTC:  time.Now().UTC(),
		},
		statePath: statePath,
	}
	if statePath != "" {
		if err := c.loadLocked(); err != nil {
			return nil, err
		}
	}
	return c, nil
}

// State returns a snapshot of the current kill-switch state.
func (c *Controller) State() domain.KillSwitchState {
	c.mu.RLock()
	defer c.mu.RUnlock()
	cp := c.state
	cp.BlockedBrokers = append([]domain.Broker(nil), c.state.BlockedBrokers...)
	cp.BlockedAccounts = append([]string(nil), c.state.BlockedAccounts...)
	cp.BlockedAlgos = append([]string(nil), c.state.BlockedAlgos...)
	return cp
}

// ActivateGlobal engages the global kill switch, blocking all order submissions
// across fixture, paper, sandbox, and live_read_only modes.
func (c *Controller) ActivateGlobal(reason, actor string, now time.Time) (domain.KillSwitchState, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.state.GlobalActive = true
	c.state.Reason = redact.Text(reason)
	c.state.ActivatedBy = redact.Text(actor)
	c.state.UpdatedAtUTC = now.UTC()
	if err := c.persistLocked(); err != nil {
		return domain.KillSwitchState{}, err
	}
	return c.state, nil
}

// DeactivateGlobal disengages the global kill switch.
func (c *Controller) DeactivateGlobal(reason, actor string, now time.Time) (domain.KillSwitchState, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.state.GlobalActive = false
	c.state.Reason = redact.Text(reason)
	c.state.ActivatedBy = redact.Text(actor)
	c.state.UpdatedAtUTC = now.UTC()
	if err := c.persistLocked(); err != nil {
		return domain.KillSwitchState{}, err
	}
	return c.state, nil
}

// BlockBroker halts submissions for a specific broker.
func (c *Controller) BlockBroker(broker domain.Broker, reason, actor string, now time.Time) (domain.KillSwitchState, error) {
	if !broker.Valid() {
		return domain.KillSwitchState{}, domain.FieldError(domain.CodeInvalidInput, "broker", "invalid broker %q", broker)
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if !slices.Contains(c.state.BlockedBrokers, broker) {
		c.state.BlockedBrokers = append(c.state.BlockedBrokers, broker)
	}
	c.state.Reason = redact.Text(reason)
	c.state.ActivatedBy = redact.Text(actor)
	c.state.UpdatedAtUTC = now.UTC()
	if err := c.persistLocked(); err != nil {
		return domain.KillSwitchState{}, err
	}
	return c.state, nil
}

// BlockAccount halts submissions for a specific account_ref_id (stored hashed).
func (c *Controller) BlockAccount(accountRefID, reason, actor string, now time.Time) (domain.KillSwitchState, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	h := redact.HashIdentifier("acct", accountRefID)
	if !slices.Contains(c.state.BlockedAccounts, h) {
		c.state.BlockedAccounts = append(c.state.BlockedAccounts, h)
	}
	c.state.Reason = redact.Text(reason)
	c.state.ActivatedBy = redact.Text(actor)
	c.state.UpdatedAtUTC = now.UTC()
	if err := c.persistLocked(); err != nil {
		return domain.KillSwitchState{}, err
	}
	return c.state, nil
}

// BlockAlgo halts submissions carrying a specific algo_tag.
func (c *Controller) BlockAlgo(algoTag, reason, actor string, now time.Time) (domain.KillSwitchState, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if !slices.Contains(c.state.BlockedAlgos, algoTag) {
		c.state.BlockedAlgos = append(c.state.BlockedAlgos, algoTag)
	}
	c.state.Reason = redact.Text(reason)
	c.state.ActivatedBy = redact.Text(actor)
	c.state.UpdatedAtUTC = now.UTC()
	if err := c.persistLocked(); err != nil {
		return domain.KillSwitchState{}, err
	}
	return c.state, nil
}

// Check returns (blocked, reason) for an OrderContext.
func (c *Controller) Check(order domain.OrderContext) (bool, string) {
	c.mu.RLock()
	defer c.mu.RUnlock()
	if c.state.GlobalActive {
		return true, fmt.Sprintf("global kill switch active (mode=%s): %s", order.Mode, c.state.Reason)
	}
	if slices.Contains(c.state.BlockedBrokers, order.Broker) {
		return true, fmt.Sprintf("broker kill switch active for %s: %s", order.Broker, c.state.Reason)
	}
	acctHash := redact.HashIdentifier("acct", order.AccountRefID)
	if slices.Contains(c.state.BlockedAccounts, acctHash) {
		return true, fmt.Sprintf("account kill switch active: %s", c.state.Reason)
	}
	if order.AlgoTag != "" && slices.Contains(c.state.BlockedAlgos, order.AlgoTag) {
		return true, fmt.Sprintf("algo kill switch active for tag %q: %s", order.AlgoTag, c.state.Reason)
	}
	return false, ""
}

// Reset clears all kill-switch flags (for local reset/tests).
func (c *Controller) Reset(now time.Time) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.state = domain.KillSwitchState{
		SchemaVersion: domain.SchemaKillSwitchState,
		UpdatedAtUTC:  now.UTC(),
	}
	if c.statePath != "" {
		if err := os.Remove(c.statePath); err != nil && !os.IsNotExist(err) {
			return domain.WrapError(domain.CodeSourceUnavailable, err, "remove kill-switch state")
		}
	}
	return nil
}

func (c *Controller) loadLocked() error {
	raw, err := os.ReadFile(c.statePath)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "read kill-switch state %s", c.statePath)
	}
	var st domain.KillSwitchState
	if err := json.Unmarshal(raw, &st); err != nil {
		return domain.WrapError(domain.CodeInvalidInput, err, "decode kill-switch state %s", c.statePath)
	}
	c.state = st
	return nil
}

func (c *Controller) persistLocked() error {
	if c.statePath == "" {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(c.statePath), 0o755); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "create kill-switch dir")
	}
	data, err := json.MarshalIndent(c.state, "", "  ")
	if err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "marshal kill-switch state")
	}
	tmp := c.statePath + ".tmp"
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "write temp kill-switch state")
	}
	if err := os.Rename(tmp, c.statePath); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "atomic rename kill-switch state")
	}
	return nil
}
