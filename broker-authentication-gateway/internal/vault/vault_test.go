package vault

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

var ctx = context.Background()

const payload = "synthetic-access-token-0123456789abcdef"

func keyFile(t testing.TB) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "vault.key")
	if err := WriteKeyFile(p); err != nil {
		t.Fatal(err)
	}
	return p
}

func mustOpen(t testing.TB, dir string, mode contract.Mode, src KeySource) *File {
	t.Helper()
	v, err := Open(dir, mode, src, nil)
	if err != nil {
		t.Fatalf("open vault: %v", err)
	}
	return v
}

func readHeader(t testing.TB, path string) fileHeader {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var h fileHeader
	if err := json.Unmarshal(raw, &h); err != nil {
		t.Fatal(err)
	}
	return h
}

func writeHeader(t testing.TB, path string, h fileHeader) {
	t.Helper()
	raw, _ := json.Marshal(h)
	if err := os.WriteFile(path, raw, 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestRoundTripAndPersistence(t *testing.T) {
	dir, key := t.TempDir(), keyFile(t)
	at := time.Date(2026, 11, 30, 4, 0, 0, 0, time.UTC)
	v, err := Open(dir, contract.ModeFixture, KeySource{KeyFile: key}, func() time.Time { return at })
	if err != nil {
		t.Fatal(err)
	}
	if v.Mode() != contract.ModeFixture || !strings.HasPrefix(v.Kind(), "encrypted-file/") {
		t.Fatalf("mode %q kind %q", v.Mode(), v.Kind())
	}
	if _, err := v.Get(ctx, "tok_1"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("missing record: %v", err)
	}
	if err := v.Put(ctx, "tok_1", []byte(payload)); err != nil {
		t.Fatal(err)
	}
	if err := v.Put(ctx, "tok_2", []byte{}); err != nil {
		t.Fatal(err)
	}
	if err := v.Put(ctx, "tok_1", []byte(payload+"-v2")); err != nil { // overwrite
		t.Fatal(err)
	}
	for _, id := range []string{"", "\x00check"} {
		if err := v.Put(ctx, id, []byte("x")); !contract.IsCode(err, contract.CodeInvalidInput) {
			t.Errorf("Put(%q) = %v; reserved IDs must be refused", id, err)
		}
	}

	// Reopen, as after a restart.
	v2 := mustOpen(t, dir, contract.ModeFixture, KeySource{KeyFile: key})
	got, err := v2.Get(ctx, "tok_1")
	if err != nil || string(got) != payload+"-v2" {
		t.Fatalf("Get after reopen = %q, %v", got, err)
	}
	if got, err := v2.Get(ctx, "tok_2"); err != nil || len(got) != 0 {
		t.Fatalf("empty payload = %q, %v", got, err)
	}
	if n, _ := v2.Len(ctx); n != 2 {
		t.Fatalf("Len = %d", n)
	}
	if h := readHeader(t, v2.path); !h.Records["tok_1"].StoredAt.Equal(at) {
		t.Errorf("stored_at = %v", h.Records["tok_1"].StoredAt)
	}
	if err := v2.Delete(ctx, "tok_1"); err != nil {
		t.Fatal(err)
	}
	if err := v2.Delete(ctx, "tok_1"); err != nil {
		t.Fatalf("deleting a missing record: %v", err)
	}
	v3 := mustOpen(t, dir, contract.ModeFixture, KeySource{KeyFile: key})
	if _, err := v3.Get(ctx, "tok_1"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("deleted record came back after reopen: %v", err)
	}
}

func TestFileHoldsNoPlaintext(t *testing.T) {
	dir := t.TempDir()
	v := mustOpen(t, dir, contract.ModeFixture, KeySource{KeyFile: keyFile(t)})
	if err := v.Put(ctx, "tok_1", []byte(payload)); err != nil {
		t.Fatal(err)
	}
	if err := v.Put(ctx, "tok_2", []byte(payload)); err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(v.path)
	for _, needle := range []string{payload, base64.StdEncoding.EncodeToString([]byte(payload)), base64.RawURLEncoding.EncodeToString([]byte(payload))} {
		if bytes.Contains(raw, []byte(needle)) {
			t.Fatalf("vault file contains the payload in the clear")
		}
	}
	// The same plaintext under two IDs must not produce related ciphertexts.
	h := readHeader(t, v.path)
	a, b := h.Records["tok_1"], h.Records["tok_2"]
	if a.Nonce == b.Nonce || a.Ciphertext == b.Ciphertext {
		t.Fatal("two records share a nonce or ciphertext")
	}
	info, _ := os.Stat(v.path)
	if info.Mode().Perm() != 0o600 {
		t.Errorf("vault file permissions = %v", info.Mode().Perm())
	}
	entries, _ := os.ReadDir(dir)
	for _, e := range entries {
		if strings.Contains(e.Name(), ".tmp-") {
			t.Errorf("temporary file left behind: %s", e.Name())
		}
	}
}

func TestWrongKeyIsRejected(t *testing.T) {
	dir := t.TempDir()
	v := mustOpen(t, dir, contract.ModeFixture, KeySource{KeyFile: keyFile(t)})
	if err := v.Put(ctx, "tok_1", []byte(payload)); err != nil {
		t.Fatal(err)
	}
	if _, err := Open(dir, contract.ModeFixture, KeySource{KeyFile: keyFile(t)}, nil); !contract.IsCode(err, contract.CodeVault) || !strings.Contains(err.Error(), "wrong key") {
		t.Fatalf("a different key opened the vault: %v", err)
	}
	// A key-file vault cannot be opened with a passphrase, and vice versa.
	if _, err := Open(dir, contract.ModeFixture, KeySource{Passphrase: "synthetic-passphrase-123"}, nil); !contract.IsCode(err, contract.CodeVault) {
		t.Fatalf("a passphrase opened a key-file vault: %v", err)
	}
}

// The property behind "a sandbox token cannot authenticate live requests" at
// the storage layer: even with the same key file, a record sealed for one mode
// cannot be read in another.
func TestRecordsAreBoundToModeAndID(t *testing.T) {
	dir, key := t.TempDir(), keyFile(t)
	sandbox := mustOpen(t, dir, contract.ModeSandbox, KeySource{KeyFile: key})
	if err := sandbox.Put(ctx, "tok_1", []byte(payload)); err != nil {
		t.Fatal(err)
	}
	if err := sandbox.Put(ctx, "tok_2", []byte("synthetic-other-token")); err != nil {
		t.Fatal(err)
	}
	live := mustOpen(t, dir, contract.ModeLiveReadOnly, KeySource{KeyFile: key})
	if sandbox.path == live.path {
		t.Fatal("two modes share a vault file")
	}

	t.Run("relabelled file", func(t *testing.T) {
		h := readHeader(t, sandbox.path)
		h.Mode = contract.ModeLiveReadOnly
		forged := filepath.Join(t.TempDir(), "vault-live_read_only.json")
		writeHeader(t, forged, h)
		if _, err := Open(filepath.Dir(forged), contract.ModeLiveReadOnly, KeySource{KeyFile: key}, nil); err == nil {
			t.Fatal("a sandbox vault relabelled as live_read_only was opened")
		}
	})
	t.Run("opened as another mode", func(t *testing.T) {
		d := t.TempDir()
		raw, _ := os.ReadFile(sandbox.path)
		if err := os.WriteFile(filepath.Join(d, "vault-live_read_only.json"), raw, 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := Open(d, contract.ModeLiveReadOnly, KeySource{KeyFile: key}, nil); !contract.IsCode(err, contract.CodeModeMismatch) {
			t.Fatalf("got %v, want MODE_MISMATCH", err)
		}
	})
	t.Run("record copied into the live vault", func(t *testing.T) {
		sh, lh := readHeader(t, sandbox.path), readHeader(t, live.path)
		lh.Records["tok_1"] = sh.Records["tok_1"]
		writeHeader(t, live.path, lh)
		reopened := mustOpen(t, dir, contract.ModeLiveReadOnly, KeySource{KeyFile: key})
		if got, err := reopened.Get(ctx, "tok_1"); !contract.IsCode(err, contract.CodeVault) {
			t.Fatalf("a sandbox record was readable from the live vault: %q, %v", got, err)
		}
	})
	t.Run("record moved to another ID", func(t *testing.T) {
		h := readHeader(t, sandbox.path)
		h.Records["tok_1"], h.Records["tok_2"] = h.Records["tok_2"], h.Records["tok_1"]
		writeHeader(t, sandbox.path, h)
		reopened := mustOpen(t, dir, contract.ModeSandbox, KeySource{KeyFile: key})
		if got, err := reopened.Get(ctx, "tok_1"); !contract.IsCode(err, contract.CodeVault) {
			t.Fatalf("a record swapped between IDs was readable: %q, %v", got, err)
		}
	})
}

func TestTamperingIsDetected(t *testing.T) {
	dir, key := t.TempDir(), keyFile(t)
	v := mustOpen(t, dir, contract.ModeFixture, KeySource{KeyFile: key})
	if err := v.Put(ctx, "tok_1", []byte(payload)); err != nil {
		t.Fatal(err)
	}
	original := readHeader(t, v.path)
	flip := func(s string) string {
		b, _ := base64.StdEncoding.DecodeString(s)
		b[len(b)/2] ^= 0x01
		return base64.StdEncoding.EncodeToString(b)
	}
	recordCases := map[string]func(*sealed){
		"ciphertext bit flip": func(r *sealed) { r.Ciphertext = flip(r.Ciphertext) },
		"nonce bit flip":      func(r *sealed) { r.Nonce = flip(r.Nonce) },
		"truncated":           func(r *sealed) { r.Ciphertext = r.Ciphertext[:8] },
		"not base64":          func(r *sealed) { r.Ciphertext = "***" },
		"short nonce":         func(r *sealed) { r.Nonce = base64.StdEncoding.EncodeToString([]byte("abc")) },
	}
	for name, mutate := range recordCases {
		t.Run(name, func(t *testing.T) {
			h := original
			h.Records = map[string]sealed{}
			rec := original.Records["tok_1"]
			mutate(&rec)
			h.Records["tok_1"] = rec
			writeHeader(t, v.path, h)
			re := mustOpen(t, dir, contract.ModeFixture, KeySource{KeyFile: key})
			if got, err := re.Get(ctx, "tok_1"); !contract.IsCode(err, contract.CodeVault) {
				t.Fatalf("tampered record was accepted: %q, %v", got, err)
			}
		})
	}
	fileCases := map[string]func(*fileHeader){
		"schema":       func(h *fileHeader) { h.Schema = "bag.vault/v0" },
		"check":        func(h *fileHeader) { h.Check = "no-separator" },
		"salt":         func(h *fileHeader) { h.KDF.Salt = "AAAA" },
		"salt swapped": func(h *fileHeader) { h.KDF.Salt = base64.StdEncoding.EncodeToString(bytes.Repeat([]byte{7}, 16)) },
	}
	for name, mutate := range fileCases {
		t.Run("header "+name, func(t *testing.T) {
			h := original
			mutate(&h)
			writeHeader(t, v.path, h)
			if _, err := Open(dir, contract.ModeFixture, KeySource{KeyFile: key}, nil); !contract.IsCode(err, contract.CodeVault) {
				t.Fatalf("tampered header was accepted: %v", err)
			}
		})
	}
	t.Run("not JSON", func(t *testing.T) {
		if err := os.WriteFile(v.path, []byte("{"), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := Open(dir, contract.ModeFixture, KeySource{KeyFile: key}, nil); !contract.IsCode(err, contract.CodeVault) {
			t.Fatalf("corrupt file was accepted: %v", err)
		}
	})
}

func TestPermissionsAreEnforced(t *testing.T) {
	dir, key := t.TempDir(), keyFile(t)
	v := mustOpen(t, dir, contract.ModeFixture, KeySource{KeyFile: key})
	for _, perm := range []os.FileMode{0o640, 0o604, 0o644, 0o660} {
		if err := os.Chmod(v.path, perm); err != nil {
			t.Fatal(err)
		}
		if _, err := Open(dir, contract.ModeFixture, KeySource{KeyFile: key}, nil); !contract.IsCode(err, contract.CodeVault) {
			t.Errorf("vault file with permissions %v was accepted: %v", perm, err)
		}
	}
	_ = os.Chmod(v.path, 0o600)
	if err := os.Chmod(key, 0o644); err != nil {
		t.Fatal(err)
	}
	_, err := Open(dir, contract.ModeFixture, KeySource{KeyFile: key}, nil)
	if !contract.IsCode(err, contract.CodeVault) || !strings.Contains(err.Error(), "chmod 600") {
		t.Fatalf("a world-readable key file was accepted: %v", err)
	}
}

func TestKeySourceValidation(t *testing.T) {
	dir := t.TempDir()
	write := func(content string) string {
		p := filepath.Join(t.TempDir(), "k.key")
		if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	good := keyFile(t)
	cases := []struct {
		name string
		src  KeySource
		want contract.Code
	}{
		{"none", KeySource{}, contract.CodeConfigInvalid},
		{"both", KeySource{KeyFile: good, Passphrase: "synthetic-passphrase-123"}, contract.CodeConfigInvalid},
		{"missing key file", KeySource{KeyFile: filepath.Join(dir, "absent.key")}, contract.CodeVault},
		{"short passphrase", KeySource{Passphrase: "short"}, contract.CodeConfigInvalid},
		{"key not base64", KeySource{KeyFile: write("not base64 at all!")}, contract.CodeConfigInvalid},
		{"key too short", KeySource{KeyFile: write(base64.StdEncoding.EncodeToString(make([]byte, 16)))}, contract.CodeConfigInvalid},
		{"key too long", KeySource{KeyFile: write(base64.StdEncoding.EncodeToString(make([]byte, 64)))}, contract.CodeConfigInvalid},
		{"empty key file", KeySource{KeyFile: write("")}, contract.CodeConfigInvalid},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if _, err := Open(dir, contract.ModeFixture, c.src, nil); !contract.IsCode(err, c.want) {
				t.Fatalf("got %v, want %s", err, c.want)
			}
		})
	}
	if _, err := Open(dir, "live", KeySource{KeyFile: good}, nil); !contract.IsCode(err, contract.CodeConfigInvalid) {
		t.Fatalf("unknown mode: %v", err)
	}
	if entries, _ := os.ReadDir(dir); len(entries) != 0 {
		t.Errorf("a failed open left %d files behind", len(entries))
	}
	// The error for a bad key never echoes the key material.
	p := write("c3ludGhldGljLWtleS1tYXRlcmlhbA==")
	_, err := Open(dir, contract.ModeFixture, KeySource{KeyFile: p}, nil)
	if err == nil || strings.Contains(err.Error(), "c3ludGhldGlj") {
		t.Fatalf("error exposes key material: %v", err)
	}
}

func TestPassphraseVault(t *testing.T) {
	dir := t.TempDir()
	src := KeySource{Passphrase: "synthetic-passphrase-123", Iterations: 1000} // low work factor to keep the test fast
	v := mustOpen(t, dir, contract.ModePaper, src)
	if err := v.Put(ctx, "tok_1", []byte(payload)); err != nil {
		t.Fatal(err)
	}
	h := readHeader(t, v.path)
	if h.KDF.Name != kdfPassphrase || h.KDF.Iterations != 1000 {
		t.Fatalf("kdf = %+v", h.KDF)
	}
	// Reopening uses the stored work factor, whatever the caller passes.
	re := mustOpen(t, dir, contract.ModePaper, KeySource{Passphrase: src.Passphrase})
	if got, err := re.Get(ctx, "tok_1"); err != nil || string(got) != payload {
		t.Fatalf("Get = %q, %v", got, err)
	}
	if _, err := Open(dir, contract.ModePaper, KeySource{Passphrase: "synthetic-passphrase-124"}, nil); !contract.IsCode(err, contract.CodeVault) {
		t.Fatalf("wrong passphrase: %v", err)
	}
	h.KDF.Iterations = 0
	writeHeader(t, v.path, h)
	if _, err := Open(dir, contract.ModePaper, KeySource{Passphrase: src.Passphrase}, nil); !contract.IsCode(err, contract.CodeVault) {
		t.Fatalf("a zero work factor was accepted: %v", err)
	}
}

func TestDefaultWorkFactor(t *testing.T) {
	if DefaultPBKDF2Iterations < 600_000 {
		t.Fatalf("default PBKDF2 work factor is %d", DefaultPBKDF2Iterations)
	}
	if testing.Short() {
		t.Skip("derives a key at the full work factor")
	}
	v := mustOpen(t, t.TempDir(), contract.ModeFixture, KeySource{Passphrase: "synthetic-passphrase-123"})
	if h := readHeader(t, v.path); h.KDF.Iterations != DefaultPBKDF2Iterations {
		t.Fatalf("new vault uses %d iterations", h.KDF.Iterations)
	}
}

func TestWriteKeyFile(t *testing.T) {
	p := filepath.Join(t.TempDir(), "nested", "vault.key")
	if err := WriteKeyFile(p); err != nil {
		t.Fatal(err)
	}
	first, _ := os.ReadFile(p)
	info, _ := os.Stat(p)
	if info.Mode().Perm() != 0o600 {
		t.Errorf("key file permissions = %v", info.Mode().Perm())
	}
	key, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(first)))
	if err != nil || len(key) != KeySize {
		t.Fatalf("key file content is not a %d-byte key", KeySize)
	}
	// Overwriting a key would make every stored token unreadable.
	if err := WriteKeyFile(p); !contract.IsCode(err, contract.CodeConflict) {
		t.Fatalf("overwrote an existing key: %v", err)
	}
	if again, _ := os.ReadFile(p); !bytes.Equal(first, again) {
		t.Fatal("key file changed")
	}
	a, _ := GenerateKey()
	b, _ := GenerateKey()
	if a == b {
		t.Fatal("GenerateKey returned the same key twice")
	}
}

func TestConcurrentUse(t *testing.T) {
	v := mustOpen(t, t.TempDir(), contract.ModeFixture, KeySource{KeyFile: keyFile(t)})
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			id := fmt.Sprintf("tok_%d", i)
			for j := 0; j < 10; j++ {
				want := fmt.Sprintf("synthetic-%d-%d", i, j)
				if err := v.Put(ctx, id, []byte(want)); err != nil {
					t.Error(err)
					return
				}
				if got, err := v.Get(ctx, id); err != nil || string(got) != want {
					t.Errorf("Get = %q, %v, want %q", got, err, want)
					return
				}
			}
		}(i)
	}
	wg.Wait()
	if n, _ := v.Len(ctx); n != 8 {
		t.Fatalf("Len = %d", n)
	}
}

