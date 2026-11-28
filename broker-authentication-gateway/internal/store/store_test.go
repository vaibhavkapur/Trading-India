package store_test

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store/storetest"
)

func TestMemoryStoreConformance(t *testing.T) {
	storetest.Run(t, func(t *testing.T) store.Store { return store.NewMemoryFor(storetest.Mode) })
}

func openFile(t *testing.T, dir string, mode contract.Mode) store.Store {
	t.Helper()
	s, err := store.OpenFile(dir, mode)
	if err != nil {
		t.Fatalf("open file store: %v", err)
	}
	t.Cleanup(func() { _ = s.Close() })
	return s
}

func TestFileStoreConformance(t *testing.T) {
	storetest.Run(t, func(t *testing.T) store.Store { return openFile(t, t.TempDir(), storetest.Mode) })
}

func TestFileStoreSurvivesRestart(t *testing.T) {
	dir := t.TempDir()
	storetest.RunPersistence(t,
		func(t *testing.T) store.Store { return openFile(t, dir, storetest.Mode) },
		func(t *testing.T, old store.Store) store.Store {
			if err := old.Close(); err != nil {
				t.Fatal(err)
			}
			return openFile(t, dir, storetest.Mode)
		})
}

func TestFileStoreIsExclusive(t *testing.T) {
	dir := t.TempDir()
	first := openFile(t, dir, storetest.Mode)
	if _, err := store.OpenFile(dir, storetest.Mode); !contract.IsCode(err, contract.CodeConflict) {
		t.Fatalf("a second process opened a store that is in use: %v", err)
	}
	if err := first.Close(); err != nil {
		t.Fatal(err)
	}
	second, err := store.OpenFile(dir, storetest.Mode)
	if err != nil {
		t.Fatalf("store could not be reopened after close: %v", err)
	}
	_ = second.Close()
}

func TestFileStoreRefusesAnotherModesData(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	s := openFile(t, dir, contract.ModeSandbox)
	acct := contract.BrokerAccountRef{
		SchemaVersion: contract.SchemaBrokerAccountRef, ID: contract.AccountID(contract.BrokerUpstox, contract.ModeSandbox, "main"),
		Broker: contract.BrokerUpstox, Mode: contract.ModeSandbox, Label: "main", CreatedAt: storetest.Account(contract.BrokerUpstox, "x").CreatedAt,
	}
	if err := s.PutAccount(ctx, acct); err != nil {
		t.Fatal(err)
	}
	if err := s.Close(); err != nil {
		t.Fatal(err)
	}
	for _, m := range []contract.Mode{contract.ModeLiveReadOnly, contract.ModeFixture, contract.ModePaper} {
		if _, err := store.OpenFile(dir, m); !contract.IsCode(err, contract.CodeModeMismatch) {
			t.Fatalf("sandbox data opened as %s: %v", m, err)
		}
	}
	// Relabelling the file's mode does not help: the records inside still say
	// which mode they belong to.
	path := filepath.Join(dir, "state.json")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]json.RawMessage
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	relabelled := false
	for k, v := range doc {
		if strings.EqualFold(k, "mode") && string(v) == `"sandbox"` {
			doc[k] = json.RawMessage(`"live_read_only"`)
			relabelled = true
		}
	}
	if !relabelled {
		t.Fatal("state file has no top-level mode field; the test needs updating")
	}
	forged, _ := json.Marshal(doc)
	if err := os.WriteFile(path, forged, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := store.OpenFile(dir, contract.ModeLiveReadOnly); !contract.IsCode(err, contract.CodeModeMismatch) {
		t.Fatalf("relabelled sandbox data opened as live_read_only: %v", err)
	}
}

func TestFileStoreFilesArePrivate(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "data")
	s := openFile(t, dir, storetest.Mode)
	if err := s.PutAccount(context.Background(), storetest.Account(contract.BrokerDhan, "main")); err != nil {
		t.Fatal(err)
	}
	if _, err := s.AppendAudit(context.Background(), contract.AuditEvent{Action: "a", Outcome: "ok", Mode: storetest.Mode}); err != nil {
		t.Fatal(err)
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	if len(entries) < 2 {
		t.Fatalf("expected state and audit files, found %d entries", len(entries))
	}
	for _, e := range entries {
		info, _ := e.Info()
		if info.Mode().Perm()&0o077 != 0 {
			t.Errorf("%s has permissions %v; it must not be readable by other users", e.Name(), info.Mode().Perm())
		}
	}
	if info, _ := os.Stat(dir); info.Mode().Perm()&0o077 != 0 {
		t.Errorf("data directory has permissions %v", info.Mode().Perm())
	}
}

func TestFileStoreRejectsCorruptState(t *testing.T) {
	dir := t.TempDir()
	s := openFile(t, dir, storetest.Mode)
	if err := s.PutAccount(context.Background(), storetest.Account(contract.BrokerDhan, "main")); err != nil {
		t.Fatal(err)
	}
	_ = s.Close()
	if err := os.WriteFile(filepath.Join(dir, "state.json"), []byte(`{"truncated`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := store.OpenFile(dir, storetest.Mode); err == nil {
		t.Fatal("a corrupt state file was accepted; it must fail closed rather than start empty")
	}
}
