package master

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
)

// A journal appends at an expected sequence. A competing writer forces a reread.
type Journal interface {
	Init(context.Context) error
	History(context.Context) ([]Snapshot, error)
	Append(context.Context, int, Snapshot) (bool, error)
}
type FileJournal string
type envelope struct {
	SHA     string          `json:"sha256"`
	Payload json.RawMessage `json:"payload"`
}

func pack(s Snapshot) []byte {
	b, _ := json.Marshal(s)
	out, _ := json.Marshal(envelope{digest(b), b})
	return out
}
func unpack(b []byte) (Snapshot, error) {
	var e envelope
	var s Snapshot
	if json.Unmarshal(b, &e) != nil || digest(e.Payload) != e.SHA || json.Unmarshal(e.Payload, &s) != nil || s.Schema != Version {
		return s, fail("SOURCE_UNAVAILABLE", "invalid journal entry or checksum")
	}
	return s, nil
}
func (f FileJournal) Init(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	return os.MkdirAll(string(f), 0700)
}

func (f FileJournal) History(ctx context.Context) ([]Snapshot, error) {
	entries, e := os.ReadDir(string(f))
	if errors.Is(e, os.ErrNotExist) {
		return nil, nil
	}
	if e != nil {
		return nil, fail("SOURCE_UNAVAILABLE", "journal directory unreadable")
	}
	var history []Snapshot
	for _, file := range entries {
		if !strings.HasSuffix(file.Name(), ".snapshot") {
			continue
		}
		if e := ctx.Err(); e != nil {
			return nil, e
		}
		if file.Name() != fmt.Sprintf("%012d.snapshot", len(history)+1) {
			return nil, fail("SOURCE_UNAVAILABLE", "journal sequence gap")
		}
		b, e := os.ReadFile(filepath.Join(string(f), file.Name()))
		if e != nil {
			return nil, fail("SOURCE_UNAVAILABLE", "journal read failed")
		}
		s, e := unpack(b)
		if e != nil {
			return nil, e
		}
		history = append(history, s)
	}
	return history, nil
}
func (f FileJournal) Append(ctx context.Context, n int, s Snapshot) (bool, error) {
	dir := string(f)
	if e := f.Init(ctx); e != nil {
		return false, e
	}
	tmp, e := os.CreateTemp(dir, ".stage-")
	if e != nil {
		return false, e
	}
	defer os.Remove(tmp.Name())
	_, e = tmp.Write(pack(s))
	if e == nil {
		e = tmp.Sync()
	}
	closeErr := tmp.Close()
	if e != nil {
		return false, e
	}
	if closeErr != nil {
		return false, closeErr
	}
	if e = ctx.Err(); e != nil {
		return false, e
	}
	e = os.Link(tmp.Name(), filepath.Join(dir, fmt.Sprintf("%012d.snapshot", n+1)))
	if errors.Is(e, os.ErrExist) {
		return false, nil
	}
	if e != nil {
		return false, e
	}
	d, e := os.Open(dir)
	if e != nil {
		return false, e
	}
	defer d.Close()
	return true, d.Sync()
}

// PGJournal uses the PostgreSQL client installed by the operator. libpq settings
// (including PGSERVICE and peer authentication) stay out of command arguments.
type PGJournal struct{ PSQL string }

func (p PGJournal) sql(ctx context.Context, q string) (string, error) {
	cmd := exec.CommandContext(ctx, p.PSQL, "-X", "-qAt", "--no-password", "-v", "ON_ERROR_STOP=1")
	cmd.Stdin = strings.NewReader(q)
	b, e := cmd.Output()
	if e != nil {
		return "", fail("SOURCE_UNAVAILABLE", "PostgreSQL operation failed; check connection, schema and permissions")
	}
	return strings.TrimSpace(string(b)), nil
}
func (p PGJournal) Init(ctx context.Context) error {
	_, e := p.sql(ctx, `CREATE TABLE IF NOT EXISTS im_fixture_journal_v1(seq bigint PRIMARY KEY CHECK(seq>0), entry text NOT NULL);`)
	return e
}
func (p PGJournal) History(ctx context.Context) ([]Snapshot, error) {
	data, e := p.sql(ctx, "SELECT seq, entry FROM im_fixture_journal_v1 ORDER BY seq")
	if e != nil || data == "" {
		return nil, e
	}
	lines := strings.Split(data, "\n")
	history := make([]Snapshot, 0, len(lines))
	for n, line := range lines {
		seq, entry, ok := strings.Cut(line, "|")
		if !ok || seq != fmt.Sprint(n+1) {
			return nil, fail("SOURCE_UNAVAILABLE", "PostgreSQL journal sequence gap")
		}
		s, e := unpack([]byte(entry))
		if e != nil {
			return nil, e
		}
		history = append(history, s)
	}
	return history, nil
}
func (p PGJournal) Append(ctx context.Context, n int, s Snapshot) (bool, error) {
	// Only generated integer and hex characters enter SQL.
	data := hex.EncodeToString(pack(s))
	out, e := p.sql(ctx, fmt.Sprintf("INSERT INTO im_fixture_journal_v1 VALUES (%d,convert_from(decode('%s','hex'),'UTF8')) ON CONFLICT (seq) DO NOTHING RETURNING seq", n+1, data))
	return out != "", e
}

