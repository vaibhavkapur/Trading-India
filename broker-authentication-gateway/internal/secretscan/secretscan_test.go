package secretscan

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Samples are assembled at run time so that this file does not itself contain
// anything credential-shaped.
func samples() map[string]string {
	hex40 := strings.Repeat("0123456789abcdef", 3)[:40]
	return map[string]string{
		"jwt":                   "eyJ" + strings.Repeat("a", 20) + "." + strings.Repeat("b", 30) + "." + strings.Repeat("c", 25),
		"private-key-block":     "-----BEGIN " + "RSA PRIVATE KEY-----",
		"bearer-token":          "Authorization: Bearer " + "q7Zk2mX9" + strings.Repeat("Lp4", 8),
		"kite-authorization":    "Authorization: token " + "abcd1234efgh" + ":" + "Zx9Yw8Vu7Ts6Rq5Po4Nm3",
		"fixture-runtime-token": "fx" + "tok-" + hex40,
		"aws-access-key":        "AKIA" + "IOSFODNN7EXAMPL" + "Q",
		"github-token":          "gh" + "p_" + strings.Repeat("aB3", 13),
		"secret-assignment":     "client_secret = \"" + "k3J9" + strings.Repeat("xQ2", 8) + "\"",
	}
}

func TestScanFindsEveryPlantedSecretShape(t *testing.T) {
	for rule, sample := range samples() {
		t.Run(rule, func(t *testing.T) {
			dir := t.TempDir()
			if err := os.WriteFile(filepath.Join(dir, "notes.txt"), []byte("line one\n"+sample+"\n"), 0o600); err != nil {
				t.Fatal(err)
			}
			findings, stats, err := Scan(dir)
			if err != nil {
				t.Fatal(err)
			}
			if stats.Files != 1 {
				t.Fatalf("scanned %d files", stats.Files)
			}
			found := false
			for _, f := range findings {
				if f.Rule == rule && f.Line == 2 && f.Path == "notes.txt" {
					found = true
				}
				if strings.Contains(sample, strings.TrimSuffix(f.Preview, "***")) && len(f.Preview) > 7 {
					t.Fatalf("finding preview %q reveals too much of the secret", f.Preview)
				}
			}
			if !found {
				t.Fatalf("rule %s did not fire on its sample; findings: %+v", rule, findings)
			}
		})
	}
}

func TestScanFlagsRuntimeFiles(t *testing.T) {
	dir := t.TempDir()
	for _, name := range []string{".env", "vault-fixture.json", "vault.key", "server.pem"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("x\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(dir, ".env.example"), []byte("TRADING_MODE=fixture\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	findings, _, err := Scan(dir)
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]string{}
	for _, f := range findings {
		got[f.Path] = f.Rule
	}
	want := map[string]string{".env": "env-file", "vault-fixture.json": "vault-file", "vault.key": "key-file", "server.pem": "key-file"}
	for path, rule := range want {
		if got[path] != rule {
			t.Errorf("%s: got rule %q, want %q", path, got[path], rule)
		}
	}
	if _, flagged := got[".env.example"]; flagged {
		t.Error(".env.example was flagged")
	}
}

func TestScanAllowsPlaceholdersAndSkipsDataDir(t *testing.T) {
	dir := t.TempDir()
	body := "client_secret: \"fxapp-upstox-secret-value-long\"\n" +
		"password = synthetic-password-0123456789\n" +
		"Authorization: Bearer $AUTHGW_ADMIN_TOKEN\n" +
		"api_key=xxxxxxxxxxxxxxxxxxxxxxxx\n"
	if err := os.WriteFile(filepath.Join(dir, "doc.md"), []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(dir, ".authgw", "fixture"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, ".authgw", "fixture", "vault-fixture.json"), []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	findings, stats, err := Scan(dir)
	if err != nil {
		t.Fatal(err)
	}
	if len(findings) != 0 {
		t.Fatalf("placeholders or the ignored data directory were flagged: %+v", findings)
	}
	if len(stats.Skipped) != 1 || stats.Skipped[0] != ".authgw" {
		t.Fatalf("skipped = %v", stats.Skipped)
	}
}

func TestMissingIgnores(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, ".gitignore"), []byte(".env\n*.key\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	missing, err := MissingIgnores(dir)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Join(missing, " ") != ".authgw/ *.pem vault-*.json" {
		t.Fatalf("missing = %v", missing)
	}
}

// TestScenario_RepositoryHoldsNoSecrets is the repository half of the
// "tokens never appear in logs or Git" scenario: nothing credential-shaped and
// no runtime secret file exists anywhere in the project tree, and .gitignore
// keeps the runtime data directory, key files and .env out of version control.
func TestScenario_RepositoryHoldsNoSecrets(t *testing.T) {
	root, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(root, "go.mod")); err != nil {
		t.Fatalf("project root not found at %s: %v", root, err)
	}
	findings, stats, err := Scan(root)
	if err != nil {
		t.Fatal(err)
	}
	if stats.Files < 40 {
		t.Fatalf("only %d files scanned; the scan is not looking at the project", stats.Files)
	}
	for _, f := range findings {
		t.Errorf("%s:%d: %s (%s)", f.Path, f.Line, f.Rule, f.Preview)
	}
	missing, err := MissingIgnores(root)
	if err != nil {
		t.Fatal(err)
	}
	if len(missing) > 0 {
		t.Errorf(".gitignore is missing %v", missing)
	}
}
