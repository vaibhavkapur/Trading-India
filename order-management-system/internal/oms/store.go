package oms

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"net/url"
	"path/filepath"
	"reflect"
	"strings"
	"time"

	_ "github.com/lib/pq"
	_ "github.com/mattn/go-sqlite3"
)

const schema = `
CREATE TABLE IF NOT EXISTS oms_lock (id INTEGER PRIMARY KEY);
INSERT INTO oms_lock VALUES(1) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS oms_baskets (id TEXT PRIMARY KEY, request_json TEXT NOT NULL, result_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS oms_orders (id TEXT PRIMARY KEY, revision BIGINT NOT NULL, view_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS oms_journal (oid TEXT NOT NULL, seq BIGINT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(oid,seq));
CREATE TABLE IF NOT EXISTS oms_receipts (kind TEXT NOT NULL, oid TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind,oid,id));
CREATE TABLE IF NOT EXISTS oms_outbox (oid TEXT NOT NULL, id TEXT NOT NULL, state TEXT NOT NULL, command_json TEXT NOT NULL, PRIMARY KEY(oid,id));
CREATE INDEX IF NOT EXISTS oms_work ON oms_outbox(state,oid,id);
`

type Store struct {
	db      *sql.DB
	Catalog Catalog
	Now     func() time.Time
	Backend string
}

func Open(ctx context.Context, file, postgres string) (*Store, error) {
	driver := "sqlite3"
	dsn := ""
	if postgres != "" {
		u, e := url.Parse(postgres)
		if e != nil || (u.Scheme != "postgres" && u.Scheme != "postgresql") || (u.Host == "" && !filepath.IsAbs(u.Query().Get("host"))) {
			return nil, Invalid
		}
		driver = "postgres"
		dsn = postgres
	} else {
		if file == "" {
			return nil, Invalid
		}
		abs, e := filepath.Abs(file)
		if e != nil {
			return nil, e
		}
		u := url.URL{Scheme: "file", Path: abs}
		dsn = u.String() + "?_busy_timeout=5000&_txlock=immediate&_journal_mode=WAL&_synchronous=FULL"
	}
	db, e := sql.Open(driver, dsn)
	if e != nil {
		return nil, e
	}
	db.SetMaxOpenConns(4)
	if _, e = db.ExecContext(ctx, schema); e != nil {
		db.Close()
		return nil, e
	}
	return &Store{db: db, Catalog: FixtureCatalog(), Now: time.Now, Backend: driver}, nil
}
func (s *Store) Close() error { return s.db.Close() }
func (s *Store) write(ctx context.Context, fn func(*sql.Tx) error) error {
	tx, e := s.db.BeginTx(ctx, nil)
	if e != nil {
		return e
	}
	defer tx.Rollback()
	// One serialization point also covers competing inserts and the queue limit.
	if _, e = tx.ExecContext(ctx, "UPDATE oms_lock SET id=1 WHERE id=1"); e != nil {
		return e
	}
	if e = fn(tx); e != nil {
		return e
	}
	return tx.Commit()
}

type reader interface {
	QueryRowContext(context.Context, string, ...any) *sql.Row
	QueryContext(context.Context, string, ...any) (*sql.Rows, error)
}