type Change struct {
	Kind   string      `json:"kind"`
	Broker string      `json:"broker"`
	Token  string      `json:"token"`
	Before *Instrument `json:"before,omitempty"`
	After  *Instrument `json:"after,omitempty"`
}
type Review struct {
	Schema    int      `json:"schema_version"`
	Effective string   `json:"effective_date"`
	Revision  string   `json:"revision"`
	ReviewID  string   `json:"review_id"`
	Status    string   `json:"status"`
	Changes   []Change `json:"changes"`
}

func Diff(history []Snapshot, s Snapshot) (Review, error) {
	d := Review{Schema: Version, Effective: s.Effective, Revision: s.Revision, Status: "ready", Changes: []Change{}}
	var prev Snapshot
	if len(history) > 0 {
		prev = history[len(history)-1]
	}
	d.ReviewID = digest([]byte(prev.Revision + "/" + s.Revision))
	for _, h := range history {
		if h.Revision == s.Revision {
			d.Status = "unchanged"
			return d, nil
		}
	}
	if s.Effective <= prev.Effective {
		return d, fail("STALE_INPUT", "effective date must advance past the last accepted snapshot")
	}
	// The provider version is immutable within a broker namespace.
	for _, h := range history {
		for n, src := range h.Sources {
			incoming := s.Sources[n]
			if incoming.Version == src.Version && incoming.SHA != src.SHA {
				return d, invalid("source version already names different content")
			}
		}
	}
	type key struct{ broker, token string }
	old := map[key]Instrument{}
	next := map[key]Instrument{}
	for _, r := range prev.Rows {
		old[key{r.Broker, r.Token}] = r.Instrument
	}
	for _, r := range s.Rows {
		next[key{r.Broker, r.Token}] = r.Instrument
	}
	for k, i := range old {
		j, ok := next[k]
		delete(next, k)
		switch {
		case !ok:
			d.Changes = append(d.Changes, Change{"removed", k.broker, k.token, &i, nil})
		case i != j:
			kind := "changed"
			if i.ID != j.ID {
				kind = "reassigned"
			}
			d.Changes = append(d.Changes, Change{kind, k.broker, k.token, &i, &j})
		}
	}
	for k, i := range next {
		d.Changes = append(d.Changes, Change{"added", k.broker, k.token, nil, &i})
	}
	sort.Slice(d.Changes, func(i, j int) bool {
		a, b := d.Changes[i], d.Changes[j]
		if a.Broker == b.Broker {
			return a.Token < b.Token
		}
		return a.Broker < b.Broker
	})
	return d, nil
}
func Refresh(ctx context.Context, j Journal, s Snapshot, apply bool, reviewID string) (Review, error) {
	for {
		history, e := j.History(ctx)
		if e != nil {
			return Review{}, e
		}
		d, e := Diff(history, s)
		if e != nil || !apply || d.Status == "unchanged" {
			return d, e
		}
		if reviewID != "" && reviewID != d.ReviewID {
			return d, fail("STALE_INPUT", "review no longer matches snapshot and baseline")
		}
		ok, e := j.Append(ctx, len(history), s)
		if e != nil {
			return d, e
		}
		if ok {
			d.Status = "applied"
			return d, nil
		}
		if e = ctx.Err(); e != nil {
			return d, e
		}
	}
}
