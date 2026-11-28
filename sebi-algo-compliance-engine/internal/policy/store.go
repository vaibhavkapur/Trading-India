// Package policy manages effective-dated PolicyVersion bundles, fail-closed
// policy resolution, and policy change review diffs (M2, M3, M5).
package policy

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
)

// Store holds versioned, effective-dated PolicyVersion bundles.
type Store struct {
	mu           sync.RWMutex
	policies     map[string]domain.PolicyVersion
	maxStaleness time.Duration
	signingKey   []byte // optional: when set, requires valid HMAC-SHA256 policy signature
}

// NewStore creates a policy store with a maximum policy publication staleness.
// Policies older than maxStaleness fail closed with ERR_POLICY_STALE.
func NewStore(maxStaleness time.Duration) *Store {
	return &Store{
		policies:     make(map[string]domain.PolicyVersion),
		maxStaleness: maxStaleness,
	}
}

// SetSigningKey enables optional signed-policy verification (stretch goal support).
func (s *Store) SetSigningKey(key []byte) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(key) == 0 {
		s.signingKey = nil
		return
	}
	s.signingKey = append([]byte(nil), key...)
}

// SignPolicy computes an HMAC-SHA256 signature over the canonical policy digest.
func SignPolicy(p domain.PolicyVersion, key []byte) (string, error) {
	digest, err := p.CanonicalDigest()
	if err != nil {
		return "", err
	}
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(digest))
	return hex.EncodeToString(mac.Sum(nil)), nil
}

// VerifyPolicySignature checks a policy's HMAC-SHA256 signature against key.
func VerifyPolicySignature(p domain.PolicyVersion, key []byte) error {
	if p.SignatureHex == "" {
		return domain.NewError(domain.CodePolicySignatureInvalid, "policy %q is unsigned", p.ID)
	}
	want, err := SignPolicy(p, key)
	if err != nil {
		return err
	}
	if !hmac.Equal([]byte(strings.ToLower(p.SignatureHex)), []byte(want)) {
		return domain.NewError(domain.CodePolicySignatureInvalid, "policy %q signature mismatch", p.ID)
	}
	return nil
}

// LoadFile parses and registers a single PolicyVersion JSON file.
func (s *Store) LoadFile(path string) (domain.PolicyVersion, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return domain.PolicyVersion{}, domain.WrapError(domain.CodeSourceUnavailable, err, "read policy file %s", path)
	}
	var pv domain.PolicyVersion
	if err := json.Unmarshal(raw, &pv); err != nil {
		return domain.PolicyVersion{}, domain.WrapError(domain.CodeInvalidInput, err, "decode policy file %s", path)
	}
	if err := s.Add(pv); err != nil {
		return domain.PolicyVersion{}, err
	}
	return pv, nil
}

// LoadDir loads all *.json policy bundles from dir.
func (s *Store) LoadDir(dir string) ([]domain.PolicyVersion, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, domain.WrapError(domain.CodeSourceUnavailable, err, "read policy directory %s", dir)
	}
	var loaded []domain.PolicyVersion
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".json") {
			continue
		}
		pv, err := s.LoadFile(filepath.Join(dir, e.Name()))
		if err != nil {
			return nil, err
		}
		loaded = append(loaded, pv)
	}
	return loaded, nil
}

// Add validates and stores a PolicyVersion.
func (s *Store) Add(pv domain.PolicyVersion) error {
	if err := pv.Validate(); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.signingKey) > 0 {
		if err := VerifyPolicySignature(pv, s.signingKey); err != nil {
			return err
		}
	}
	s.policies[pv.ID] = pv
	return nil
}

// Get returns a policy by ID.
func (s *Store) Get(id string) (domain.PolicyVersion, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	p, ok := s.policies[id]
	return p, ok
}

// List returns all registered policies sorted deterministically by ID.
func (s *Store) List() []domain.PolicyVersion {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]domain.PolicyVersion, 0, len(s.policies))
	for _, p := range s.policies {
		out = append(out, p)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out
}

