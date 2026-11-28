package service

import (
	"context"
	"errors"
	"net/http"
	"net/netip"
	"sort"
	"strconv"
	"strings"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/broker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
)

// Snapshot sources.
const (
	SourceFixture           = "fixture"
	SourceBrokerAPI         = "broker_api"
	SourceDocumentedDefault = "documented_default"
)

// Capabilities returns the account's capability snapshot.
//
// With refresh set it runs the broker's read-only probes and stores a new
// snapshot. Without it, it returns the stored snapshot, or STALE_INPUT when
// that snapshot has aged out or was taken with a token that is no longer the
// current one. A stale snapshot is never returned as if it were current.
func (s *Service) Capabilities(ctx context.Context, accountID string, refresh bool) (contract.CapabilitySnapshot, error) {
	ctx = s.ensureCID(ctx)
	ev := contract.AuditEvent{AccountRefID: accountID}
	acct, err := s.Account(ctx, accountID)
	if err != nil {
		return contract.CapabilitySnapshot{}, err
	}
	ev.Broker = acct.Broker
	if refresh {
		snap, err := s.refreshCapabilities(ctx, acct, &ev)
		if err != nil {
			s.metrics.Inc("authgw_capability_refresh_total", "broker", string(acct.Broker), "outcome", string(contract.CodeOf(err)))
			return contract.CapabilitySnapshot{}, s.fail(ctx, "capability.refresh", ev, err)
		}
		outcome := "ok"
		if snap.Partial {
			outcome = "partial"
		}
		s.metrics.Inc("authgw_capability_refresh_total", "broker", string(acct.Broker), "outcome", outcome)
		return snap, nil
	}
	snap, err := s.store.LatestCapabilitySnapshot(ctx, acct.ID)
	if errors.Is(err, store.ErrNotFound) {
		return contract.CapabilitySnapshot{}, contract.Errorf(contract.CodeStaleInput, "no capability snapshot yet; refresh it")
	}
	if err != nil {
		return contract.CapabilitySnapshot{}, err
	}
	if !s.now().Before(snap.StaleAfter) {
		return contract.CapabilitySnapshot{}, contract.Errorf(contract.CodeStaleInput, "capability snapshot is stale (observed %s); refresh it", snap.ObservedAt.Format("2006-01-02T15:04:05Z"))
	}
	if tok, err := s.store.CurrentToken(ctx, acct.ID); err != nil || tok.ID != snap.TokenID || tok.Status != contract.TokenActive {
		return contract.CapabilitySnapshot{}, contract.Errorf(contract.CodeStaleInput, "capability snapshot was taken under an earlier authorization; refresh it")
	}
	return snap, nil
}

