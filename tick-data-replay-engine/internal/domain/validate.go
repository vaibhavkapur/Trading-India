package domain

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
	"time"
)

// GenesisHash is the fixed previous hash for ordinal 1 of every segment hash chain.
const GenesisHash = "0000000000000000000000000000000000000000000000000000000000000000"

var (
	instrumentIDRE = regexp.MustCompile(`^(NSE|BSE):(CASH|FO):[A-Z0-9][A-Z0-9._&-]{0,63}$`)
	sourceNameRE   = regexp.MustCompile(`^[a-z][a-z0-9_-]{1,31}$`)
	dateOnlyRE     = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}$`)
)

// ValidExecutionMode reports whether m is a permitted repository mode (live execution is excluded).
func ValidExecutionMode(m ExecutionMode) bool {
	switch m {
	case ModeFixture, ModePaper, ModeSandbox, ModeLiveReadOnly:
		return true
	default:
		return false
	}
}

// ValidTimeAxis reports whether axis is supported.
func ValidTimeAxis(axis TimeAxis) bool {
	return axis == AxisEventTime || axis == AxisReceiveTime
}

// ValidInstrumentID checks canonical exchange:segment:symbol format.
func ValidInstrumentID(id string) bool {
	return instrumentIDRE.MatchString(id)
}

// ValidEffectiveDate validates YYYY-MM-DD calendar date format.
func ValidEffectiveDate(s string) bool {
	if !dateOnlyRE.MatchString(s) {
		return false
	}
	_, err := time.Parse(time.DateOnly, s)
	return err == nil
}

// ValidateProvenance checks provenance rights and fails closed on unlicensed private captures.
func ValidateProvenance(p Provenance, mode ExecutionMode, allowPrivate bool) error {
	if strings.TrimSpace(p.CaptureID) == "" {
		return NewError(ErrInvalidInput, "provenance.capture_id is required")
	}
	switch p.DataRights {
	case RightsSynthetic:
		if !p.Synthetic {
			return NewError(ErrInvalidInput, "synthetic data_rights must set synthetic=true")
		}
	case RightsLicensedPrivate:
		if p.Synthetic {
			return NewError(ErrInvalidInput, "licensed_private data_rights must set synthetic=false")
		}
		if mode == ModeFixture {
			return NewError(ErrPrivateCaptureRejected, "private capture is not permitted in fixture mode")
		}
		if !allowPrivate {
			return NewError(ErrPermissionDenied, "private capture requires explicit opt-in entitlement")
		}
		if strings.TrimSpace(p.LicenseRef) == "" {
			return NewError(ErrPermissionDenied, "licensed_private capture must declare non-empty license_ref")
		}
	default:
		return NewError(ErrInvalidInput, fmt.Sprintf("unknown provenance.data_rights %q", p.DataRights))
	}
	return nil
}

// Validate checks domain invariants on a GapMarker.
func (g GapMarker) Validate() error {
	if g.SchemaVersion != SchemaGapV1 {
		return NewError(ErrInvalidInput, fmt.Sprintf("unsupported gap schema_version %q", g.SchemaVersion))
	}
	if strings.TrimSpace(g.GapID) == "" {
		return NewError(ErrInvalidInput, "gap_id is required")
	}
	if !sourceNameRE.MatchString(g.Source) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid gap source %q", g.Source))
	}
	if g.Instrument != "*" && !ValidInstrumentID(g.Instrument) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid gap instrument %q", g.Instrument))
	}
	switch g.Reason {
	case GapReasonSequenceGap, GapReasonTimeGap, GapReasonSourceDisconnect, GapReasonFaultInjectedDrop, GapReasonCorruptFrame:
	default:
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid gap reason %q", g.Reason))
	}
	if g.GapStartTS.IsZero() || g.GapEndTS.IsZero() || g.GapEndTS.Before(g.GapStartTS) {
		return NewError(ErrInvalidInput, "invalid gap start/end timestamps")
	}
	if g.ExpectedSeq != nil && g.ObservedSeq != nil && *g.ObservedSeq <= *g.ExpectedSeq {
		return NewError(ErrInvalidInput, "observed_seq must exceed expected_seq for sequence gap")
	}
	return nil
}

// Validate checks all domain invariants on a RecordedEvent (without checking chain links across events).
func (e RecordedEvent) Validate(allowPrivate bool) error {
	if e.SchemaVersion != SchemaEventV1 {
		return NewError(ErrInvalidInput, fmt.Sprintf("unsupported event schema_version %q", e.SchemaVersion))
	}
	if e.Ordinal == 0 {
		return NewError(ErrInvalidInput, "event ordinal must be >= 1")
	}
	if e.ReceiveTS.IsZero() {
		return NewError(ErrInvalidInput, "event receive_ts is required")
	}
	if e.IngestTS.IsZero() || e.IngestTS.Before(e.ReceiveTS) {
		return NewError(ErrInvalidInput, "event ingest_ts must be >= receive_ts")
	}
	if e.EventTS != nil {
		if e.EventTS.IsZero() || e.EventTS.Year() < 1970 || e.EventTS.Year() > 9999 {
			return NewError(ErrInvalidInput, "event_ts out of valid UTC range")
		}
	}
	if !sourceNameRE.MatchString(e.Source) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid source %q", e.Source))
	}
	if e.Kind != KindGapMarker && !ValidInstrumentID(e.Instrument) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid instrument %q", e.Instrument))
	}
	if e.Kind == KindGapMarker && e.Instrument != "*" && !ValidInstrumentID(e.Instrument) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid gap event instrument %q", e.Instrument))
	}
	if !ValidEffectiveDate(e.EffectiveDate) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid effective_date %q", e.EffectiveDate))
	}
	if !ValidExecutionMode(e.ExecutionMode) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid execution_mode %q", e.ExecutionMode))
	}
	if err := ValidateProvenance(e.Provenance, e.ExecutionMode, allowPrivate); err != nil {
		return err
	}
	switch e.Kind {
	case KindQuote, KindTrade, KindDepth, KindSessionState:
		if e.Payload == nil {
			return NewError(ErrInvalidInput, "market event requires non-nil payload")
		}
		if err := e.Payload.Validate(e.Kind); err != nil {
			return err
		}
	case KindGapMarker:
		if e.Gap == nil {
			return NewError(ErrInvalidInput, "gap_marker event requires non-nil gap")
		}
		if err := e.Gap.Validate(); err != nil {
			return err
		}
	default:
		return NewError(ErrInvalidInput, fmt.Sprintf("unknown event_kind %q", e.Kind))
	}
	return nil
}

// Validate checks MarketPayload monetary/quantity invariants without coercing unknowns to zero.
func (p MarketPayload) Validate(kind EventKind) error {
	if p.Currency != "INR" || p.PriceUnit != "paise" || p.QtyUnit != "shares" {
		return NewError(ErrInvalidInput, "payload units must be currency=INR, price_unit=paise, qty_unit=shares")
	}
	if p.LastPaise != nil && *p.LastPaise <= 0 {
		return NewError(ErrInvalidInput, "last_paise must be positive when present")
	}
	if p.BidPaise != nil && *p.BidPaise <= 0 {
		return NewError(ErrInvalidInput, "bid_paise must be positive when present")
	}
	if p.AskPaise != nil && *p.AskPaise <= 0 {
		return NewError(ErrInvalidInput, "ask_paise must be positive when present")
	}
	if p.BidPaise != nil && p.AskPaise != nil && *p.BidPaise > *p.AskPaise {
		return NewError(ErrInvalidInput, "crossed quote: bid_paise exceeds ask_paise")
	}
	for name, qty := range map[string]*int64{
		"bid_qty":   p.BidQty,
		"ask_qty":   p.AskQty,
		"trade_qty": p.TradeQty,
		"volume":    p.Volume,
	} {
		if qty != nil && *qty < 0 {
			return NewError(ErrInvalidInput, name+" must be non-negative")
		}
	}
	if kind == KindTrade && (p.LastPaise == nil || p.TradeQty == nil || *p.TradeQty <= 0) {
		return NewError(ErrInvalidInput, "trade event requires positive last_paise and trade_qty")
	}
	if kind == KindQuote && p.LastPaise == nil && p.BidPaise == nil && p.AskPaise == nil {
		return NewError(ErrInvalidInput, "quote event requires at least one price field")
	}
	if p.Depth != nil {
		if len(p.Depth.Bids) > 20 || len(p.Depth.Asks) > 20 {
			return NewError(ErrInvalidInput, "depth exceeds maximum 20 levels")
		}
		for i, l := range p.Depth.Bids {
			if l.PricePaise <= 0 || l.QuantityShares <= 0 {
				return NewError(ErrInvalidInput, "depth bid level must have positive price and quantity")
			}
			if i > 0 && p.Depth.Bids[i-1].PricePaise <= l.PricePaise {
				return NewError(ErrInvalidInput, "depth bids must be strictly descending")
			}
		}
		for i, l := range p.Depth.Asks {
			if l.PricePaise <= 0 || l.QuantityShares <= 0 {
				return NewError(ErrInvalidInput, "depth ask level must have positive price and quantity")
			}
			if i > 0 && p.Depth.Asks[i-1].PricePaise >= l.PricePaise {
				return NewError(ErrInvalidInput, "depth asks must be strictly ascending")
			}
		}
	}
	return nil
}

// ComputeEventID derives a deterministic stable ID from event content (excluding ID, PrevHash, RecordHash).
func ComputeEventID(e RecordedEvent) (string, error) {
	clone := e
	clone.ID = ""
	clone.PrevHash = ""
	clone.RecordHash = ""
	clone.ReceiveTS = clone.ReceiveTS.UTC()
	clone.IngestTS = clone.IngestTS.UTC()
	if clone.EventTS != nil {
		clone.EventTS = PtrTime(*clone.EventTS)
	}
	raw, err := json.Marshal(clone)
	if err != nil {
		return "", WrapError(ErrInvalidInput, "failed to marshal event for ID", err)
	}
	sum := sha256.Sum256(raw)
	return "evt_" + hex.EncodeToString(sum[:12]), nil
}

// ComputeRecordHash computes the tamper-evident SHA-256 chain hash for an event.
func ComputeRecordHash(e RecordedEvent, prevHash string) (string, error) {
	clone := e
	clone.PrevHash = prevHash
	clone.RecordHash = ""
	clone.ReceiveTS = clone.ReceiveTS.UTC()
	clone.IngestTS = clone.IngestTS.UTC()
	if clone.EventTS != nil {
		clone.EventTS = PtrTime(*clone.EventTS)
	}
	raw, err := json.Marshal(clone)
	if err != nil {
		return "", WrapError(ErrInvalidInput, "failed to marshal event for record hash", err)
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}

// SealEvent normalizes UTC timestamps, fills deterministic ID if absent, and computes RecordHash.
func SealEvent(e RecordedEvent, prevHash string) (RecordedEvent, error) {
	e.ReceiveTS = e.ReceiveTS.UTC()
	e.IngestTS = e.IngestTS.UTC()
	if e.EventTS != nil {
		e.EventTS = PtrTime(*e.EventTS)
	}
	if e.ID == "" {
		id, err := ComputeEventID(e)
		if err != nil {
			return RecordedEvent{}, err
		}
		e.ID = id
	}
	if prevHash == "" {
		prevHash = GenesisHash
	}
	e.PrevHash = prevHash
	rh, err := ComputeRecordHash(e, prevHash)
	if err != nil {
		return RecordedEvent{}, err
	}
	e.RecordHash = rh
	return e, nil
}

// ComputeManifestSHA256 computes canonical SHA-256 of ReplayManifest (with ManifestSHA256 blanked).
func ComputeManifestSHA256(m ReplayManifest) (string, error) {
	clone := m
	clone.ManifestSHA256 = ""
	clone.CreatedAt = clone.CreatedAt.UTC()
	raw, err := json.Marshal(clone)
	if err != nil {
		return "", WrapError(ErrInvalidInput, "failed to marshal manifest", err)
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}

// Validate checks ReplayManifest invariants and verifies its self-checksum.
func (m ReplayManifest) Validate(allowPrivate bool) error {
	if m.SchemaVersion != SchemaManifestV1 {
		return NewError(ErrInvalidInput, fmt.Sprintf("unsupported manifest schema_version %q", m.SchemaVersion))
	}
	if strings.TrimSpace(m.ManifestID) == "" || strings.TrimSpace(m.RecordingID) == "" {
		return NewError(ErrInvalidInput, "manifest_id and recording_id are required")
	}
	if m.CreatedAt.IsZero() {
		return NewError(ErrInvalidInput, "manifest created_at is required")
	}
	if !ValidEffectiveDate(m.EffectiveDate) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid manifest effective_date %q", m.EffectiveDate))
	}
	if !ValidExecutionMode(m.ExecutionMode) {
		return NewError(ErrInvalidInput, fmt.Sprintf("invalid manifest execution_mode %q", m.ExecutionMode))
	}
	if err := ValidateProvenance(m.Provenance, m.ExecutionMode, allowPrivate); err != nil {
		return err
	}
	if m.Format != SchemaJSONLFormat && m.Format != SchemaBinaryFormat {
		return NewError(ErrUnsupportedCapability, fmt.Sprintf("unsupported manifest format %q", m.Format))
	}
	if len(m.Segments) == 0 {
		return NewError(ErrInvalidInput, "manifest must contain at least one segment")
	}
	var sumEvents uint64
	for _, seg := range m.Segments {
		if seg.ID == "" || seg.Path == "" || seg.SHA256 == "" || seg.EventCount == 0 {
			return NewError(ErrInvalidInput, fmt.Sprintf("incomplete segment metadata for %q", seg.ID))
		}
		if seg.FirstOrdinal == 0 || seg.LastOrdinal < seg.FirstOrdinal {
			return NewError(ErrOrderViolation, fmt.Sprintf("invalid ordinal bounds in segment %q", seg.ID))
		}
		sumEvents += seg.EventCount
	}
	if sumEvents != m.TotalEvents {
		return NewError(ErrInvalidInput, "manifest total_events does not match sum of segment event counts")
	}
	expected, err := ComputeManifestSHA256(m)
	if err != nil {
		return err
	}
	if m.ManifestSHA256 != expected {
		return NewError(ErrChecksumMismatch, "manifest_sha256 verification failed")
	}
	return nil
}

// ComputeCursorSHA256 computes canonical SHA-256 of ReplayCursor (with CursorSHA256 blanked).
func ComputeCursorSHA256(c ReplayCursor) (string, error) {
	clone := c
	clone.CursorSHA256 = ""
	clone.SavedAt = clone.SavedAt.UTC()
	if clone.LastDeliveredTS != nil {
		clone.LastDeliveredTS = PtrTime(*clone.LastDeliveredTS)
	}
	raw, err := json.Marshal(clone)
	if err != nil {
		return "", WrapError(ErrCorruptCheckpoint, "failed to marshal cursor", err)
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}

// Validate checks ReplayCursor invariants and integrity checksum.
func (c ReplayCursor) Validate() error {
	if c.SchemaVersion != SchemaCursorV1 {
		return NewError(ErrCorruptCheckpoint, fmt.Sprintf("unsupported cursor schema_version %q", c.SchemaVersion))
	}
	if c.CursorID == "" || c.RunID == "" || c.ManifestID == "" || c.ManifestSHA256 == "" {
		return NewError(ErrCorruptCheckpoint, "cursor missing required identity fields")
	}
	if !ValidTimeAxis(c.TimeAxis) {
		return NewError(ErrCorruptCheckpoint, fmt.Sprintf("invalid cursor time_axis %q", c.TimeAxis))
	}
	if c.SpeedFactor < 0 {
		return NewError(ErrCorruptCheckpoint, "cursor speed_factor must be >= 0")
	}
	if c.SavedAt.IsZero() {
		return NewError(ErrCorruptCheckpoint, "cursor saved_at is required")
	}
	expected, err := ComputeCursorSHA256(c)
	if err != nil {
		return err
	}
	if c.CursorSHA256 != expected {
		return NewError(ErrCorruptCheckpoint, "cursor_sha256 integrity check failed")
	}
	return nil
}

// ChainStreamHash updates an incremental deterministic stream checksum with one delivered item.
// Because this is a pure fold over (prevHash, deliverySeq, kind, itemID/gapID, scheduledTS, payloadHash),
// pausing at any checkpoint and resuming produces the exact same final stream hash.
func ChainStreamHash(prevHash string, item DeliveredItem) string {
	if prevHash == "" {
		prevHash = GenesisHash
	}
	var payload string
	if item.Event != nil {
		payload = fmt.Sprintf("E|%d|%s|%d|%s|%s",
			item.DeliverySeq,
			item.Event.ID,
			item.Event.Ordinal,
			item.ScheduledTS.UTC().Format(time.RFC3339Nano),
			item.Event.RecordHash,
		)
	} else if item.Gap != nil {
		exp := "nil"
		if item.Gap.ExpectedSeq != nil {
			exp = fmt.Sprintf("%d", *item.Gap.ExpectedSeq)
		}
		obs := "nil"
		if item.Gap.ObservedSeq != nil {
			obs = fmt.Sprintf("%d", *item.Gap.ObservedSeq)
		}
		payload = fmt.Sprintf("G|%d|%s|%s|%s|%s|%s|%s|%s",
			item.DeliverySeq,
			item.Gap.GapID,
			item.Gap.Source,
			item.Gap.Instrument,
			item.Gap.Reason,
			exp,
			obs,
			item.ScheduledTS.UTC().Format(time.RFC3339Nano),
		)
	}
	sum := sha256.Sum256([]byte(prevHash + "|" + payload))
	return hex.EncodeToString(sum[:])
}

// ComputeGapID derives a deterministic GapID from immutable gap coordinates.
func ComputeGapID(source, instrument string, reason GapReason, ordinal uint64, startTS, endTS time.Time) string {
	raw := fmt.Sprintf("%s|%s|%s|%d|%s|%s",
		source, instrument, reason, ordinal,
		startTS.UTC().Format(time.RFC3339Nano),
		endTS.UTC().Format(time.RFC3339Nano),
	)
	sum := sha256.Sum256([]byte(raw))
	return "gap_" + hex.EncodeToString(sum[:10])
}
