package adapter

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func writeAdapter(t *testing.T, root, name, body string) {
	t.Helper()
	dir := filepath.Join(root, "adapters", name)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "adapter.py"), []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestEnvelopeDecidesSuccess(t *testing.T) {
	root := t.TempDir()
	// Exits 0 but reports a domain error: must be an error.
	writeAdapter(t, root, "denies", `import json,sys;print(json.dumps({"ok":False,"error":{"code":"DENIED","message":"no","native":{"n":1}}}))`)
	// Exits 0 with ok=true but a wrong output hash: must be rejected.
	writeAdapter(t, root, "liar", `import json;print(json.dumps({"ok":True,"result":{"a":1},"evidence":{"output_hash":"sha256:`+"00"+`"}}))`)
	// Prints nothing.
	writeAdapter(t, root, "silent", `pass`)
	// Hangs.
	writeAdapter(t, root, "slow", `import time;time.sleep(30)`)
	// Well-formed.
	writeAdapter(t, root, "good", `import json,hashlib,sys
req=json.load(sys.stdin)
res={"echo":req["x"],"n":2}
h="sha256:"+hashlib.sha256(json.dumps(res,sort_keys=True,separators=(",",":")).encode()).hexdigest()
print(json.dumps({"ok":True,"result":res,"evidence":{"output_hash":h,"input_hash":"sha256:x","component_revision":"r","native_schemas":["n/1"],"scenario_id":"s"}}))`)
	e := NewExec(root)
	ctx := context.Background()

	if _, err := e.Call(ctx, "denies", "op", nil, nil); Code(err) != "DENIED" {
		t.Fatalf("denies: %v", err)
	}
	if _, err := e.Call(ctx, "liar", "op", nil, nil); Code(err) != "CONTRACT_MISMATCH" {
		t.Fatalf("liar: %v", err)
	}
	if _, err := e.Call(ctx, "silent", "op", nil, nil); Code(err) != "UNAVAILABLE" || !IsUncertain(err) {
		t.Fatalf("silent: %v", err)
	}
	if _, err := e.Call(ctx, "missing", "op", nil, nil); Code(err) != "UNAVAILABLE" {
		t.Fatalf("missing: %v", err)
	}
	short, cancel := context.WithTimeout(ctx, 300*time.Millisecond)
	defer cancel()
	if _, err := e.Call(short, "slow", "op", nil, nil); Code(err) != "UNAVAILABLE" {
		t.Fatalf("slow: %v", err)
	}
	var out struct {
		Echo string      `json:"echo"`
		N    json.Number `json:"n"`
	}
	ev, err := e.Call(ctx, "good", "op", map[string]any{"x": "hi"}, &out)
	if err != nil || out.Echo != "hi" || out.N != "2" || ev.ComponentRevision != "r" {
		t.Fatalf("good: %+v %+v %v", out, ev, err)
	}
	if _, err := e.Call(ctx, "good", "op", map[string]any{"x": 1.5}, nil); Code(err) != "INVALID_INPUT" {
		t.Fatalf("float request accepted: %v", err)
	}
	if s := e.Stats()["good.op"]; s.Calls != 2 || s.Errors != 1 {
		t.Fatalf("stats: %+v", s)
	}
}

// A pooled worker must return exactly what a one-shot call returns, survive domain errors, be reused, and be
// replaced after a timeout. Uses the real adapter runtime through an op that needs no build.
func TestWorkerPoolMatchesOneShot(t *testing.T) {
	root, err := filepath.Abs("../..")
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("TRADING_MODE", "fixture")
	ctx := context.Background()
	oneShot := NewExec(root)
	pooled := NewExec(root)
	pooled.Workers = 2
	defer pooled.Close()

	var a, b map[string]any
	evA, err := oneShot.Call(ctx, "instrument-master-service", "contract_version", map[string]any{"x": 1}, &a)
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 3; i++ {
		evB, err := pooled.Call(ctx, "instrument-master-service", "contract_version", map[string]any{"x": 1}, &b)
		if err != nil {
			t.Fatal(err)
		}
		if evA.OutputHash != evB.OutputHash || evA.InputHash != evB.InputHash || evA.ComponentRevision != evB.ComponentRevision {
			t.Fatalf("pooled evidence differs: %+v vs %+v", evA, evB)
		}
	}
	pooled.mu.Lock()
	n := len(pooled.idle["instrument-master-service"])
	pooled.mu.Unlock()
	if n != 1 {
		t.Fatalf("expected one reused idle worker, have %d", n)
	}
	if _, err := pooled.Call(ctx, "instrument-master-service", "no_such_op", nil, nil); Code(err) != "UNSUPPORTED" {
		t.Fatalf("unknown op: %v", err)
	}
	// Mode guard still applies inside a worker, per call.
	if _, err := pooled.Call(ctx, "instrument-master-service", "resolve", map[string]any{"amount": 1.5}, nil); Code(err) != "INVALID_INPUT" {
		t.Fatalf("float request must be refused before it is sent: %v", err)
	}
	// An already-expired deadline: the worker is killed, not returned to the pool, and the next call still works.
	dead, cancel := context.WithTimeout(ctx, time.Nanosecond)
	time.Sleep(time.Millisecond)
	if _, err := pooled.Call(dead, "instrument-master-service", "contract_version", nil, nil); Code(err) != "UNAVAILABLE" {
		t.Fatalf("expired call: %v", err)
	}
	cancel()
	if _, err := pooled.Call(ctx, "instrument-master-service", "contract_version", nil, &b); err != nil {
		t.Fatalf("pool did not recover: %v", err)
	}
}
