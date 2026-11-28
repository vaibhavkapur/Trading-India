package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
)

type result struct {
	code           int
	stdout, stderr string
}

type shell struct {
	t       *testing.T
	environ []string
	hooks   Hooks
}

func newShell(t *testing.T, extra ...string) *shell {
	t.Helper()
	return &shell{t: t, environ: append([]string{"AUTHGW_DATA_DIR=" + t.TempDir(), "AUTHGW_LOG_LEVEL=debug"}, extra...)}
}

func (s *shell) stdin(in string, args ...string) result {
	s.t.Helper()
	var out, errb bytes.Buffer
	code := Run(context.Background(), args, Env{Environ: s.environ, Stdin: strings.NewReader(in), Stdout: &out, Stderr: &errb, Hooks: s.hooks})
	return result{code, out.String(), errb.String()}
}

func (s *shell) run(args ...string) result {
	s.t.Helper()
	return s.stdin("", args...)
}

// ok runs a command that must succeed and decodes its JSON output.
func (s *shell) ok(into any, args ...string) result {
	s.t.Helper()
	r := s.run(args...)
	if r.code != 0 {
		s.t.Fatalf("%v: exit %d\nstdout: %s\nstderr: %s", args, r.code, r.stdout, r.stderr)
	}
	if into != nil {
		if err := json.Unmarshal([]byte(r.stdout), into); err != nil {
			s.t.Fatalf("%v: output is not JSON: %v\n%s", args, err, r.stdout)
		}
	}
	return r
}

// fails runs a command that must fail with the given contract error code.
func (s *shell) fails(code contract.Code, args ...string) result {
	s.t.Helper()
	r := s.run(args...)
	if r.code != 1 || !strings.HasPrefix(r.stderr[strings.LastIndex(strings.TrimRight(r.stderr, "\n"), "\n")+1:], "error: "+string(code)+": ") {
		s.t.Fatalf("%v: exit %d, want 1 with %s\nstdout: %s\nstderr: %s", args, r.code, code, r.stdout, r.stderr)
	}
	return r
}

func (s *shell) addAccount(b, label string) string {
	s.t.Helper()
	var out struct {
		Account  contract.BrokerAccountRef `json:"account"`
		LoginURL string                    `json:"login_url"`
	}
	s.ok(&out, "account-add", "--broker", b, "--label", label)
	if !strings.HasPrefix(out.LoginURL, "http://127.0.0.1:") || !strings.HasSuffix(out.LoginURL, "account="+out.Account.ID) {
		s.t.Fatalf("login_url = %q", out.LoginURL)
	}
	return out.Account.ID
}

func TestHelpAndUsage(t *testing.T) {
	s := newShell(t)
	for _, args := range [][]string{nil, {"help"}, {"-h"}, {"--help"}} {
		r := s.run(args...)
		if r.code != 0 || !strings.Contains(r.stdout, "Usage: authgateway <command>") || r.stderr != "" {
			t.Errorf("%v: exit %d", args, r.code)
		}
		for _, c := range commands() {
			if !strings.Contains(r.stdout, "  "+c.usage+"\n") {
				t.Errorf("help omits %s", c.name)
			}
		}
		if !strings.Contains(r.stdout, "no\nlive execution mode") && !strings.Contains(r.stdout, "There is no\nlive execution mode") {
			t.Error("help does not state the absence of a live execution mode")
		}
	}
	if r := s.run("nonsense"); r.code != 2 || !strings.Contains(r.stderr, `unknown command "nonsense"`) || r.stdout != "" {
		t.Errorf("unknown command: %+v", r)
	}
	// Every command accepts -h and rejects unknown flags and stray arguments
	// without opening anything.
	for _, c := range commands() {
		if r := s.run(c.name, "-h"); r.code != 0 || !strings.Contains(r.stderr, "Usage of "+c.name) {
			t.Errorf("%s -h: exit %d, stderr %q", c.name, r.code, r.stderr)
		}
		if r := s.run(c.name, "--no-such-flag"); r.code != 2 || strings.Contains(r.stderr, "error: ") {
			t.Errorf("%s --no-such-flag: exit %d, stderr %q", c.name, r.code, r.stderr)
		}
		if r := s.run(c.name, "stray"); r.code != 2 || !strings.Contains(r.stderr, `unexpected argument "stray"`) {
			t.Errorf("%s stray: exit %d, stderr %q", c.name, r.code, r.stderr)
		}
	}
}

