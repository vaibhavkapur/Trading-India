package gateway

import (
	"bufio"
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"syscall"
	"time"

	_ "github.com/lib/pq"
)

// A journal has one writer for its lifetime. A receipt is private evidence on
// the synthetic broker's side of the simulated network boundary.
type Record struct {
	Event         *Event  `json:"event,omitempty"`
	ReceiptClient string  `json:"receipt_client,omitempty"`
	Receipt       *Report `json:"synthetic_receipt,omitempty"`
}
type Journal interface {
	Replay(func(Record) error) error
	Append(Record) error
	Close() error
}
type fileJournal struct{ f *os.File }

func OpenFile(root, mode string) (Journal, error) {
	if !modeValid(mode) {
		return nil, Invalid
	}
	dir := filepath.Join(root, mode)
	if e := os.MkdirAll(dir, 0700); e != nil {
		return nil, e
	}
	f, e := os.OpenFile(filepath.Join(dir, "journal.jsonl"), os.O_RDWR|os.O_APPEND|os.O_CREATE, 0600)
	if e != nil {
		return nil, e
	}
	if e = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); e != nil {
		f.Close()
		return nil, errors.New("journal already in use")
	}
	d, e := os.Open(dir)
	if e == nil {
		e = d.Sync()
		d.Close()
	}
	if e != nil {
		f.Close()
		return nil, e
	}
	return &fileJournal{f}, nil
}
func (j *fileJournal) Replay(apply func(Record) error) error {
	if _, e := j.f.Seek(0, 0); e != nil {
		return e
	}
	r := bufio.NewReaderSize(j.f, 32768)
	var committed int64
	for {
		line, e := r.ReadSlice('\n')
		if e == io.EOF {
			// A successful append always includes its newline. Discard only an
			// incomplete final write while holding the exclusive journal lock.
			if len(line) > 0 {
				if e = j.f.Truncate(committed); e != nil {
					return e
				}
				return j.f.Sync()
			}
			return nil
		}
		if e != nil {
			return e
		}
		var rec Record
		if e = decode(bytes.TrimSpace(line), &rec); e != nil {
			return fmt.Errorf("invalid record at offset %d", committed)
		}
		if e = apply(rec); e != nil {
			return e
		}
		committed += int64(len(line))
	}
}
func (j *fileJournal) Append(r Record) error {
	b, e := json.Marshal(r)
	if e != nil {
		return e
	}
	if len(b) >= 32768 {
		return Invalid
	}
	if _, e = j.f.Write(append(b, '\n')); e != nil {
		return e
	}
	return j.f.Sync()
}
func (j *fileJournal) Close() error { return j.f.Close() }

type pgJournal struct {
	db   *sql.DB
	conn *sql.Conn
	mode string
	next int64
}

func OpenPostgres(dsn, mode string) (Journal, error) {
	if !modeValid(mode) {
		return nil, Invalid
	}
	db, e := sql.Open("postgres", dsn)
	if e != nil {
		return nil, Unavailable
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	conn, e := db.Conn(ctx)
	if e != nil {
		db.Close()
		return nil, Unavailable
	}
	j := &pgJournal{db: db, conn: conn, mode: mode}
	ok := false
	defer func() {
		if !ok {
			j.Close()
		}
	}()
	var locked bool
	if e = conn.QueryRowContext(ctx, "SELECT pg_try_advisory_lock(715936, hashtext($1))", mode).Scan(&locked); e != nil || !locked {
		return nil, Unavailable
	}
	_, e = conn.ExecContext(ctx, `CREATE TABLE IF NOT EXISTS mbtg_journal_v1 (
 mode text NOT NULL, seq bigint NOT NULL, record jsonb NOT NULL, PRIMARY KEY(mode,seq))`)
	if e != nil {
		return nil, Unavailable
	}
	ok = true
	return j, nil
}
func (j *pgJournal) Replay(apply func(Record) error) error {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	rows, e := j.conn.QueryContext(ctx, "SELECT seq,record FROM mbtg_journal_v1 WHERE mode=$1 ORDER BY seq", j.mode)
	if e != nil {
		return Unavailable
	}
	defer rows.Close()
	j.next = 1
	for rows.Next() {
		var seq int64
		var b []byte
		var r Record
		if rows.Scan(&seq, &b) != nil || seq != j.next || decode(b, &r) != nil {
			return Invalid
		}
		if e = apply(r); e != nil {
			return e
		}
		j.next++
	}
	return rows.Err()
}
func (j *pgJournal) Append(r Record) error {
	b, e := json.Marshal(r)
	if e != nil {
		return e
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, e = j.conn.ExecContext(ctx, "INSERT INTO mbtg_journal_v1(mode,seq,record) VALUES ($1,$2,$3)", j.mode, j.next, string(b))
	if e != nil {
		return Unavailable
	}
	j.next++
	return nil
}
func (j *pgJournal) Close() error { j.conn.Close(); return j.db.Close() }
