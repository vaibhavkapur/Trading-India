package domain

import (
	"time"
)

// InstrumentRef is the fixture contract this project consumes from the
// NSE-BSE Instrument Master Service. Only the fields the benchmark needs are
// modelled; the price increment is fixed-point paise, never a float.
type InstrumentRef struct {
	InstrumentID string `json:"instrument_id"`
	Exchange     string `json:"exchange"`
	Segment      string `json:"segment"`
	Symbol       string `json:"symbol"`
	// TickSizePaise is the exchange price increment in paise.
	TickSizePaise int64 `json:"tick_size_paise"`
	// Synthetic marks generated instruments that do not exist on an exchange.
	Synthetic bool `json:"synthetic"`
	// EffectiveFrom and EffectiveTo (YYYY-MM-DD, inclusive, Asia/Kolkata
	// trading dates) bound the validity of the record; EffectiveTo may be "".
	EffectiveFrom string `json:"effective_from"`
	EffectiveTo   string `json:"effective_to,omitempty"`
	// BrokerKeys maps a broker to the identifiers its API needs. A broker
	// without an entry cannot be probed for this instrument.
	BrokerKeys map[BrokerID]map[string]string `json:"broker_keys"`
}

// InstrumentMaster is the versioned document holding instrument references.
type InstrumentMaster struct {
	SchemaVersion string          `json:"schema_version"`
	Source        string          `json:"source"`
	GeneratedAt   string          `json:"generated_at"`
	Instruments   []InstrumentRef `json:"instruments"`
}

const dateLayout = "2006-01-02"

// IST is Asia/Kolkata. India has no daylight saving, so a fixed zone is exact
// and avoids depending on a system time-zone database.
var IST = time.FixedZone("IST", 5*3600+30*60)

// Validate checks the document shape.
func (m InstrumentMaster) Validate() error {
	if m.SchemaVersion != SchemaInstrumentMaster {
		return EF(CodeUnsupportedSchema, "schema_version", "got %q, want %q", m.SchemaVersion, SchemaInstrumentMaster)
	}
	if len(m.Instruments) == 0 {
		return EF(CodeInvalidInput, "instruments", "must not be empty")
	}
	seen := map[string]bool{}
	for _, in := range m.Instruments {
		f := "instruments[" + in.InstrumentID + "]"
		if in.InstrumentID == "" || in.Exchange == "" || in.Segment == "" || in.Symbol == "" {
			return EF(CodeInvalidInput, f, "instrument_id, exchange, segment and symbol are required")
		}
		if seen[in.InstrumentID] {
			return EF(CodeInvalidInput, f, "duplicate instrument_id")
		}
		seen[in.InstrumentID] = true
		if in.TickSizePaise <= 0 {
			return EF(CodeInvalidInput, f+".tick_size_paise", "must be positive")
		}
		if _, err := time.ParseInLocation(dateLayout, in.EffectiveFrom, IST); err != nil {
			return EF(CodeInvalidInput, f+".effective_from", "want YYYY-MM-DD")
		}
		if in.EffectiveTo != "" {
			if _, err := time.ParseInLocation(dateLayout, in.EffectiveTo, IST); err != nil {
				return EF(CodeInvalidInput, f+".effective_to", "want YYYY-MM-DD")
			}
		}
		for b := range in.BrokerKeys {
			if !b.Valid() {
				return EF(CodeInvalidInput, f+".broker_keys", "unknown broker %q", b)
			}
		}
	}
	return nil
}

// Find returns the instrument with the given ID.
func (m InstrumentMaster) Find(id string) (InstrumentRef, error) {
	for _, in := range m.Instruments {
		if in.InstrumentID == id {
			return in, nil
		}
	}
	return InstrumentRef{}, EF(CodeInvalidInput, "instrument_id", "instrument %q is not in the instrument master", id)
}

// EffectiveAt fails with STALE_INPUT when the record does not cover the
// trading date of t.
func (in InstrumentRef) EffectiveAt(t time.Time) error {
	day := t.In(IST).Format(dateLayout)
	if day < in.EffectiveFrom {
		return EF(CodeStaleInput, "instrument_id", "instrument %s is effective from %s, run date is %s", in.InstrumentID, in.EffectiveFrom, day)
	}
	if in.EffectiveTo != "" && day > in.EffectiveTo {
		return EF(CodeStaleInput, "instrument_id", "instrument %s expired on %s, run date is %s", in.InstrumentID, in.EffectiveTo, day)
	}
	return nil
}