func TestInformationalCommands(t *testing.T) {
	s := newShell(t)
	var descs []map[string]any
	s.ok(&descs, "brokers")
	if len(descs) != len(contract.Brokers()) {
		t.Fatalf("%d broker descriptors", len(descs))
	}
	md := s.ok(nil, "brokers", "--markdown").stdout
	onDisk, err := os.ReadFile(filepath.Join("..", "..", "docs", "broker-matrix.md"))
	if err != nil {
		t.Fatal(err)
	}
	if md != string(onDisk) {
		t.Error("docs/broker-matrix.md differs from `authgateway brokers --markdown`")
	}
	env := s.ok(nil, "env").stdout
	for _, want := range []string{"AUTHGW_DATA_DIR", "TRADING_MODE (default fixture)", "AUTHGW_UPSTOX_CLIENT_SECRET [secret]"} {
		if !strings.Contains(env, want) {
			t.Errorf("env output lacks %q", want)
		}
	}
	example := s.ok(nil, "env", "--example").stdout
	onDisk, err = os.ReadFile(filepath.Join("..", "..", ".env.example"))
	if err != nil {
		t.Fatal(err)
	}
	if example != string(onDisk) {
		t.Error(".env.example differs from `authgateway env --example`")
	}
}

func TestGenKey(t *testing.T) {
	s := newShell(t)
	s.fails(contract.CodeInvalidInput, "genkey")
	p := filepath.Join(t.TempDir(), "vault.key")
	r := s.ok(nil, "genkey", "--out", p)
	fi, err := os.Stat(p)
	if err != nil || fi.Mode().Perm() != 0o600 {
		t.Fatalf("key file: %v %v", fi, err)
	}
	key, _ := os.ReadFile(p)
	if strings.Contains(r.stdout+r.stderr, strings.TrimSpace(string(key))) {
		t.Fatal("genkey printed the key")
	}
	// It never overwrites a key: that would make the vault unreadable.
	if r := s.run("genkey", "--out", p); r.code != 1 {
		t.Fatalf("overwrote an existing key file: %+v", r)
	}
	after, _ := os.ReadFile(p)
	if !bytes.Equal(key, after) {
		t.Fatal("existing key file was modified")
	}
}