func (s *Service) refreshCapabilities(ctx context.Context, acct contract.BrokerAccountRef, ev *contract.AuditEvent) (contract.CapabilitySnapshot, error) {
	conn, err := s.connector(acct.Broker)
	if err != nil {
		return contract.CapabilitySnapshot{}, err
	}
	tok, err := s.currentToken(ctx, acct)
	if err != nil {
		return contract.CapabilitySnapshot{}, err
	}
	ev.TokenID = tok.ID
	cred, err := s.loadCredential(ctx, tok.ID)
	if err != nil {
		return contract.CapabilitySnapshot{}, err
	}

	rejected := false
	api := strings.TrimSuffix(conn.Endpoints().APIBase, "/")
	call := func(ctx context.Context, path string) (*broker.Response, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, api+path, nil)
		if err != nil {
			return nil, contract.Errorf(contract.CodeInternal, "cannot build probe request")
		}
		// Probes go through the same classification as consumer calls, so a
		// probe can never be anything but a classified read.
		scope, err := s.classify(conn, http.MethodGet, req.URL)
		if err != nil {
			return nil, err
		}
		if scope.IsWrite() {
			return nil, contract.Errorf(contract.CodeWriteBlocked, "capability probes are read-only")
		}
		req.Header.Set("Accept", "application/json")
		conn.Authorize(req, cred)
		resp, err := s.probes[acct.Broker].Do(ctx, string(acct.Broker)+".probe", req, true)
		if err == nil && resp.Status == http.StatusUnauthorized {
			rejected = true
		}
		return resp, err
	}
	res := conn.Probe(ctx, call)

	if rejected {
		s.brokerRejected(ctx, tok)
		return contract.CapabilitySnapshot{}, contract.Errorf(contract.CodeAuthExpired, "%s rejected the token; the user must reauthorize", acct.Broker)
	}
	if res.Attempted > 0 && res.Failed >= res.Attempted {
		return contract.CapabilitySnapshot{}, contract.Errorf(contract.CodeSourceUnavailable, "%s capability endpoints are unavailable; no snapshot was recorded", acct.Broker).AsRetryable()
	}

	now := s.now()
	caps := append([]contract.Capability{}, res.Capabilities...)
	// What the gateway itself will allow, independent of broker entitlement.
	have := map[string]bool{}
	for _, c := range caps {
		have[c.Name] = true
	}
	for _, sc := range contract.Scopes() {
		if have["api."+string(sc)] {
			continue // the connector already documented this one
		}
		st, detail := contract.CapabilitySupported, ""
		switch {
		case !sc.AllowedIn(s.mode):
			st, detail = contract.CapabilityUnsupported, "never available in "+string(s.mode)+" mode"
		case !containsScope(conn.Scopes(), sc):
			st, detail = contract.CapabilityUnsupported, "not available for "+string(acct.Broker)+" in "+string(s.mode)+" mode"
		}
		caps = append(caps, contract.Capability{Name: "api." + string(sc), Status: st, Evidence: "gateway_policy", Detail: detail})
	}
	sort.SliceStable(caps, func(i, j int) bool { return caps[i].Name < caps[j].Name })

	staticIP := res.StaticIP
	if staticIP.EvidenceSource != "broker_api_read" {
		if att, err := s.store.GetStaticIPAttestation(ctx, acct.ID); err == nil {
			req := staticIP.Requirement
			staticIP = att
			staticIP.Requirement = req
		} else if !errors.Is(err, store.ErrNotFound) {
			return contract.CapabilitySnapshot{}, err
		}
	}
	if staticIP.Requirement == "" {
		staticIP.Requirement = "unknown"
	}
	if staticIP.Configured == "" {
		staticIP.Configured = "unknown"
	}
	if staticIP.EvidenceSource == "" {
		staticIP.EvidenceSource = "none"
	}

	source := SourceBrokerAPI
	switch {
	case s.mode.Offline():
		source = SourceFixture
	case res.Attempted == 0:
		source = SourceDocumentedDefault
	}
	id, err := s.newID("cap_")
	if err != nil {
		return contract.CapabilitySnapshot{}, err
	}
	snap := contract.CapabilitySnapshot{
		SchemaVersion: contract.SchemaCapabilitySnapshot,
		ID:            id,
		AccountRefID:  acct.ID,
		Broker:        acct.Broker,
		Mode:          s.mode,
		TokenID:       tok.ID,
		ObservedAt:    now,
		IngestedAt:    now,
		StaleAfter:    now.Add(s.opts.CapabilityTTL),
		Source:        source,
		Partial:       res.Failed > 0,
		Capabilities:  caps,
		StaticIP:      staticIP,
		Warnings:      res.Warnings,
	}
	// A snapshot never outlives the token it was taken with.
	if tok.ExpiresAt != nil && tok.ExpiresAt.Before(snap.StaleAfter) {
		snap.StaleAfter = *tok.ExpiresAt
	}
	if err := snap.Validate(); err != nil {
		return contract.CapabilitySnapshot{}, err
	}
	if err := s.store.PutCapabilitySnapshot(ctx, snap); err != nil {
		return contract.CapabilitySnapshot{}, err
	}
	ev.Action = "capability.refresh"
	ev.Detail = map[string]string{
		"source": source, "partial": strconv.FormatBool(snap.Partial), "capabilities": strconv.Itoa(len(caps)),
		"static_ip_configured": staticIP.Configured, "static_ip_evidence": staticIP.EvidenceSource,
	}
	s.audit(ctx, *ev)
	return snap, nil
}

