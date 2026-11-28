package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func write(t *testing.T, dir, name, body string) {
	t.Helper()
	p := filepath.Join(dir, name)
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// Every planted value is assembled at run time, so this file itself holds
// nothing the scanner would report.
func TestScanFindsPlantedSecrets(t *testing.T) {
	random := "q7Rz2Lw9" + "Xk4Tn8Vb" + "3Hs6Jd1F" + "y5Gm0PcA" + "eUiOtW2Z"
	cases := map[string]string{
		"private key":       "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIB\n",
		"jwt":               "t = eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NTYifQ" + ".abcDEF123456_-xyz\n",
		"aws":               "id: AKIA" + "IOSFODNN7EXAMPLE\n",
		"github":            "ghp_" + strings.Repeat("a1B2", 9) + "\n",
		"assigned":          "access_token = \"" + random[:24] + "\"\n",
		"json assigned":     "{\"api_key\": \"" + random[:20] + "\"}\n",
		"yaml assigned":     "client_secret: " + random[:20] + "\n",
		"authorization":     "Authorization: Bearer " + random + "\n",
		"kite header":       "curl -H 'Authorization: token " + random[:12] + ":" + random[12:36] + "'\n",
		"bare high entropy": "x " + random + " y\n",
	}
	for name, body := range cases {
		dir := t.TempDir()
		write(t, dir, "notes/file.txt", body)
		got, err := Scan(dir)
		if err != nil {
			t.Fatal(err)
		}
		if len(got) == 0 {
			t.Errorf("%s: not found", name)
		}
		for _, f := range got {
			if strings.Contains(f.String(), random[:12]) {
				t.Errorf("%s: the finding prints the value", name)
			}
		}
	}
}

func TestScanFlagsCredentialFiles(t *testing.T) {
	dir := t.TempDir()
	write(t, dir, ".env", "TRADING_MODE=fixture\n")
	write(t, dir, "deploy/.env.local", "A=\n")
	write(t, dir, "certs/server.key", "x\n")
	write(t, dir, "id_rsa", "x\n")
	got, err := Scan(dir)
	if err != nil || len(got) != 4 {
		t.Fatalf("findings %v, %v", got, err)
	}
}

func TestEnvExampleHoldsNamesOnly(t *testing.T) {
	dir := t.TempDir()
	write(t, dir, ".env.example", "# comment\nTRADING_MODE=fixture\nBROKERBENCH_LIVE_CONSENT=\nBROKERBENCH_ZERODHA_API_KEY=\n")
	if got, _ := Scan(dir); len(got) != 0 {
		t.Fatalf("clean example flagged: %v", got)
	}
	write(t, dir, ".env.example", "TRADING_MODE=live_read_only\nBROKERBENCH_ZERODHA_API_KEY=abc\nexport X=1\n")
	if got, _ := Scan(dir); len(got) != 3 {
		t.Fatalf("want 3 findings, got %v", got)
	}
}

func TestScanAcceptsOrdinaryContent(t *testing.T) {
	dir := t.TempDir()
	write(t, dir, "a.go", `package a
// The mock's credential is public by construction.
var cred = map[string]string{"access_token": "fixture-zerodha-access_token", "api_key": "fixture-zerodha-api_key"}
var token = os.Getenv("BROKERBENCH_ZERODHA_ACCESS_TOKEN")
const header = "Authorization: token api_key:access_token"
func TestStreamOutageAtWindowEndIsUnrecoveredNotInvented() {}
`)
	write(t, dir, "summary.json", `{"config_sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08", "password_policy": "none"}`+"\n")
	write(t, dir, "ci.yml", "uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683\n")
	write(t, dir, "go.sum", "example.com/m v1.0.0 h1:"+strings.Repeat("aB3", 14)+"=\n")
	write(t, dir, "bin/tool", "\x00\x01binary")
	write(t, dir, ".cache/x.txt", "ghp_"+strings.Repeat("a1B2", 9)+"\n")
	if got, err := Scan(dir); err != nil || len(got) != 0 {
		t.Fatalf("false positives: %v, %v", got, err)
	}
}

func TestEntropy(t *testing.T) {
	if e := entropy("aaaaaaaa"); e != 0 {
		t.Errorf("constant string: %v", e)
	}
	if e := entropy("abcdefgh"); e != 3 {
		t.Errorf("eight distinct characters: %v", e)
	}
}
