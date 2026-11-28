package audit_test

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/audit"
)

var t0 = time.Date(2026, 11, 27, 5, 0, 0, 0, time.UTC)

func open(t *testing.T, path string) *audit.Log {
	t.Helper()
	l, res, err := audit.Open(path)
	if err != nil || !res.OK {
		t.Fatalf("open: %v %+v", err, res)
	}
	t.Cleanup(func() { _ = l.Close() })
	return l
}

func seed(t *testing.T, path string, n int) *audit.Log {
	t.Helper()
	l := open(t, path)
	for i := 0; i < n; i++ {
		if _, err := l.Append(t0.Add(time.Duration(i)*time.Second), "cor-1", "prop-1", "gate", "policy.evaluated",
			map[string]any{"n": i, "amount_paise": 2450500}); err != nil {
			t.Fatal(err)
		}
	}
	return l
}

func rewrite(t *testing.T, path string, fn func(lines []string) []string) {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimRight(string(raw), "\n"), "\n")
	if err := os.WriteFile(path, []byte(strings.Join(fn(lines), "\n")+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestChainLinksAndReopens(t *testing.T) {
	path := filepath.Join(t.TempDir(), "audit.jsonl")
	l := seed(t, path, 3)
	events := l.Query(audit.Filter{})
	if len(events) != 3 || events[0].Seq != 1 || events[0].EventID != "evt_00000001" {
		t.Fatalf("events %+v", events)
	}
	if events[0].PrevHash != strings.Repeat("0", 64) || events[1].PrevHash != events[0].Hash || events[2].PrevHash != events[1].Hash {
		t.Fatal("events are not chained")
	}
	if seq, head := l.Head(); seq != 3 || head != events[2].Hash {
		t.Fatalf("head %d %s", seq, head)
	}
	if h, ok := l.HashAt(2); !ok || h != events[1].Hash {
		t.Fatal("HashAt(2)")
	}
	if _, ok := l.HashAt(4); ok {
		t.Fatal("HashAt past the end")
	}
	if res := l.Verify(); !res.OK || res.Events != 3 || res.HeadHash != events[2].Hash {
		t.Fatalf("verify %+v", res)
	}
	_ = l.Close()

	again, res, err := audit.Open(path)
	if err != nil || res.Events != 3 {
		t.Fatalf("reopen: %v %+v", err, res)
	}
	defer again.Close()
	e, err := again.Append(t0, "cor-2", "", "atp-agent", "agent.intent.received", nil)
	if err != nil || e.Seq != 4 || e.PrevHash != events[2].Hash || string(e.Payload) != "{}" {
		t.Fatalf("append after reopen: %v %+v", err, e)
	}
	info, _ := os.Stat(path)
	if info.Mode().Perm() != 0o600 {
		t.Fatalf("audit file mode %v", info.Mode().Perm())
	}
}

func TestEveryKindOfTamperingIsLocated(t *testing.T) {
	cases := map[string]struct {
		edit    func([]string) []string
		wantSeq int64
	}{
		"payload edited": {func(l []string) []string {
			l[1] = strings.Replace(l[1], `"amount_paise":2450500`, `"amount_paise":1`, 1)
			return l
		}, 2},
		"actor edited": {func(l []string) []string {
			l[2] = strings.Replace(l[2], `"actor":"gate"`, `"actor":"demo-user"`, 1)
			return l
		}, 3},
		"type edited": {func(l []string) []string {
			l[0] = strings.Replace(l[0], "policy.evaluated", "approval.granted", 1)
			return l
		}, 1},
		"time edited":     {func(l []string) []string { l[3] = strings.Replace(l[3], "05:00:03", "05:00:04", 1); return l }, 4},
		"line deleted":    {func(l []string) []string { return append(l[:1], l[2:]...) }, 3},
		"lines swapped":   {func(l []string) []string { l[1], l[2] = l[2], l[1]; return l }, 3},
		"line duplicated": {func(l []string) []string { return append(l[:2], l[1:]...) }, 2},
		"garbage line":    {func(l []string) []string { l[4] = "{not json"; return l }, 5},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "audit.jsonl")
			l := seed(t, path, 5)
			rewrite(t, path, tc.edit)

			res := l.Verify() // detected while running
			if res.OK || res.FirstBadSeq == nil || *res.FirstBadSeq != tc.wantSeq {
				t.Fatalf("verify %+v, want first bad seq %d", res, tc.wantSeq)
			}
			reopened, res2, err := audit.Open(path) // and at the next start
			if err == nil || res2.OK || reopened == nil {
				t.Fatalf("open must report the broken chain and still return a log: %v", err)
			}
			_ = reopened.Close()
		})
	}
}

