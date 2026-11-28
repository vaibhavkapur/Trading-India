// Package audit is an append-only, hash-chained event log.
//
// Each event commits to the previous event's hash, so editing, reordering or
// deleting any line breaks verification from that point on. Payloads are
// redacted before they are hashed and written: tokens and secrets never reach
// the file.
package audit

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
)

const (
	hashDomain  = "atp-india.audit.v1"
	genesisHash = "0000000000000000000000000000000000000000000000000000000000000000"
	redacted    = "[REDACTED]"
)

// Event is one audit record.
type Event struct {
	Seq           int64           `json:"seq"`
	EventID       string          `json:"event_id"`
	TS            time.Time       `json:"ts"`
	CorrelationID string          `json:"correlation_id"`
	ProposalID    string          `json:"proposal_id,omitempty"`
	Actor         string          `json:"actor"`
	Type          string          `json:"type"`
	Payload       json.RawMessage `json:"payload"`
	PrevHash      string          `json:"prev_hash"`
	Hash          string          `json:"hash"`
}

// VerifyResult reports the state of the chain.
type VerifyResult struct {
	OK          bool   `json:"ok"`
	Events      int    `json:"events"`
	FirstBadSeq *int64 `json:"first_bad_seq"`
	Reason      string `json:"reason,omitempty"`
	HeadHash    string `json:"head_hash"`
}

// Filter selects events. Empty fields match everything.
type Filter struct {
	CorrelationID string
	ProposalID    string
	TypePrefix    string
}

// Log is safe for concurrent use.
type Log struct {
	mu       sync.Mutex
	path     string
	file     *os.File
	events   []Event
	lastHash string
}

func eventHash(e *Event) string {
	h := sha256.New()
	for _, part := range []string{
		hashDomain, e.PrevHash, strconv.FormatInt(e.Seq, 10), e.EventID,
		e.TS.UTC().Format(time.RFC3339Nano), e.CorrelationID, e.ProposalID, e.Actor, e.Type,
	} {
		h.Write([]byte(part))
		h.Write([]byte{'\n'})
	}
	h.Write(e.Payload)
	return hex.EncodeToString(h.Sum(nil))
}

func readEvents(path string) ([]Event, error) {
	f, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer f.Close()
	var events []Event
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 0, 64*1024), 8*1024*1024)
	line := 0
	for sc.Scan() {
		line++
		if len(bytes.TrimSpace(sc.Bytes())) == 0 {
			continue
		}
		var e Event
		if err := json.Unmarshal(sc.Bytes(), &e); err != nil {
			return events, fmt.Errorf("line %d is not a valid audit event: %w", line, err)
		}
		events = append(events, e)
	}
	return events, sc.Err()
}

func verify(events []Event, parseErr error) VerifyResult {
	res := VerifyResult{OK: true, Events: len(events), HeadHash: genesisHash}
	prev := genesisHash
	for i := range events {
		e := &events[i]
		bad := ""
		switch {
		case e.Seq != int64(i+1):
			bad = "sequence gap or reorder"
		case e.PrevHash != prev:
			bad = "prev_hash does not match the preceding event"
		case e.Hash != eventHash(e):
			bad = "event content does not match its hash"
		}
		if bad != "" {
			seq := e.Seq
			return VerifyResult{OK: false, Events: len(events), FirstBadSeq: &seq, Reason: bad, HeadHash: prev}
		}
		prev = e.Hash
	}
	res.HeadHash = prev
	if parseErr != nil {
		next := int64(len(events) + 1)
		return VerifyResult{OK: false, Events: len(events), FirstBadSeq: &next, Reason: parseErr.Error(), HeadHash: prev}
	}
	return res
}

// Open loads the log and verifies it. A broken chain is returned as an error
// alongside a usable Log, so the caller can keep serving reads for diagnosis
// while refusing writes.
func Open(path string) (*Log, VerifyResult, error) {
	events, parseErr := readEvents(path)
	res := verify(events, parseErr)
	f, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return nil, res, err
	}
	l := &Log{path: path, file: f, events: events, lastHash: res.HeadHash}
	if !res.OK {
		return l, res, fmt.Errorf("audit chain is broken at seq %d: %s", *res.FirstBadSeq, res.Reason)
	}
	return l, res, nil
}

