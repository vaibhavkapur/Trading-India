package scenario

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestLoadVerifiesHashes(t *testing.T) {
	s, err := Load("../..", "india-demo-v1")
	if err != nil {
		t.Fatal(err)
	}
	if s.Manifest.MarketDate != "2026-11-27" || len(s.Accounts.Accounts) != 6 || s.Policy.Risk.MaxOrderQuantity != 1000 {
		t.Fatalf("unexpected scenario: %+v", s.Manifest)
	}
	// A tampered copy must not load.
	tmp := t.TempDir()
	dst := filepath.Join(tmp, "fixtures", "scenarios", "india-demo-v1")
	if err := os.MkdirAll(dst, 0o755); err != nil {
		t.Fatal(err)
	}
	entries, _ := os.ReadDir(s.Dir)
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		b, _ := os.ReadFile(filepath.Join(s.Dir, e.Name()))
		if e.Name() == "accounts.json" {
			b = []byte(strings.Replace(string(b), "25000000", "99000000", 1))
		}
		_ = os.WriteFile(filepath.Join(dst, e.Name()), b, 0o644)
	}
	if _, err := Load(tmp, "india-demo-v1"); err == nil || !strings.Contains(err.Error(), "accounts.json") {
		t.Fatalf("tampered scenario loaded: %v", err)
	}
}