func containsScope(list []contract.Scope, sc contract.Scope) bool {
	for _, v := range list {
		if v == sc {
			return true
		}
	}
	return false
}

// RequireCapability succeeds only if a current snapshot says the capability is
// supported. Missing, unknown and not-entitled all fail: an unknown capability
// is never treated as present.
func (s *Service) RequireCapability(ctx context.Context, accountID, name string) error {
	snap, err := s.Capabilities(ctx, accountID, false)
	if err != nil {
		return err
	}
	c, ok := snap.Lookup(name)
	switch {
	case !ok:
		return contract.Errorf(contract.CodeUnsupportedCapability, "capability %q was not observed for this account", name)
	case c.Status == contract.CapabilitySupported:
		return nil
	case c.Status == contract.CapabilityNotEntitled:
		return contract.Errorf(contract.CodePermissionDenied, "capability %q is not enabled for this account", name)
	default:
		return contract.Errorf(contract.CodeUnsupportedCapability, "capability %q is %s", name, c.Status)
	}
}

// AttestStaticIP records the user's own statement about the static-IP setting
// they made in the broker's console. It is stored as evidence, labelled as an
// attestation, and changes nothing at the broker. Only a masked address is
// kept.
func (s *Service) AttestStaticIP(ctx context.Context, accountID string, configured bool, ip, reference string) (contract.StaticIPEvidence, error) {
	ctx = s.ensureCID(ctx)
	ev := contract.AuditEvent{AccountRefID: accountID}
	acct, err := s.Account(ctx, accountID)
	if err != nil {
		return contract.StaticIPEvidence{}, s.fail(ctx, "static_ip.attest", ev, err)
	}
	ev.Broker = acct.Broker
	if len(reference) > 200 || len(ip) > 64 {
		return contract.StaticIPEvidence{}, s.fail(ctx, "static_ip.attest", ev, contract.Errorf(contract.CodeInvalidInput, "attestation fields are too long"))
	}
	ip = strings.TrimSpace(ip)
	if ip != "" {
		if _, perr := netip.ParseAddr(ip); perr != nil {
			return contract.StaticIPEvidence{}, s.fail(ctx, "static_ip.attest", ev, contract.Errorf(contract.CodeInvalidInput, "the address is not an IPv4 or IPv6 address"))
		}
		if !configured {
			return contract.StaticIPEvidence{}, s.fail(ctx, "static_ip.attest", ev, contract.Errorf(contract.CodeInvalidInput, "an address was given but configured is false"))
		}
	}
	now := s.now()
	e := contract.StaticIPEvidence{
		Requirement:    "unknown",
		Configured:     "no",
		EvidenceSource: "user_attestation",
		CheckedAt:      &now,
		Reference:      s.red.Scrub(reference),
		Note:           "Recorded from the user's statement. The gateway did not verify it and made no change at the broker.",
	}
	if configured {
		e.Configured = "yes"
		e.PrimaryMasked = broker.MaskIP(ip)
	}
	if err := s.store.PutStaticIPAttestation(ctx, acct.ID, e); err != nil {
		return contract.StaticIPEvidence{}, s.fail(ctx, "static_ip.attest", ev, err)
	}
	ev.Action = "static_ip.attest"
	ev.Detail = map[string]string{"static_ip_configured": e.Configured, "static_ip_evidence": e.EvidenceSource}
	s.audit(ctx, ev)
	return e, nil
}