func TestTailTruncationIsVisibleToARunningLog(t *testing.T) {
	path := filepath.Join(t.TempDir(), "audit.jsonl")
	l := seed(t, path, 5)
	rewrite(t, path, func(lines []string) []string { return lines[:3] })
	if res := l.Verify(); res.OK || !strings.Contains(res.Reason, "different number") {
		t.Fatalf("truncation not detected: %+v", res)
	}
	// A fresh process cannot see it from the file alone: the remaining chain
	// is valid. That is why the gate anchors the head hash in its state.
	reopened, res, err := audit.Open(path)
	if err != nil || !res.OK || res.Events != 3 {
		t.Fatalf("open: %v %+v", err, res)
	}
	_ = reopened.Close()
}

func TestRedaction(t *testing.T) {
	token := "apv1.apr_000001." + strings.Repeat("ab", 32) // pragma: allowlist secret - synthetic value for the redaction test
	raw, err := audit.Redact(map[string]any{
		"approval_token":    token,
		"Authorization":     "Bearer abc.def",
		"api_key":           "k-123",
		"API-KEY":           "k-456",
		"password":          "hunter2",
		"client_secret":     "s3cr3t",
		"otp":               "123456",
		"login_otp":         "654321",
		"pin":               "4321",
		"mac":               "deadbeef",
		"session_cookie":    "abc",
		"nested":            map[string]any{"access_token": "t", "keep": "visible", "list": []any{token, "bearer xyz", "plain"}},
		"note":              token,
		"quantity":          10,
		"limit_price_paise": 245050,
		"big":               int64(9007199254740993),
		"terms_hash":        "sha256:" + strings.Repeat("a", 64),
		"footprint":         "not a credential",
		"spin":              "not a pin",
		"machine":           "not a mac",
	})
	if err != nil {
		t.Fatal(err)
	}
	s := string(raw)
	for _, secret := range []string{token, "abc.def", "k-123", "k-456", "hunter2", "s3cr3t", "123456", "654321", "4321", "deadbeef", "xyz", `"t"`} {
		if strings.Contains(s, secret) {
			t.Errorf("%q survived redaction: %s", secret, s)
		}
	}
	for _, kept := range []string{`"keep":"visible"`, `"plain"`, `"quantity":10`, `"limit_price_paise":245050`, `"big":9007199254740993`,
		`"terms_hash":"sha256:`, `"footprint":"not a credential"`, `"spin":"not a pin"`, `"machine":"not a mac"`} {
		if !strings.Contains(s, kept) {
			t.Errorf("%s was lost: %s", kept, s)
		}
	}
	// Keys are sorted, so the same payload always hashes the same way.
	if !strings.HasPrefix(s, `{"API-KEY":"[REDACTED]","Authorization":"[REDACTED]","api_key"`) {
		t.Errorf("keys are not in sorted order: %s", s)
	}
}

func TestRedactedContentIsWhatGetsHashedAndWritten(t *testing.T) {
	path := filepath.Join(t.TempDir(), "audit.jsonl")
	l := open(t, path)
	if _, err := l.Append(t0, "cor-1", "", "gate", "approval.granted", map[string]any{"approval_token": "apv1.x." + strings.Repeat("0", 64)}); err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(path)
	if strings.Contains(string(raw), "apv1.") {
		t.Fatalf("a token reached the audit file: %s", raw)
	}
	if res := l.Verify(); !res.OK {
		t.Fatalf("verify %+v", res)
	}
}

func TestQueryFilters(t *testing.T) {
	path := filepath.Join(t.TempDir(), "audit.jsonl")
	l := open(t, path)
	for _, e := range []struct{ cor, prop, typ string }{
		{"cor-1", "", "agent.intent.received"},
		{"cor-1", "prop-1", "proposal.registered"},
		{"cor-1", "prop-1", "policy.evaluated"},
		{"cor-2", "prop-2", "proposal.registered"},
	} {
		if _, err := l.Append(t0, e.cor, e.prop, "gate", e.typ, nil); err != nil {
			t.Fatal(err)
		}
	}
	for name, tc := range map[string]struct {
		f    audit.Filter
		want int
	}{
		"all":         {audit.Filter{}, 4},
		"correlation": {audit.Filter{CorrelationID: "cor-1"}, 3},
		"proposal":    {audit.Filter{ProposalID: "prop-1"}, 2},
		"type prefix": {audit.Filter{TypePrefix: "proposal."}, 2},
		"combined":    {audit.Filter{CorrelationID: "cor-1", TypePrefix: "proposal."}, 1},
		"nothing":     {audit.Filter{CorrelationID: "cor-9"}, 0},
	} {
		if got := len(l.Query(tc.f)); got != tc.want {
			t.Errorf("%s: %d events, want %d", name, got, tc.want)
		}
	}
	if l.Len() != 4 {
		t.Fatalf("len %d", l.Len())
	}
}