// Close releases the file.
func (l *Log) Close() error {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.file.Close()
}

// Append redacts, hashes, writes and syncs one event. The event exists only
// if Append returns nil.
func (l *Log) Append(ts time.Time, correlationID, proposalID, actor, typ string, payload any) (Event, error) {
	body, err := Redact(payload)
	if err != nil {
		return Event{}, fmt.Errorf("audit payload: %w", err)
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	e := Event{
		Seq:           int64(len(l.events) + 1),
		TS:            ts.UTC(),
		CorrelationID: correlationID,
		ProposalID:    proposalID,
		Actor:         actor,
		Type:          typ,
		Payload:       body,
		PrevHash:      l.lastHash,
	}
	e.EventID = fmt.Sprintf("evt_%08d", e.Seq)
	e.Hash = eventHash(&e)
	line, err := contract.MarshalJSON(&e)
	if err != nil {
		return Event{}, err
	}
	if _, err := l.file.Write(append(line, '\n')); err != nil {
		return Event{}, err
	}
	if err := l.file.Sync(); err != nil {
		return Event{}, err
	}
	l.events = append(l.events, e)
	l.lastHash = e.Hash
	return e, nil
}

// Verify re-reads the file from disk, so tampering that happened while the
// process was running is detected too.
func (l *Log) Verify() VerifyResult {
	l.mu.Lock()
	defer l.mu.Unlock()
	events, parseErr := readEvents(l.path)
	res := verify(events, parseErr)
	if res.OK && len(events) != len(l.events) {
		n := int64(len(events) + 1)
		return VerifyResult{OK: false, Events: len(events), FirstBadSeq: &n,
			Reason: "the file holds a different number of events than were written", HeadHash: res.HeadHash}
	}
	return res
}

// Query returns matching events in order.
func (l *Log) Query(f Filter) []Event {
	l.mu.Lock()
	defer l.mu.Unlock()
	out := []Event{}
	for _, e := range l.events {
		if f.CorrelationID != "" && e.CorrelationID != f.CorrelationID {
			continue
		}
		if f.ProposalID != "" && e.ProposalID != f.ProposalID {
			continue
		}
		if f.TypePrefix != "" && !strings.HasPrefix(e.Type, f.TypePrefix) {
			continue
		}
		out = append(out, e)
	}
	return out
}

// Len is the number of events written.
func (l *Log) Len() int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return len(l.events)
}

// Head returns the sequence number and hash of the newest event, or zero and
// the genesis hash when the log is empty.
func (l *Log) Head() (seq int64, hash string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return int64(len(l.events)), l.lastHash
}

// HashAt returns the hash of the event with the given sequence number.
func (l *Log) HashAt(seq int64) (string, bool) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if seq < 1 || seq > int64(len(l.events)) {
		return "", false
	}
	return l.events[seq-1].Hash, true
}

var (
	sensitiveKey   = regexp.MustCompile(`(?i)(token|secret|password|passwd|authorization|api[_-]?key|credential|cookie|(^|_)otp($|_)|(^|_)pin$|(^|_)mac$|signature)`)
	sensitiveValue = regexp.MustCompile(`(?i)^(apv1\.[A-Za-z0-9_.:-]+\.[0-9a-f]{64}|bearer\s+\S+)$`)
)

func scrub(v any) any {
	switch t := v.(type) {
	case map[string]any:
		for k, child := range t {
			if sensitiveKey.MatchString(k) {
				t[k] = redacted
				continue
			}
			t[k] = scrub(child)
		}
		return t
	case []any:
		for i, child := range t {
			t[i] = scrub(child)
		}
		return t
	case string:
		if sensitiveValue.MatchString(strings.TrimSpace(t)) {
			return redacted
		}
		return t
	default:
		return v
	}
}

// Redact normalises a payload to compact JSON with sorted keys and replaces
// anything that looks like a credential. Numbers keep their exact digits.
func Redact(payload any) (json.RawMessage, error) {
	if payload == nil {
		return json.RawMessage(`{}`), nil
	}
	raw, err := contract.MarshalJSON(payload)
	if err != nil {
		return nil, err
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	var generic any
	if err := dec.Decode(&generic); err != nil {
		return nil, err
	}
	out, err := contract.MarshalJSON(scrub(generic))
	if err != nil {
		return nil, err
	}
	return out, nil
}