// A whole account lifecycle across separate CLI invocations, each of which
// opens and closes the data directory, as separate processes would.
func TestAccountLifecycleAcrossInvocations(t *testing.T) {
	s := newShell(t)
	id := s.addAccount("groww", "main")

	var list struct {
		Mode     contract.Mode               `json:"mode"`
		Accounts []contract.BrokerAccountRef `json:"accounts"`
	}
	s.ok(&list, "account-list")
	if list.Mode != contract.ModeFixture || len(list.Accounts) != 1 || list.Accounts[0].ID != id {
		t.Fatalf("account-list = %+v", list)
	}
	// Registering the same account again is idempotent, not a duplicate.
	if again := s.addAccount("groww", "main"); again != id {
		t.Fatalf("re-registering produced a different ID: %s vs %s", again, id)
	}

	// Before any authorization.
	s.fails(contract.CodeNotFound, "token", "--account", id)
	s.fails(contract.CodeAuthRequired, "capabilities", "--account", id, "--refresh")

	var tok contract.TokenMetadata
	login := s.ok(&tok, "key-login", "--account", id)
	if tok.Status != contract.TokenActive || tok.Mode != contract.ModeFixture || tok.Generation != 1 || tok.ExpiresAt == nil {
		t.Fatalf("token = %+v", tok)
	}
	var shown contract.TokenMetadata
	s.ok(&shown, "token", "--account", id)
	if shown.ID != tok.ID || shown.Status != contract.TokenActive {
		t.Fatalf("token after reopen = %+v", shown)
	}

	var h contract.ScopedHandle
	s.ok(&h, "handle-grant", "--account", id, "--consumer", "reader", "--scopes", "profile.read,portfolio.read", "--ttl", "1h")
	if h.Status != contract.HandleActive || len(h.Scopes) != 2 || h.ExpiresAt == nil {
		t.Fatalf("handle = %+v", h)
	}
	s.fails(contract.CodeInvalidInput, "handle-grant", "--account", id, "--consumer", "reader", "--scopes", "funds.withdraw")
	s.fails(contract.CodeInvalidInput, "handle-grant", "--account", id, "--consumer", "bad name!", "--scopes", "profile.read")
	s.fails(contract.CodeInvalidInput, "handle-grant", "--consumer", "reader", "--scopes", "profile.read")
	s.fails(contract.CodeNotFound, "handle-grant", "--account", "acct_00000000000000000000", "--consumer", "reader", "--scopes", "profile.read")

	var hs struct {
		Handles []contract.ScopedHandle `json:"handles"`
	}
	s.ok(&hs, "handle-list", "--account", id)
	if len(hs.Handles) != 1 || hs.Handles[0].ID != h.ID {
		t.Fatalf("handle-list = %+v", hs)
	}
	s.fails(contract.CodeNotFound, "handle-list", "--account", "acct_00000000000000000000")

	var att map[string]any
	attest := s.ok(&att, "attest-static-ip", "--account", id, "--configured=true", "--ip", "203.0.113.57", "--reference", "checked in console")
	if strings.Contains(attest.stdout, "203.0.113.57") {
		t.Fatal("the full IP address was printed; only a masked form may be stored or shown")
	}
	s.fails(contract.CodeInvalidInput, "attest-static-ip", "--account", id, "--configured=true", "--ip", "not-an-ip")
	s.fails(contract.CodeInvalidInput, "attest-static-ip", "--account", id, "--configured=false", "--ip", "203.0.113.57")
	s.ok(&att, "attest-static-ip", "--account", id, "--configured=false")

	var health map[string]any
	s.ok(&health, "status")
	if health["mode"] != "fixture" {
		t.Fatalf("status = %v", health)
	}

	var sweep map[string]any
	s.ok(&sweep, "sweep")

	// Revoke one handle, then the whole account.
	s.ok(nil, "handle-revoke", "--id", h.ID)
	s.fails(contract.CodeInvalidInput, "handle-revoke")
	s.fails(contract.CodeNotFound, "handle-revoke", "--id", "hnd_000000000000000000000000")
	var h2 contract.ScopedHandle
	s.ok(&h2, "handle-grant", "--account", id, "--consumer", "reader", "--scopes", "profile.read")

	var rev map[string]any
	s.ok(&rev, "revoke", "--account", id, "--reason", "test")
	s.ok(&shown, "token", "--account", id)
	if shown.Status != contract.TokenRevoked {
		t.Fatalf("token after revoke = %+v", shown)
	}
	s.ok(&hs, "handle-list", "--account", id)
	for _, x := range hs.Handles {
		if x.Status != contract.HandleRevoked {
			t.Errorf("handle %s is %s after account revocation", x.ID, x.Status)
		}
	}
	// Revoking again is safe.
	s.ok(&rev, "revoke", "--account", id)

	// The audit trail is JSON lines, in order, and honours --after/--limit.
	audit := s.ok(nil, "audit").stdout
	var seqs []int64
	actions := map[string]int{}
	for _, line := range strings.Split(strings.TrimSpace(audit), "\n") {
		var ev contract.AuditEvent
		if err := json.Unmarshal([]byte(line), &ev); err != nil {
			t.Fatalf("audit line is not JSON: %q", line)
		}
		seqs = append(seqs, ev.Seq)
		actions[ev.Action]++
	}
	for i := 1; i < len(seqs); i++ {
		if seqs[i] <= seqs[i-1] {
			t.Fatalf("audit sequence not increasing: %v", seqs)
		}
	}
	for _, a := range []string{"account.register", "token.install", "capability.refresh", "handle.grant", "handle.revoke", "static_ip.attest", "account.revoke"} {
		if actions[a] == 0 {
			t.Errorf("audit trail has no %s event (have %v)", a, actions)
		}
	}
	if got := strings.Count(s.ok(nil, "audit", "--limit", "2").stdout, "\n"); got != 2 {
		t.Errorf("--limit 2 printed %d events", got)
	}
	if got := s.ok(nil, "audit", "--after", "999999").stdout; got != "" {
		t.Errorf("--after past the end printed %q", got)
	}

	if strings.Contains(login.stdout, "access_token") || strings.Contains(login.stdout, "secret") {
		t.Errorf("key-login output has a credential field:\n%s", login.stdout)
	}
}

