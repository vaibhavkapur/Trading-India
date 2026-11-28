package domain

import (
	"encoding/json"
	"testing"
	"time"
)

func ist(s string) time.Time {
	t, err := time.ParseInLocation("2006-01-02 15:04:05", s, IST)
	if err != nil {
		panic(err)
	}
	return t
}

func TestDurationJSONNeedsAUnit(t *testing.T) {
	var d Duration
	for in, want := range map[string]time.Duration{`"250ms"`: 250 * time.Millisecond, `"2s"`: 2 * time.Second, `"1m30s"`: 90 * time.Second, `"0s"`: 0} {
		if err := json.Unmarshal([]byte(in), &d); err != nil || d.D() != want {
			t.Errorf("%s: %v %v", in, d.D(), err)
		}
	}
	// A bare number would leave the unit to guesswork.
	for _, in := range []string{`250`, `2.5`, `"250"`, `"fast"`, `null2`, `true`} {
		if err := json.Unmarshal([]byte(in), &d); err == nil {
			t.Errorf("%s was accepted", in)
		}
	}
	out, _ := json.Marshal(Duration(1500 * time.Millisecond))
	if string(out) != `"1.5s"` {
		t.Errorf("marshal: %s", out)
	}
}

func restPlan() ProbePlan {
	return ProbePlan{
		SchemaVersion: SchemaProbePlan, ID: "rest-full", Endpoint: OpQuoteFull,
		Rate:    Rate{MaxRequests: 1, Per: Duration(5 * time.Second)},
		Window:  Window{Duration: Duration(10 * time.Minute), Warmup: Duration(20 * time.Second)},
		Timeout: Duration(2 * time.Second), Connection: ConnReuse,
	}
}

func streamPlan() ProbePlan {
	p := restPlan()
	p.ID, p.Endpoint, p.Connection = "ws-ticks", OpWSTicks, ""
	p.Stream = &StreamPlan{StaleAfter: Duration(3 * time.Second), BackoffInitial: Duration(time.Second), BackoffMax: Duration(8 * time.Second)}
	return p
}