func TestWriteFileAtomicKeepsOldContentOnFailure(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "f.json")
	if err := WriteFileAtomic(p, []byte("one"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := WriteFileAtomic(filepath.Join(dir, "missing-dir", "f.json"), []byte("x"), 0o600); err == nil {
		t.Fatal("writing into a missing directory succeeded")
	}
	if err := WriteFileAtomic(p, []byte("two"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(p); string(got) != "two" {
		t.Fatalf("content = %q", got)
	}
	if entries, _ := os.ReadDir(dir); len(entries) != 1 {
		t.Fatalf("%d entries in the directory; temporary files were left behind", len(entries))
	}
}

// Benchmarks. Workload: a vault holding 8 records (two per broker), 40-byte
// payloads, key-file key source, on the local filesystem. Put includes the
// atomic, fsynced rewrite of the vault file.
func benchVault(b *testing.B) *File {
	v := mustOpen(b, b.TempDir(), contract.ModeFixture, KeySource{KeyFile: keyFile(b)})
	for i := 0; i < 8; i++ {
		if err := v.Put(ctx, fmt.Sprintf("tok_%d", i), []byte(payload)); err != nil {
			b.Fatal(err)
		}
	}
	return v
}

func BenchmarkVaultGet(b *testing.B) {
	v := benchVault(b)
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		if _, err := v.Get(ctx, "tok_3"); err != nil {
			b.Fatal(err)
		}
	}
}

func BenchmarkVaultPut(b *testing.B) {
	v := benchVault(b)
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		if err := v.Put(ctx, "tok_3", []byte(payload)); err != nil {
			b.Fatal(err)
		}
	}
}