// An imported token is taken on the user's word: nothing is sent to the
// broker at import. The first time the broker rejects it, the gateway expires
// it rather than keep using it, and the user has to authorize again.
//
// The same thing happens in fixture mode after a restart, because the
// synthetic broker lives in the gateway process and does not remember the
// tokens an earlier process issued. docs/runbook.md describes both.
func TestBrokerRejectionExpiresTheToken(t *testing.T) {
	s := newShell(t)
	id := s.addAccount("dhan", "main")
	const secret = "FXT-synthetic-token-0123456789abcdef"
	var tok contract.TokenMetadata
	r := s.stdin(secret+"\n", "token-import", "--account", id, "--expires-at", "2099-01-01T00:00:00Z")
	if r.code != 1 || !strings.Contains(r.stderr, "error: INVALID_INPUT: declared expiry") {
		t.Fatalf("a far-future declared expiry was accepted: %+v", r)
	}
	r = s.stdin(secret+"\n", "token-import", "--account", id)
	if r.code != 0 {
		t.Fatalf("import: %+v", r)
	}
	if err := json.Unmarshal([]byte(r.stdout), &tok); err != nil {
		t.Fatal(err)
	}
	if tok.Status != contract.TokenActive || tok.Source != contract.SourceManualImport || tok.ExpiresAt == nil {
		t.Fatalf("imported token = %+v", tok)
	}
	if strings.Contains(r.stdout+r.stderr, secret) {
		t.Fatal("the imported token was echoed")
	}

	probe := s.fails(contract.CodeAuthExpired, "capabilities", "--account", id, "--refresh")
	if strings.Contains(probe.stdout+probe.stderr, secret) {
		t.Fatal("the rejected token was echoed")
	}
	s.ok(&tok, "token", "--account", id)
	if tok.Status != contract.TokenExpired {
		t.Fatalf("token after the broker rejected it = %+v", tok)
	}
	// Still expired on the next invocation: the rejection is durable.
	s.fails(contract.CodeAuthExpired, "capabilities", "--account", id, "--refresh")

	// Reauthorizing is a new user-driven step; it yields the next generation.
	r = s.stdin(secret+"-second\n", "token-import", "--account", id)
	if r.code != 0 {
		t.Fatalf("reimport: %+v", r)
	}
	s.ok(&tok, "token", "--account", id)
	if tok.Status != contract.TokenActive || tok.Generation != 2 {
		t.Fatalf("token after reauthorization = %+v", tok)
	}
}