func TestProbePlanValidate(t *testing.T) {
	if err := restPlan().Validate(); err != nil {
		t.Fatal(err)
	}
	if err := streamPlan().Validate(); err != nil {
		t.Fatal(err)
	}
	p := restPlan()
	if p.Slots() != 124 || p.Rate.Interval() != 5*time.Second {
		t.Fatalf("slots %d interval %s", p.Slots(), p.Rate.Interval())
	}
	// "2 per second" is one slot every 500 ms.
	p.Rate = Rate{MaxRequests: 2, Per: Duration(time.Second)}
	if p.Rate.Interval() != 500*time.Millisecond || p.Rate.PerSecond() != 2 {
		t.Fatalf("interval %s", p.Rate.Interval())
	}

	cases := []struct {
		name   string
		base   func() ProbePlan
		mutate func(*ProbePlan)
		want   ErrorCode
		field  string
	}{
		{"schema", restPlan, func(p *ProbePlan) { p.SchemaVersion = "probe_plan/v0" }, CodeUnsupportedSchema, "schema_version"},
		{"id", restPlan, func(p *ProbePlan) { p.ID = "Rest Full" }, CodeInvalidInput, "id"},
		{"empty id", restPlan, func(p *ProbePlan) { p.ID = "" }, CodeInvalidInput, "id"},
		{"write operation", restPlan, func(p *ProbePlan) { p.Endpoint = "place_order" }, CodeInvalidInput, "plan[rest-full].endpoint"},
		{"zero rate", restPlan, func(p *ProbePlan) { p.Rate.MaxRequests = 0 }, CodeInvalidInput, "plan[rest-full].rate.max_requests"},
		{"zero period", restPlan, func(p *ProbePlan) { p.Rate.Per = 0 }, CodeInvalidInput, "plan[rest-full].rate.per"},
		{"interval below the minimum", restPlan, func(p *ProbePlan) { p.Rate = Rate{MaxRequests: 1000, Per: Duration(time.Second)} }, CodeInvalidInput, "plan[rest-full].rate"},
		{"negative warmup", restPlan, func(p *ProbePlan) { p.Window.Warmup = -1 }, CodeInvalidInput, "plan[rest-full].window.warmup"},
		{"negative phase", restPlan, func(p *ProbePlan) { p.Phase = -1 }, CodeInvalidInput, "plan[rest-full].phase"},
		{"window shorter than a slot", restPlan, func(p *ProbePlan) { p.Window = Window{Duration: Duration(time.Second)} }, CodeInvalidInput, "plan[rest-full].window"},
		{"too many slots", restPlan, func(p *ProbePlan) { p.Window.Duration = Duration(1000000 * time.Hour) }, CodeInvalidInput, "plan[rest-full].window"},
		{"no timeout", restPlan, func(p *ProbePlan) { p.Timeout = 0 }, CodeInvalidInput, "plan[rest-full].timeout"},
		{"timeout too long", restPlan, func(p *ProbePlan) { p.Timeout = Duration(MaxProbeTimeout + 1) }, CodeInvalidInput, "plan[rest-full].timeout"},
		{"no connection policy", restPlan, func(p *ProbePlan) { p.Connection = "" }, CodeInvalidInput, "plan[rest-full].connection"},
		{"stream block on REST", restPlan, func(p *ProbePlan) { p.Stream = streamPlan().Stream }, CodeInvalidInput, "plan[rest-full].stream"},
		{"stream without block", streamPlan, func(p *ProbePlan) { p.Stream = nil }, CodeInvalidInput, "plan[ws-ticks].stream"},
		{"stream with connection policy", streamPlan, func(p *ProbePlan) { p.Connection = ConnFresh }, CodeInvalidInput, "plan[ws-ticks].connection"},
		{"stream without staleness", streamPlan, func(p *ProbePlan) { p.Stream.StaleAfter = 0 }, CodeInvalidInput, "plan[ws-ticks].stream.stale_after"},
		{"stream backoff inverted", streamPlan, func(p *ProbePlan) { p.Stream.BackoffMax = Duration(time.Millisecond) }, CodeInvalidInput, "plan[ws-ticks].stream.backoff"},
	}
	for _, tc := range cases {
		p := tc.base()
		if p.Stream != nil {
			s := *p.Stream
			p.Stream = &s
		}
		tc.mutate(&p)
		err := p.Validate()
		de, ok := err.(*Error)
		if !ok || de.Code != tc.want || de.Field != tc.field {
			t.Errorf("%s: got %v, want %s on %s", tc.name, err, tc.want, tc.field)
		}
	}
}