// KeysFor returns the identifiers of one broker or MISSING_CAPABILITY.
func (in InstrumentRef) KeysFor(b BrokerID) (map[string]string, error) {
	k, ok := in.BrokerKeys[b]
	if !ok || len(k) == 0 {
		return nil, EF(CodeMissingCapability, "instrument_id", "instrument %s has no identifiers for broker %s", in.InstrumentID, b)
	}
	return k, nil
}

// ScopeMarketDataRead is the only scope the benchmark needs.
const ScopeMarketDataRead = "market_data:read"

// AuthSession is the fixture contract this project consumes from the Broker
// Authentication Gateway. It describes a session; it never contains a token.
type AuthSession struct {
	Broker    BrokerID `json:"broker"`
	SessionID string   `json:"session_id"`
	IssuedAt  string   `json:"issued_at"`
	ExpiresAt string   `json:"expires_at"`
	Scopes    []string `json:"scopes"`
}

// AuthSessions is the versioned document holding sessions.
type AuthSessions struct {
	SchemaVersion string        `json:"schema_version"`
	Source        string        `json:"source"`
	Sessions      []AuthSession `json:"sessions"`
}

// Validate checks the document shape.
func (a AuthSessions) Validate() error {
	if a.SchemaVersion != SchemaAuthSessions {
		return EF(CodeUnsupportedSchema, "schema_version", "got %q, want %q", a.SchemaVersion, SchemaAuthSessions)
	}
	seen := map[BrokerID]bool{}
	for _, s := range a.Sessions {
		f := "sessions[" + string(s.Broker) + "]"
		if !s.Broker.Valid() {
			return EF(CodeInvalidInput, f, "unknown broker %q", s.Broker)
		}
		if seen[s.Broker] {
			return EF(CodeInvalidInput, f, "duplicate session")
		}
		seen[s.Broker] = true
		if s.SessionID == "" {
			return EF(CodeInvalidInput, f+".session_id", "required")
		}
		for _, name := range []struct{ field, v string }{{"issued_at", s.IssuedAt}, {"expires_at", s.ExpiresAt}} {
			if _, err := time.Parse(time.RFC3339, name.v); err != nil {
				return EF(CodeInvalidInput, f+"."+name.field, "want RFC 3339")
			}
		}
	}
	return nil
}

// UsableFor returns the session of broker b if it is valid for the whole
// interval [from, to] and grants market-data read access.
func (a AuthSessions) UsableFor(b BrokerID, from, to time.Time) (AuthSession, error) {
	for _, s := range a.Sessions {
		if s.Broker != b {
			continue
		}
		issued, _ := time.Parse(time.RFC3339, s.IssuedAt)
		expires, _ := time.Parse(time.RFC3339, s.ExpiresAt)
		if from.Before(issued) {
			return AuthSession{}, EF(CodeStaleInput, "sessions["+string(b)+"]", "session is not valid before %s", s.IssuedAt)
		}
		if to.After(expires) {
			return AuthSession{}, EF(CodeStaleInput, "sessions["+string(b)+"]", "session expires at %s, before the run ends", s.ExpiresAt)
		}
		for _, sc := range s.Scopes {
			if sc == ScopeMarketDataRead {
				return s, nil
			}
		}
		return AuthSession{}, EF(CodePermissionDenied, "sessions["+string(b)+"]", "session lacks scope %s", ScopeMarketDataRead)
	}
	return AuthSession{}, EF(CodeSourceUnavailable, "sessions["+string(b)+"]", "no auth session for broker %s", b)
}

// InsideCashSession reports whether [from, to] lies within one regular cash
// session, Monday to Friday 09:15-15:30 Asia/Kolkata. Exchange holidays and
// special sessions are not modelled.
func InsideCashSession(from, to time.Time) bool {
	f, t := from.In(IST), to.In(IST)
	if f.Format(dateLayout) != t.Format(dateLayout) {
		return false
	}
	if wd := f.Weekday(); wd == time.Saturday || wd == time.Sunday {
		return false
	}
	open := time.Date(f.Year(), f.Month(), f.Day(), 9, 15, 0, 0, IST)
	closeT := time.Date(f.Year(), f.Month(), f.Day(), 15, 30, 0, 0, IST)
	return !f.Before(open) && !t.After(closeT)
}