// Resolve selects the effective-dated PolicyVersion matching order at evaluation
// time now. It fails closed with:
//   - ERR_POLICY_MISSING if no matching policy exists for the scope
//   - ERR_POLICY_EXPIRED if matching policy is expired or not yet effective
//   - ERR_POLICY_STALE if the policy's publication age exceeds maxStaleness
func (s *Store) Resolve(order domain.OrderContext, now time.Time) (domain.PolicyVersion, string, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()

	if order.PolicyIDOverride != "" {
		pv, ok := s.policies[order.PolicyIDOverride]
		if !ok {
			return domain.PolicyVersion{}, "", domain.NewError(domain.CodePolicyMissing, "policy_id_override %q not found", order.PolicyIDOverride)
		}
		return s.validateEffective(pv, now)
	}

	var matchedScope []domain.PolicyVersion
	var active []domain.PolicyVersion

	for _, pv := range s.policies {
		if !scopeMatches(pv.Scope, order) {
			continue
		}
		matchedScope = append(matchedScope, pv)
		if !now.Before(pv.EffectiveFrom) && (pv.EffectiveUntil == nil || !now.After(*pv.EffectiveUntil)) {
			active = append(active, pv)
		}
	}

	if len(active) == 0 {
		if len(matchedScope) > 0 {
			// Every matching policy is either expired or future-dated -> fail closed!
			return domain.PolicyVersion{}, "", domain.NewError(
				domain.CodePolicyExpired,
				"no active (non-expired) policy for broker=%s mode=%s exchange=%s at %s",
				order.Broker, order.Mode, order.Exchange, now.UTC().Format(time.RFC3339),
			)
		}
		return domain.PolicyVersion{}, "", domain.NewError(
			domain.CodePolicyMissing,
			"no policy found covering broker=%s mode=%s exchange=%s",
			order.Broker, order.Mode, order.Exchange,
		)
	}

	// Deterministic selection: most recent EffectiveFrom, then lexicographical ID.
	sort.Slice(active, func(i, j int) bool {
		if active[i].EffectiveFrom.Equal(active[j].EffectiveFrom) {
			return active[i].ID > active[j].ID
		}
		return active[i].EffectiveFrom.After(active[j].EffectiveFrom)
	})
	return s.validateEffective(active[0], now)
}

func (s *Store) validateEffective(pv domain.PolicyVersion, now time.Time) (domain.PolicyVersion, string, error) {
	if now.Before(pv.EffectiveFrom) {
		return domain.PolicyVersion{}, "", domain.NewError(
			domain.CodePolicyExpired,
			"policy %q is not effective until %s", pv.ID, pv.EffectiveFrom.UTC().Format(time.RFC3339),
		)
	}
	if pv.EffectiveUntil != nil && now.After(*pv.EffectiveUntil) {
		return domain.PolicyVersion{}, "", domain.NewError(
			domain.CodePolicyExpired,
			"policy %q expired at %s", pv.ID, pv.EffectiveUntil.UTC().Format(time.RFC3339),
		)
	}
	if s.maxStaleness > 0 && now.Sub(pv.PublishedAt) > s.maxStaleness {
		return domain.PolicyVersion{}, "", domain.NewError(
			domain.CodePolicyStale,
			"policy %q published at %s exceeds max staleness %s",
			pv.ID, pv.PublishedAt.UTC().Format(time.RFC3339), s.maxStaleness,
		)
	}
	if len(s.signingKey) > 0 {
		if err := VerifyPolicySignature(pv, s.signingKey); err != nil {
			return domain.PolicyVersion{}, "", err
		}
	}
	digest, err := pv.CanonicalDigest()
	if err != nil {
		return domain.PolicyVersion{}, "", err
	}
	return pv, digest, nil
}

func scopeMatches(sc domain.PolicyScope, order domain.OrderContext) bool {
	if len(sc.Brokers) > 0 && !slices.Contains(sc.Brokers, order.Broker) {
		return false
	}
	if len(sc.Modes) > 0 && !slices.Contains(sc.Modes, order.Mode) {
		return false
	}
	if len(sc.Exchanges) > 0 && !slices.Contains(sc.Exchanges, order.Exchange) {
		return false
	}
	return true
}