func TestSampleInvariants(t *testing.T) {
	src := int64(1_000)
	ok := Sample{SchemaVersion: SchemaSample, Broker: Groww, Operation: OpQuoteFull, Status: StatusOK, StartNs: 10, EndNs: 50, IntendedNs: 4,
		ObservedAtUnixNs: 1_300, SourceTsUnixNs: &src, SourceTsKind: SourceTsLastTradeTime}
	if err := ok.Validate(); err != nil {
		t.Fatal(err)
	}
	if ok.RTTNs() != 40 || ok.ScheduleLagNs() != 6 {
		t.Fatalf("rtt %d lag %d", ok.RTTNs(), ok.ScheduleLagNs())
	}
	if age, has := ok.QuoteAgeNs(); !has || age != 300 {
		t.Fatalf("age %d %v", age, has)
	}
	// No timestamp: no age. The zero returned alongside ok=false is not a value.
	none := ok
	none.SourceTsUnixNs, none.SourceTsKind = nil, SourceTsNone
	if _, has := none.QuoteAgeNs(); has {
		t.Fatal("an age was produced without a source timestamp")
	}
	// A local clock behind the source gives a negative age, kept as it is.
	behind := ok
	behind.ObservedAtUnixNs = 900
	if age, _ := behind.QuoteAgeNs(); age != -100 {
		t.Fatalf("age %d, want -100", age)
	}

	for name, mutate := range map[string]func(*Sample){
		"schema":                        func(s *Sample) { s.SchemaVersion = "sample/v2" },
		"broker":                        func(s *Sample) { s.Broker = "nse" },
		"operation":                     func(s *Sample) { s.Operation = "orders" },
		"status":                        func(s *Sample) { s.Status = "fine" },
		"negative slot":                 func(s *Sample) { s.Slot = -1 },
		"end before start":              func(s *Sample) { s.EndNs = 5 },
		"unknown kind":                  func(s *Sample) { s.SourceTsKind = "exchange_time" },
		"timestamp without kind":        func(s *Sample) { s.SourceTsKind = SourceTsNone },
		"invalid timestamp kept anyway": func(s *Sample) { s.SourceTsInvalid = true },
	} {
		s := ok
		mutate(&s)
		if err := s.Validate(); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestCoverageRatioIsUnknownWithoutSlots(t *testing.T) {
	if (Coverage{}).Ratio() != nil {
		t.Fatal("no scheduled slots must give an unknown ratio, not zero")
	}
	if r := (Coverage{ScheduledMeasured: 8, OK: 6}).Ratio(); r == nil || *r != 0.75 {
		t.Fatalf("ratio %v", r)
	}
}

// Effective dates are Asia/Kolkata trading dates, whatever zone the instant
// is expressed in.
func TestInstrumentEffectiveDatesUseIST(t *testing.T) {
	in := InstrumentRef{InstrumentID: "SYN-1", EffectiveFrom: "2026-01-01", EffectiveTo: "2026-06-30"}
	cases := []struct {
		at   time.Time
		want ErrorCode
	}{
		{ist("2026-01-01 00:00:00"), ""},
		// 31 December 23:59 IST is still 18:29 UTC on the 31st.
		{ist("2025-12-31 23:59:59"), CodeStaleInput},
		// 1 January 00:10 IST is 31 December 18:40 UTC: the IST date decides.
		{time.Date(2025, 12, 31, 18, 40, 0, 0, time.UTC), ""},
		{time.Date(2025, 12, 31, 18, 20, 0, 0, time.UTC), CodeStaleInput},
		{ist("2026-06-30 23:59:59"), ""},
		{ist("2026-07-01 00:00:00"), CodeStaleInput},
		// 30 June 20:00 UTC is already 1 July in India.
		{time.Date(2026, 6, 30, 20, 0, 0, 0, time.UTC), CodeStaleInput},
	}
	for _, tc := range cases {
		if got := CodeOf(in.EffectiveAt(tc.at)); got != tc.want {
			t.Errorf("%s: got %q, want %q", tc.at.Format(time.RFC3339), got, tc.want)
		}
	}
	in.EffectiveTo = ""
	if err := in.EffectiveAt(ist("2040-01-01 10:00:00")); err != nil {
		t.Errorf("open-ended record: %v", err)
	}
	if _, err := in.KeysFor(Zerodha); CodeOf(err) != CodeMissingCapability {
		t.Errorf("missing broker keys: %v", err)
	}
}

func TestInstrumentMasterValidate(t *testing.T) {
	good := func() InstrumentMaster {
		return InstrumentMaster{SchemaVersion: SchemaInstrumentMaster, Instruments: []InstrumentRef{{
			InstrumentID: "SYN-1", Exchange: "NSE", Segment: "CASH", Symbol: "SYNTHA", TickSizePaise: 5, Synthetic: true,
			EffectiveFrom: "2026-01-01", BrokerKeys: map[BrokerID]map[string]string{Zerodha: {"instrument_token": "1"}},
		}}}
	}
	if err := good().Validate(); err != nil {
		t.Fatal(err)
	}
	for name, tc := range map[string]struct {
		mutate func(*InstrumentMaster)
		want   ErrorCode
	}{
		"schema":         {func(m *InstrumentMaster) { m.SchemaVersion = "instrument_master/v2" }, CodeUnsupportedSchema},
		"empty":          {func(m *InstrumentMaster) { m.Instruments = nil }, CodeInvalidInput},
		"duplicate":      {func(m *InstrumentMaster) { m.Instruments = append(m.Instruments, m.Instruments[0]) }, CodeInvalidInput},
		"no symbol":      {func(m *InstrumentMaster) { m.Instruments[0].Symbol = "" }, CodeInvalidInput},
		"zero tick":      {func(m *InstrumentMaster) { m.Instruments[0].TickSizePaise = 0 }, CodeInvalidInput},
		"bad from":       {func(m *InstrumentMaster) { m.Instruments[0].EffectiveFrom = "01/01/2026" }, CodeInvalidInput},
		"bad to":         {func(m *InstrumentMaster) { m.Instruments[0].EffectiveTo = "2026-13-01" }, CodeInvalidInput},
		"unknown broker": {func(m *InstrumentMaster) { m.Instruments[0].BrokerKeys["nse"] = map[string]string{"a": "b"} }, CodeInvalidInput},
	} {
		m := good()
		tc.mutate(&m)
		if got := CodeOf(m.Validate()); got != tc.want {
			t.Errorf("%s: got %q, want %q", name, got, tc.want)
		}
	}
	if _, err := good().Find("SYN-2"); CodeOf(err) != CodeInvalidInput {
		t.Errorf("find: %v", err)
	}
}

func TestAuthSessions(t *testing.T) {
	a := AuthSessions{SchemaVersion: SchemaAuthSessions, Sessions: []AuthSession{
		// Issued at 06:00 IST and valid until 06:00 IST the next day, written with an offset.
		{Broker: Zerodha, SessionID: "s1", IssuedAt: "2026-11-27T06:00:00+05:30", ExpiresAt: "2026-11-28T06:00:00+05:30", Scopes: []string{ScopeMarketDataRead}},
		{Broker: Groww, SessionID: "s2", IssuedAt: "2026-11-27T00:30:00Z", ExpiresAt: "2026-11-28T00:30:00Z", Scopes: []string{"orders:write"}},
	}}
	if err := a.Validate(); err != nil {
		t.Fatal(err)
	}
	from, to := ist("2026-11-27 10:15:00"), ist("2026-11-27 10:25:00")
	if s, err := a.UsableFor(Zerodha, from, to); err != nil || s.SessionID != "s1" {
		t.Fatalf("usable session: %v", err)
	}
	for name, tc := range map[string]struct {
		b        BrokerID
		from, to time.Time
		want     ErrorCode
	}{
		"before issue":           {Zerodha, ist("2026-11-27 05:59:59"), to, CodeStaleInput},
		"expires during the run": {Zerodha, ist("2026-11-28 05:55:00"), ist("2026-11-28 06:00:01"), CodeStaleInput},
		// A session that can place orders but not read market data is no use.
		"wrong scope": {Groww, from, to, CodePermissionDenied},
		"no session":  {Upstox, from, to, CodeSourceUnavailable},
	} {
		if _, err := a.UsableFor(tc.b, tc.from, tc.to); CodeOf(err) != tc.want {
			t.Errorf("%s: got %v, want %s", name, err, tc.want)
		}
	}
	// The boundary instants themselves are inside the session.
	if _, err := a.UsableFor(Zerodha, ist("2026-11-27 06:00:00"), ist("2026-11-28 06:00:00")); err != nil {
		t.Errorf("boundaries: %v", err)
	}

	for name, mutate := range map[string]func(*AuthSessions){
		"schema":    func(a *AuthSessions) { a.SchemaVersion = "auth_sessions/v0" },
		"broker":    func(a *AuthSessions) { a.Sessions[0].Broker = "nse" },
		"duplicate": func(a *AuthSessions) { a.Sessions[1].Broker = Zerodha },
		"no id":     func(a *AuthSessions) { a.Sessions[0].SessionID = "" },
		"bad time":  func(a *AuthSessions) { a.Sessions[0].ExpiresAt = "tomorrow" },
	} {
		c := AuthSessions{SchemaVersion: a.SchemaVersion, Sessions: append([]AuthSession(nil), a.Sessions...)}
		mutate(&c)
		if err := c.Validate(); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

// Regular cash session: Monday to Friday, 09:15 to 15:30 Asia/Kolkata.
func TestInsideCashSession(t *testing.T) {
	cases := []struct {
		name     string
		from, to time.Time
		want     bool
	}{
		{"friday mid-session", ist("2026-11-27 10:15:00"), ist("2026-11-27 10:59:00"), true},
		{"exactly open to close", ist("2026-11-27 09:15:00"), ist("2026-11-27 15:30:00"), true},
		{"starts in the pre-open", ist("2026-11-27 09:14:59"), ist("2026-11-27 10:00:00"), false},
		{"runs past the close", ist("2026-11-27 15:00:00"), ist("2026-11-27 15:30:01"), false},
		{"saturday", ist("2026-11-28 10:15:00"), ist("2026-11-28 10:30:00"), false},
		{"sunday", ist("2026-11-29 10:15:00"), ist("2026-11-29 10:30:00"), false},
		{"spans two days", ist("2026-11-26 15:00:00"), ist("2026-11-27 09:30:00"), false},
		// 04:45 UTC is 10:15 IST: the same instant, written in UTC.
		{"utc instants", time.Date(2026, 11, 27, 4, 45, 0, 0, time.UTC), time.Date(2026, 11, 27, 5, 29, 0, 0, time.UTC), true},
		// 20:00 UTC Thursday is 01:30 IST Friday: outside.
		{"utc evening", time.Date(2026, 11, 26, 20, 0, 0, 0, time.UTC), time.Date(2026, 11, 26, 20, 30, 0, 0, time.UTC), false},
	}
	for _, tc := range cases {
		if got := InsideCashSession(tc.from, tc.to); got != tc.want {
			t.Errorf("%s: got %v", tc.name, got)
		}
	}
	// IST is a fixed +05:30 offset with no daylight saving.
	if _, off := time.Date(2026, 7, 1, 12, 0, 0, 0, IST).Zone(); off != 19800 {
		t.Errorf("IST offset %d", off)
	}
}

func TestErrorsCarryCodeAndField(t *testing.T) {
	err := EF(CodeStaleInput, "instrument_id", "expired on %s", "2025-12-31")
	if err.Error() != "STALE_INPUT: instrument_id: expired on 2025-12-31" || CodeOf(err) != CodeStaleInput {
		t.Errorf("%v", err)
	}
	if E(CodeInternal, "x").Error() != "INTERNAL: x" {
		t.Error("message without field")
	}
	if CodeOf(nil) != "" || CodeOf(json.Unmarshal([]byte("x"), new(int))) != "" {
		t.Error("foreign errors have no code")
	}
	for _, b := range AllBrokers() {
		if !b.Valid() {
			t.Errorf("%s", b)
		}
	}
	if got := SortBrokers([]BrokerID{Zerodha, Dhan, Upstox, Groww}); got[0] != Dhan || got[1] != Groww || got[2] != Upstox || got[3] != Zerodha {
		t.Errorf("sorted %v", got)
	}
	if BrokerID("angel").Valid() || Operation("place_order").Valid() || Status("").Valid() || !OpWSTicks.IsStream() || OpQuoteLTP.IsStream() {
		t.Error("identifier validation")
	}
}