func fetch(ctx context.Context, q reader, id string) (Order, error) {
	var o Order
	var body string
	e := q.QueryRowContext(ctx, "SELECT view_json FROM oms_orders WHERE id=$1", id).Scan(&body)
	if errors.Is(e, sql.ErrNoRows) {
		return o, Missing
	}
	if e != nil {
		return o, e
	}
	e = json.Unmarshal([]byte(body), &o)
	return o, e
}
func (s *Store) Get(ctx context.Context, id string) (Order, error) { return fetch(ctx, s.db, id) }
func listJSON[T any](ctx context.Context, q reader, query string, args ...any) ([]T, error) {
	rows, e := q.QueryContext(ctx, query, args...)
	if e != nil {
		return nil, e
	}
	defer rows.Close()
	out := []T{}
	for rows.Next() {
		var item T
		var b string
		if e = rows.Scan(&b); e != nil {
			return nil, e
		}
		if e = json.Unmarshal([]byte(b), &item); e != nil {
			return nil, e
		}
		out = append(out, item)
	}
	return out, rows.Err()
}
func (s *Store) Orders(ctx context.Context) ([]Order, error) {
	return listJSON[Order](ctx, s.db, "SELECT view_json FROM oms_orders ORDER BY id")
}
func (s *Store) History(ctx context.Context, id string) ([]Entry, error) {
	if _, e := s.Get(ctx, id); e != nil {
		return nil, e
	}
	return listJSON[Entry](ctx, s.db, "SELECT body FROM oms_journal WHERE oid=$1 ORDER BY seq", id)
}
func jsonText(v any) string {
	b, e := json.Marshal(v)
	if e != nil {
		panic(e)
	}
	return string(b)
}
func receipt(ctx context.Context, tx *sql.Tx, kind, oid, id string, value any) (bool, error) {
	body := jsonText(value)
	var old string
	e := tx.QueryRowContext(ctx, "SELECT body FROM oms_receipts WHERE kind=$1 AND oid=$2 AND id=$3", kind, oid, id).Scan(&old)
	if e == nil {
		if old != body {
			return false, Conflict
		}
		return true, nil
	}
	if !errors.Is(e, sql.ErrNoRows) {
		return false, e
	}
	_, e = tx.ExecContext(ctx, "INSERT INTO oms_receipts VALUES($1,$2,$3,$4)", kind, oid, id, body)
	return false, e
}
func (s *Store) entry(o Order, source string) Entry {
	return Entry{Version: 1, Sequence: o.Revision + 1, OrderID: o.ID, Source: source, Mode: "fixture", Effective: Day, Ingested: s.Now().UTC()}
}
func appendEntry(ctx context.Context, tx *sql.Tx, o Order, e Entry) (Order, error) {
	next, err := fold(o, e)
	if err != nil {
		return o, err
	}
	e.Status = next.Status
	e.Cumulative = next.Cumulative
	if _, err = tx.ExecContext(ctx, "INSERT INTO oms_journal VALUES($1,$2,$3)", next.ID, next.Revision, jsonText(e)); err != nil {
		return o, err
	}
	_, err = tx.ExecContext(ctx, "INSERT INTO oms_orders VALUES($1,$2,$3) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,view_json=excluded.view_json", next.ID, next.Revision, jsonText(next))
	return next, err
}
func (s *Store) Submit(ctx context.Context, c Command) (Order, error) {
	if e := validateCommand(c); e != nil {
		return Order{}, e
	}
	var result Order
	err := s.write(ctx, func(tx *sql.Tx) error {
		var e error
		result, e = s.submitTx(ctx, tx, c)
		return e
	})
	return result, err
}
func (s *Store) submitTx(ctx context.Context, tx *sql.Tx, c Command) (Order, error) {
	dup, e := receipt(ctx, tx, "command", c.OrderID, c.ID, c)
	if e != nil {
		return Order{}, e
	}
	o, e := fetch(ctx, tx, c.OrderID)
	if e != nil && !(e == Missing && c.Action == "place") {
		return Order{}, e
	}
	if dup {
		return o, nil
	}
	ent := s.entry(o, "operator")
	ent.OrderID = c.OrderID
	ent.Command = &c
	if c.Action == "place" {
		initial, e := s.Catalog.newOrder(*c.Order, Day)
		if e != nil {
			return Order{}, e
		}
		ent.Initial = &initial
	}
	var count int
	if e = tx.QueryRowContext(ctx, "SELECT count(*) FROM oms_outbox WHERE state IN ('queued','claimed','uncertain','awaiting')").Scan(&count); e != nil {
		return Order{}, e
	}
	if count >= 1024 {
		return Order{}, Full
	}
	result, e := appendEntry(ctx, tx, o, ent)
	if e != nil {
		return Order{}, e
	}
	_, e = tx.ExecContext(ctx, "INSERT INTO oms_outbox VALUES($1,$2,'queued',$3)", c.OrderID, c.ID, jsonText(c))
	return result, e
}
func (s *Store) evidence(ctx context.Context, tx *sql.Tx, o Order, b Evidence) (Order, error) {
	dup, e := receipt(ctx, tx, "event", o.ID, b.ID, b)
	if e != nil || dup {
		return o, e
	}
	ent := s.entry(o, b.Source)
	ent.Evidence = &b
	var trade string
	if b.Fill != nil {
		trade = jsonText(struct {
			Fill
			Cumulative int64
		}{*b.Fill, *b.Cumulative})
		var original string
		err := tx.QueryRowContext(ctx, "SELECT body FROM oms_receipts WHERE kind='fill' AND oid=$1 AND id=$2", o.ID, b.Fill.ID).Scan(&original)
		switch {
		case err == nil && original == trade:
			return o, nil
		case err == nil:
			if b.Sequence <= o.BrokerSequence {
				return o, Stale
			}
			if b.Observed.In(ist).Format(time.DateOnly) != o.Effective {
				return o, Stale
			}
			ent.Issue = "conflicting_fill_identity"
		case !errors.Is(err, sql.ErrNoRows):
			return o, err
		}
	}
	next, e := appendEntry(ctx, tx, o, ent)
	if errors.Is(e, Conflict) && b.Sequence > o.BrokerSequence {
		ent.Issue = "conflicting_broker_evidence"
		next, e = appendEntry(ctx, tx, o, ent)
	}
	if e == nil && b.Fill != nil && ent.Issue == "" {
		_, e = tx.ExecContext(ctx, "INSERT INTO oms_receipts VALUES('fill',$1,$2,$3)", o.ID, b.Fill.ID, trade)
	}
	if e != nil {
		return o, e
	}
	if o.Pending != nil {
		state := ""
		switch {
		case next.Issue != "":
			state = "uncertain"
		case next.Pending == nil:
			state = "done"
		}
		if state != "" {
			_, e = tx.ExecContext(ctx, "UPDATE oms_outbox SET state=$1 WHERE oid=$2 AND id=$3", state, o.ID, o.Pending.ID)
		}
	}
	return next, e
}
func (s *Store) Ingest(ctx context.Context, b Evidence) (Order, error) {
	if e := validateEvidence(b); e != nil {
		return Order{}, e
	}
	b.Observed = b.Observed.UTC()
	var next Order
	e := s.write(ctx, func(tx *sql.Tx) error {
		o, e := fetch(ctx, tx, b.OrderID)
		if e != nil {
			return e
		}
		next, e = s.evidence(ctx, tx, o, b)
		return e
	})
	return next, e
}

