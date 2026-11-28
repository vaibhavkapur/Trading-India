package contract

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"regexp"
	"strconv"
	"strings"
)

// TermsDomain versions the canonical form. Changing the set or order of
// hashed fields requires a new domain string.
const TermsDomain = "atp-india.terms.v1"

var (
	idPattern         = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$`)
	instrumentPattern = regexp.MustCompile(`^[A-Z]{2,8}:[A-Z0-9][A-Z0-9&_.-]{0,47}$`)
	symbolPattern     = regexp.MustCompile(`^[A-Z0-9][A-Z0-9&_.-]{0,47}$`)
	wordPattern       = regexp.MustCompile(`^[A-Z][A-Z0-9_]{0,23}$`)
	isinPattern       = regexp.MustCompile(`^[A-Z]{2}[A-Z0-9]{9}[0-9]$`)
	digestPattern     = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
)

// ValidID reports whether s is usable as an identifier in a canonical form.
func ValidID(s string) bool { return idPattern.MatchString(s) }

// ValidDigest reports whether s looks like "sha256:<64 hex>".
func ValidDigest(s string) bool { return digestPattern.MatchString(s) }

// Digest returns "sha256:<hex>" of b.
func Digest(b []byte) string {
	sum := sha256.Sum256(b)
	return "sha256:" + hex.EncodeToString(sum[:])
}

func orNone(s *string) string {
	if s == nil {
		return "none"
	}
	return *s
}

// TermsCanonical renders the hashed terms as newline-separated key=value
// pairs in a fixed order. ValidateProposal restricts every string value to a
// character set that excludes '\n' and '=', so the form is unambiguous. The
// Python implementation in atp_india.domain.hashing must match byte for byte;
// fixtures/contracts/terms_hash_vectors.json pins both.
func TermsCanonical(p *OrderProposal) string {
	limit := "none"
	if p.LimitPricePaise != nil {
		limit = strconv.FormatInt(*p.LimitPricePaise, 10)
	}
	lines := []string{
		TermsDomain,
		"proposal_id=" + p.ProposalID,
		"intent_id=" + p.IntentID,
		"account_id=" + p.AccountID,
		"principal_id=" + p.PrincipalID,
		"agent_id=" + p.AgentID,
		"mode=" + p.Mode,
		"instrument_key=" + p.Instrument.InstrumentKey,
		"exchange=" + p.Instrument.Exchange,
		"segment=" + p.Instrument.Segment,
		"symbol=" + p.Instrument.Symbol,
		"isin=" + orNone(p.Instrument.ISIN),
		"lot_size=" + strconv.FormatInt(p.Instrument.LotSize, 10),
		"tick_size_paise=" + strconv.FormatInt(p.Instrument.TickSizePaise, 10),
		"side=" + p.Side,
		"product=" + p.Product,
		"order_type=" + p.OrderType,
		"validity=" + p.Validity,
		"quantity=" + strconv.FormatInt(p.Quantity, 10),
		"limit_price_paise=" + limit,
		"notional_paise=" + strconv.FormatInt(p.NotionalPaise, 10),
		"reference_ltp_paise=" + strconv.FormatInt(p.ReferenceQuote.LTPPaise, 10),
		"reference_quote_ts_ms=" + strconv.FormatInt(p.ReferenceQuote.ExchangeTS.UnixMilli(), 10),
		"evidence_digest=" + p.EvidenceDigest,
		"supersedes=" + orNone(p.Supersedes),
		"expires_at_ms=" + strconv.FormatInt(p.ExpiresAt.UnixMilli(), 10),
	}
	return strings.Join(lines, "\n")
}

// ComputeTermsHash hashes every term that determines what would execute.
// Changing any of them yields a different hash, which is what invalidates an
// approval when a proposal changes.
func ComputeTermsHash(p *OrderProposal) string {
	return Digest([]byte(TermsCanonical(p)))
}

func oneOf(v string, allowed ...string) bool {
	for _, a := range allowed {
		if v == a {
			return true
		}
	}
	return false
}

func invalid(field, format string, args ...any) *Error {
	return E(http.StatusUnprocessableEntity, CodeInvalidField, format, args...).With("field", field)
}

// ValidateProposal checks structure only: schema version, identifier syntax,
// enumerations, arithmetic consistency and both digests. Business rules live
// in the policy package and produce a recorded DENY rather than an error.
func ValidateProposal(p *OrderProposal) *Error {
	if p.SchemaVersion != SchemaVersion {
		return E(http.StatusUnprocessableEntity, CodeSchemaUnsupported,
			"schema_version %q is not supported; this gate speaks %q", p.SchemaVersion, SchemaVersion)
	}
	ids := []struct{ name, value string }{
		{"proposal_id", p.ProposalID}, {"intent_id", p.IntentID}, {"correlation_id", p.CorrelationID},
		{"account_id", p.AccountID}, {"principal_id", p.PrincipalID}, {"agent_id", p.AgentID},
	}
	for _, id := range ids {
		if !idPattern.MatchString(id.value) {
			return invalid(id.name, "%s is missing or contains unsupported characters", id.name)
		}
	}
	if p.Supersedes != nil && !idPattern.MatchString(*p.Supersedes) {
		return invalid("supersedes", "supersedes contains unsupported characters")
	}
	if !oneOf(p.Mode, ModeFixture, ModePaper, ModeSandbox, ModeLiveReadOnly) {
		return invalid("mode", "mode %q is not a known execution mode", p.Mode)
	}

	in := p.Instrument
	if !instrumentPattern.MatchString(in.InstrumentKey) {
		return invalid("instrument.instrument_key", "instrument_key must look like EXCHANGE:SYMBOL")
	}
	if !wordPattern.MatchString(in.Exchange) || !wordPattern.MatchString(in.Segment) {
		return invalid("instrument", "exchange and segment are required")
	}
	if !symbolPattern.MatchString(in.Symbol) {
		return invalid("instrument.symbol", "symbol contains unsupported characters")
	}
	if in.InstrumentKey != in.Exchange+":"+in.Symbol {
		return invalid("instrument.instrument_key", "instrument_key does not match exchange and symbol")
	}
	if in.ISIN != nil && !isinPattern.MatchString(*in.ISIN) {
		return invalid("instrument.isin", "isin must be 12 characters or null")
	}
	if in.LotSize <= 0 || in.TickSizePaise <= 0 {
		return invalid("instrument", "lot_size and tick_size_paise must be positive")
	}

	if !oneOf(p.Side, SideBuy, SideSell) {
		return invalid("side", "side must be BUY or SELL")
	}
	if !oneOf(p.Product, ProductCNC, ProductMIS, ProductNRML) {
		return invalid("product", "product must be CNC, MIS or NRML")
	}
	if !oneOf(p.OrderType, OrderTypeLimit, OrderTypeMarket) {
		return invalid("order_type", "order_type must be LIMIT or MARKET")
	}
	if !oneOf(p.Validity, ValidityDay, ValidityIOC) {
		return invalid("validity", "validity must be DAY or IOC")
	}
	if !oneOf(p.PriceBasis, PriceBasisUserLimit, PriceBasisTouch, PriceBasisNone) {
		return invalid("price_basis", "price_basis is not recognised")
	}
	if p.Quantity <= 0 {
		return invalid("quantity", "quantity must be a positive whole number")
	}

	ref := p.ReferenceQuote
	if ref.BidPaise <= 0 || ref.AskPaise <= 0 || ref.LTPPaise <= 0 || ref.ExchangeTS.IsZero() {
		return invalid("reference_quote", "reference_quote must carry positive prices and an exchange timestamp")
	}

	// Notional is recomputed, never trusted. A market order has no limit, so
	// it is valued at the side of the book it would take.
	price := ref.AskPaise
	if p.Side == SideSell {
		price = ref.BidPaise
	}
	switch p.OrderType {
	case OrderTypeLimit:
		if p.LimitPricePaise == nil || *p.LimitPricePaise <= 0 {
			return invalid("limit_price_paise", "a LIMIT order needs a positive limit_price_paise")
		}
		price = *p.LimitPricePaise
	case OrderTypeMarket:
		if p.LimitPricePaise != nil {
			return invalid("limit_price_paise", "a MARKET order must not carry a limit price")
		}
	}
	notional, ok := MulCheck(p.Quantity, price)
	if !ok {
		return invalid("notional_paise", "quantity times price overflows")
	}
	if p.NotionalPaise != notional {
		return E(http.StatusUnprocessableEntity, CodeNotionalMismatch,
			"notional_paise is %d but quantity x price is %d", p.NotionalPaise, notional)
	}

	if p.CreatedAt.IsZero() || p.ExpiresAt.IsZero() || !p.ExpiresAt.After(p.CreatedAt) {
		return invalid("expires_at", "expires_at must be after created_at")
	}

	if len(p.Evidence) == 0 || !json.Valid(p.Evidence) || bytes.Equal(bytes.TrimSpace(p.Evidence), []byte("null")) {
		return invalid("evidence", "evidence is required")
	}
	if !digestPattern.MatchString(p.EvidenceDigest) {
		return invalid("evidence_digest", "evidence_digest must be sha256:<hex>")
	}
	if got := Digest(p.Evidence); got != p.EvidenceDigest {
		return E(http.StatusUnprocessableEntity, CodeEvidenceDigest,
			"evidence_digest does not match the evidence that was sent")
	}
	if got := ComputeTermsHash(p); got != p.TermsHash {
		return E(http.StatusUnprocessableEntity, CodeTermsHashMismatch,
			"terms_hash does not match the proposal's terms").With("expected", got)
	}
	return nil
}