func TestTokenImportReadsStdinAndNeverEchoes(t *testing.T) {
	s := newShell(t)
	id := s.addAccount("dhan", "main")
	const secret = "FXT-synthetic-token-0123456789abcdef"

	check := func(r result, wantCode int) {
		t.Helper()
		if r.code != wantCode {
			t.Fatalf("exit %d, want %d: %s", r.code, wantCode, r.stderr)
		}
		if strings.Contains(r.stdout+r.stderr, secret) || strings.Contains(r.stdout+r.stderr, secret[:20]) {
			t.Fatalf("the token was echoed:\n%s\n%s", r.stdout, r.stderr)
		}
	}
	check(s.stdin(secret+"\n", "token-import", "--account", id), 0)
	var tok contract.TokenMetadata
	s.ok(&tok, "token", "--account", id)
	if tok.Status != contract.TokenActive {
		t.Fatalf("token = %+v", tok)
	}
	// Trailing newline and surrounding spaces are not part of the token; a
	// second line is ignored.
	check(s.stdin("  "+secret+"  \nsecond line\n", "token-import", "--account", id), 0)

	check(s.stdin("", "token-import", "--account", id), 1)
	check(s.stdin("   \n", "token-import", "--account", id), 1)
	check(s.stdin(secret+"\n", "token-import", "--account", id, "--expires-at", "tomorrow"), 1)
	check(s.stdin(secret+"\n", "token-import"), 1)
	check(s.stdin("short\n", "token-import", "--account", id), 1)
	// Over-long input is refused, never truncated into a different credential.
	long := s.stdin(strings.Repeat("A", 16<<10+1)+"\n", "token-import", "--account", id)
	if long.code != 1 || !strings.Contains(long.stderr, "longer than") || strings.Contains(long.stderr, "AAAA") {
		t.Fatalf("over-long token: %+v", long)
	}
	// A broker with a redirect flow does not accept an imported token.
	z := s.addAccount("zerodha", "main")
	if r := s.stdin(secret+"\n", "token-import", "--account", z); r.code != 1 || !strings.Contains(r.stderr, "error: UNSUPPORTED_CAPABILITY: ") {
		t.Fatalf("zerodha import: %+v", r)
	}

	// The token must not be in the data directory either.
	dir := strings.TrimPrefix(s.environ[0], "AUTHGW_DATA_DIR=")
	err := filepath.WalkDir(dir, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		if bytes.Contains(b, []byte(secret)) {
			t.Errorf("%s contains the token in the clear", p)
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

func TestConfigurationErrors(t *testing.T) {
	// An unknown mode fails closed; it never falls back to another mode.
	s := newShell(t, "TRADING_MODE=live")
	s.fails(contract.CodeConfigInvalid, "status")
	s.fails(contract.CodeConfigInvalid, "account-add", "--broker", "upstox", "--label", "main")

	// Sandbox needs its explicit opt-in.
	s = newShell(t, "TRADING_MODE=sandbox")
	s.fails(contract.CodeConfigInvalid, "status")

	// live_read_only needs the consent phrase.
	s = newShell(t, "TRADING_MODE=live_read_only")
	s.fails(contract.CodeConfigInvalid, "status")

	s = newShell(t)
	s.fails(contract.CodeUnknownBroker, "account-add", "--broker", "nobroker", "--label", "main")
	s.fails(contract.CodeInvalidInput, "account-add", "--broker", "upstox")
	s.fails(contract.CodeInvalidInput, "token")
	s.fails(contract.CodeNotFound, "token", "--account", "acct_00000000000000000000")
	s.fails(contract.CodeNotFound, "revoke", "--account", "acct_00000000000000000000")
}

func TestPostgresNeedsTheDriverBinary(t *testing.T) {
	const dsn = "postgres://someone:p4ssw0rd-not-real@db.invalid:5432/authgw"
	s := newShell(t, "AUTHGW_STORE=postgres", "AUTHGW_POSTGRES_DSN="+dsn)
	r := s.fails(contract.CodeConfigInvalid, "status")
	if !strings.Contains(r.stderr, "authgateway-pg") {
		t.Errorf("error does not name the binary to use: %q", r.stderr)
	}
	if strings.Contains(r.stdout+r.stderr, "p4ssw0rd") || strings.Contains(r.stdout+r.stderr, "db.invalid") {
		t.Fatal("the DSN was echoed")
	}

	// With a driver hook, the hook receives the DSN and mode, and a failure
	// that is not a contract error is reported by type only.
	var gotMode contract.Mode
	var gotDSN string
	s.hooks.OpenPostgres = func(_ context.Context, d string, m contract.Mode) (store.Store, error) {
		gotDSN, gotMode = d, m
		return nil, errors.New("dial " + d + ": refused")
	}
	r = s.run("status")
	if gotDSN != dsn || gotMode != contract.ModeFixture {
		t.Fatalf("hook received %q, %q", gotDSN, gotMode)
	}
	if r.code != 1 || !strings.Contains(r.stderr, "error: INTERNAL_ERROR: unexpected failure") {
		t.Fatalf("driver failure: %+v", r)
	}
	if strings.Contains(r.stdout+r.stderr, "p4ssw0rd") || strings.Contains(r.stdout+r.stderr, "db.invalid") {
		t.Fatal("a wrapped driver error leaked the DSN")
	}

	// The DSN is required with the postgres store.
	s = newShell(t, "AUTHGW_STORE=postgres")
	s.fails(contract.CodeConfigInvalid, "status")
}

func TestDemoCommand(t *testing.T) {
	s := newShell(t)
	out := filepath.Join(t.TempDir(), "demo.json")
	r := s.ok(nil, "demo", "--json", out)
	if !strings.Contains(r.stdout, "expected failure") && !strings.Contains(strings.ToLower(r.stdout), "failure") {
		t.Error("the demo transcript shows no failure scenario")
	}
	raw, err := os.ReadFile(out)
	if err != nil {
		t.Fatal(err)
	}
	var rep struct {
		Passed bool `json:"passed"`
		Steps  []struct {
			Kind string `json:"kind"`
			Pass bool   `json:"pass"`
		} `json:"steps"`
	}
	if err := json.Unmarshal(raw, &rep); err != nil {
		t.Fatal(err)
	}
	failures := 0
	for _, st := range rep.Steps {
		if st.Kind == "failure" {
			failures++
		}
	}
	if !rep.Passed || failures == 0 {
		t.Fatalf("demo report: passed %v, %d failure steps", rep.Passed, failures)
	}
	// The demo leaves nothing behind in the configured data directory: it
	// runs in its own temporary directory.
	dir := strings.TrimPrefix(s.environ[0], "AUTHGW_DATA_DIR=")
	if entries, _ := os.ReadDir(dir); len(entries) != 0 {
		t.Errorf("demo wrote %d entries into the configured data directory", len(entries))
	}
	if r := s.run("demo", "--json", filepath.Join(t.TempDir(), "no", "such", "dir", "x.json")); r.code != 1 || !strings.Contains(r.stderr, "INVALID_INPUT") {
		t.Errorf("unwritable --json: %+v", r)
	}
}

func TestReportCommand(t *testing.T) {
	s := newShell(t)
	out := filepath.Join(t.TempDir(), "reports")
	// Without test, lint and benchmark results the report is written but is
	// incomplete, and the command says so with a failing exit code.
	r := s.run("report", "--out", out)
	if r.code != 1 || !strings.Contains(r.stdout, "overall: incomplete") || !strings.Contains(r.stderr, "not a pass") {
		t.Fatalf("report: %+v", r)
	}
	for _, f := range []string{"validation-report.json", "validation-report.md", "demo-transcript.txt"} {
		if _, err := os.Stat(filepath.Join(out, f)); err != nil {
			t.Error(err)
		}
	}
	s.fails(contract.CodeInvalidInput, "report", "--out", out, "--tests", filepath.Join(out, "absent.json"))
}