type Work struct {
	OrderID string `json:"order_id"`
	ID      string `json:"request_id"`
	State   string `json:"state"`
}

func (s *Store) Outstanding(ctx context.Context) ([]Work, error) {
	rows, e := s.db.QueryContext(ctx, "SELECT oid,id,state FROM oms_outbox WHERE state<>'done' ORDER BY oid,id")
	if e != nil {
		return nil, e
	}
	defer rows.Close()
	out := []Work{}
	for rows.Next() {
		var w Work
		if e = rows.Scan(&w.OrderID, &w.ID, &w.State); e != nil {
			return nil, e
		}
		out = append(out, w)
	}
	return out, rows.Err()
}

// Claim commits before delivery. A restart exposes a claimed write for reconciliation.
func (s *Store) Claim(ctx context.Context) (*Command, error) {
	var hasWork int
	if err := s.db.QueryRowContext(ctx, "SELECT 1 FROM oms_outbox WHERE state='queued' LIMIT 1").Scan(&hasWork); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, nil
		}
		return nil, err
	}
	var c *Command
	e := s.write(ctx, func(tx *sql.Tx) error {
		var raw string
		e := tx.QueryRowContext(ctx, "SELECT command_json FROM oms_outbox WHERE state='queued' ORDER BY oid,id LIMIT 1").Scan(&raw)
		if errors.Is(e, sql.ErrNoRows) {
			return nil
		}
		if e != nil {
			return e
		}
		if e = json.Unmarshal([]byte(raw), &c); e != nil {
			return e
		}
		_, e = tx.ExecContext(ctx, "UPDATE oms_outbox SET state='claimed' WHERE oid=$1 AND id=$2", c.OrderID, c.ID)
		return e
	})
	return c, e
}
func (s *Store) Dispatch(ctx context.Context) (bool, error) {
	c, e := s.Claim(ctx)
	if e != nil || c == nil {
		return false, e
	}
	// The fixture gateway supplies an authoritative snapshot. Never claim this
	// command again if the process stops between the two transactions.
	e = s.write(ctx, func(tx *sql.Tx) error {
		o, e := fetch(ctx, tx, c.OrderID)
		if e != nil {
			return e
		}
		if o.Pending == nil || o.Pending.ID != c.ID || o.Issue != "" {
			return nil
		}
		seq := o.BrokerSequence + 1
		observed := Observation.Add(time.Millisecond)
		if o.Observed != nil {
			observed = o.Observed.Add(time.Millisecond)
		}
		b := Evidence{Version: 1, ID: fixtureAckID(c.ID), OrderID: o.ID, RequestID: c.ID, Source: "fixture_gateway", Sequence: seq, Observed: observed, Status: "OPEN", Cumulative: ptr(o.Confirmed)}
		if o.Confirmed > 0 {
			b.Status = "PARTIAL"
		}
		switch c.Action {
		case "cancel":
			b.Status = "CANCELED"
		case "amend":
			b.Applied = ptr(c.Amend.Quantity >= o.Confirmed)
			if c.Amend.Quantity == o.Confirmed {
				b.Status = "COMPLETE"
			}
		}
		_, e = s.evidence(ctx, tx, o, b)
		return e
	})
	return true, e
}
func (s *Store) Replay(ctx context.Context, repair bool) (int, error) {
	n := 0
	e := s.write(ctx, func(tx *sql.Tx) error {
		entries, e := listJSON[Entry](ctx, tx, "SELECT body FROM oms_journal ORDER BY oid,seq")
		if e != nil {
			return e
		}
		views := map[string]Order{}
		for _, entry := range entries {
			o, e := fold(views[entry.OrderID], entry)
			if e != nil {
				return e
			}
			if o.ID != entry.OrderID || o.Status != entry.Status || !reflect.DeepEqual(o.Cumulative, entry.Cumulative) {
				return Conflict
			}
			views[o.ID] = o
		}
		if repair {
			// A journal shorter than a persisted revision may itself be damaged.
			// Refuse to discard that evidence during startup or manual recovery.
			var ahead int
			if e = tx.QueryRowContext(ctx, "SELECT count(*) FROM oms_orders o WHERE o.revision > COALESCE((SELECT MAX(j.seq) FROM oms_journal j WHERE j.oid=o.id),0)").Scan(&ahead); e != nil {
				return e
			}
			if ahead != 0 {
				return Conflict
			}
			if _, e = tx.ExecContext(ctx, "DELETE FROM oms_orders"); e != nil {
				return e
			}
			for _, o := range views {
				if _, e = tx.ExecContext(ctx, "INSERT INTO oms_orders VALUES($1,$2,$3)", o.ID, o.Revision, jsonText(o)); e != nil {
					return e
				}
			}
		} else {
			stored, e := listJSON[Order](ctx, tx, "SELECT view_json FROM oms_orders")
			if e != nil {
				return e
			}
			if len(stored) != len(views) {
				return Conflict
			}
			for _, o := range stored {
				if !reflect.DeepEqual(o, views[o.ID]) {
					return Conflict
				}
			}
		}
		n = len(views)
		return nil
	})
	return n, e
}
func CheckMode(mode string) error {
	if mode != "" && strings.TrimSpace(mode) != "fixture" {
		return Denied
	}
	return nil
}
