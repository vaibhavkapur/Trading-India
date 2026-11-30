// Package adapter invokes component adapters (adapters/<component>/adapter.py)
// and parses their envelope. It is the only way Go code reaches a sibling
// component. Success is decided by the envelope, never by the exit status.
package adapter

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"time"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

// Error is a domain error returned by an adapter.
type Error struct {
	Component string
	Op        string
	Code      string
	Message   string
	Native    json.RawMessage
}

func (e *Error) Error() string {
	return fmt.Sprintf("%s.%s: %s: %s", e.Component, e.Op, e.Code, e.Message)
}

// Code returns the adapter error code of err, or "" if err is not an adapter error.
func Code(err error) string {
	var ae *Error
	if errors.As(err, &ae) {
		return ae.Code
	}
	return ""
}

// IsUncertain reports whether err leaves the outcome of a side-effecting call
// unknown (the native side may or may not have acted).
func IsUncertain(err error) bool {
	if err == nil {
		return false
	}
	switch Code(err) {
	case "UNAVAILABLE", "INTERNAL", "NATIVE_ERROR", "":
		return true
	}
	return false
}

// Evidence is the provenance block every successful adapter call returns.
type Evidence struct {
	Component         string          `json:"component"`
	Op                string          `json:"op"`
	ComponentRevision string          `json:"component_revision"`
	NativeSchemas     []string        `json:"native_schemas"`
	ScenarioID        string          `json:"scenario_id"`
	InputHash         string          `json:"input_hash"`
	OutputHash        string          `json:"output_hash"`
	Extra             json.RawMessage `json:"-"`
	DurationMS        int64           `json:"duration_ms"`
}

// Caller invokes adapters.
type Caller interface {
	Call(ctx context.Context, component, op string, req, out any) (Evidence, error)
}

// Stat is per-(component, op) call accounting for the metrics endpoint.
type Stat struct {
	Calls   int64 `json:"calls"`
	Errors  int64 `json:"errors"`
	TotalMS int64 `json:"total_ms"`
	MaxMS   int64 `json:"max_ms"`
}

// Exec runs adapters as subprocesses.
type Exec struct {
	Root    string        // flagship root
	Python  string        // interpreter for adapter.py (system python3)
	Timeout time.Duration // default per-call timeout
	Env     []string      // extra KEY=VALUE passed to adapters
	// Workers > 0 keeps up to that many long-lived `adapter.py worker` processes per component and sends calls to them
	// instead of starting an interpreter per call. Envelopes, hashes and error codes are identical; ops that build,
	// project or manage daemons always run one-shot. Call Close when done.
	Workers int

	mu     sync.Mutex
	stats  map[string]*Stat
	idle   map[string][]*worker
	closed bool
}

type worker struct {
	cmd   *exec.Cmd
	stdin io.WriteCloser
	out   *bufio.Reader
}

func (w *worker) kill() {
	_ = w.stdin.Close()
	_ = w.cmd.Process.Kill()
	go func() { _ = w.cmd.Wait() }()
}

var oneShotOnly = map[string]bool{"worker": true, "build": true, "project": true, "start": true, "stop": true}

func (e *Exec) takeWorker(component string) (*worker, error) {
	e.mu.Lock()
	if l := e.idle[component]; len(l) > 0 {
		w := l[len(l)-1]
		e.idle[component] = l[:len(l)-1]
		e.mu.Unlock()
		return w, nil
	}
	e.mu.Unlock()
	cmd := exec.Command(e.Python, filepath.Join(e.Root, "adapters", component, "adapter.py"), "worker")
	cmd.Env = append(childEnv(), e.Env...)
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	return &worker{cmd: cmd, stdin: stdin, out: bufio.NewReaderSize(stdout, 1<<16)}, nil
}

func (e *Exec) putWorker(component string, w *worker) {
	e.mu.Lock()
	if !e.closed && len(e.idle[component]) < e.Workers {
		if e.idle == nil {
			e.idle = map[string][]*worker{}
		}
		e.idle[component] = append(e.idle[component], w)
		e.mu.Unlock()
		return
	}
	e.mu.Unlock()
	w.kill()
}

// Close stops every idle worker. Workers also exit on their own when this process ends (their stdin closes).
func (e *Exec) Close() {
	e.mu.Lock()
	e.closed = true
	idle := e.idle
	e.idle = nil
	e.mu.Unlock()
	for _, l := range idle {
		for _, w := range l {
			w.kill()
		}
	}
}

// roundTrip sends one request line to a worker and reads one envelope line. A worker that fails, times out or
// crashes is killed, never reused: its state is unknown.
func (e *Exec) roundTrip(ctx context.Context, component, op string, body []byte) ([]byte, error) {
	w, err := e.takeWorker(component)
	if err != nil {
		return nil, err
	}
	line := make([]byte, 0, len(body)+len(op)+32)
	line = append(line, `{"op":"`...)
	line = append(line, op...)
	line = append(line, `","request":`...)
	line = append(line, body...)
	line = append(line, "}\n"...)
	type reply struct {
		b   []byte
		err error
	}
	ch := make(chan reply, 1)
	go func() {
		if _, err := w.stdin.Write(line); err != nil {
			ch <- reply{nil, err}
			return
		}
		b, err := w.out.ReadBytes('\n')
		ch <- reply{b, err}
	}()
	select {
	case r := <-ch:
		if r.err != nil {
			w.kill()
			return nil, r.err
		}
		if bytes.Contains(r.b, []byte(`"code": "INTERNAL"`)) {
			w.kill() // the op crashed inside the worker
		} else {
			e.putWorker(component, w)
		}
		return r.b, nil
	case <-ctx.Done():
		w.kill()
		return nil, ctx.Err()
	}
}

// NewExec builds an Exec for the flagship root.
func NewExec(root string) *Exec {
	return &Exec{Root: root, Python: "python3", Timeout: 60 * time.Second, stats: map[string]*Stat{}}
}

type envelope struct {
	OK       bool            `json:"ok"`
	Result   json.RawMessage `json:"result"`
	Evidence json.RawMessage `json:"evidence"`
	Error    *struct {
		Code    string          `json:"code"`
		Message string          `json:"message"`
		Native  json.RawMessage `json:"native"`
	} `json:"error"`
}

// Call runs one adapter op. req must canonicalise (no floats); out may be nil.
func (e *Exec) Call(ctx context.Context, component, op string, req, out any) (Evidence, error) {
	start := time.Now()
	ev, err := e.call(ctx, component, op, req, out)
	ms := time.Since(start).Milliseconds()
	ev.DurationMS = ms
	e.mu.Lock()
	s := e.stats[component+"."+op]
	if s == nil {
		s = &Stat{}
		e.stats[component+"."+op] = s
	}
	s.Calls++
	s.TotalMS += ms
	if ms > s.MaxMS {
		s.MaxMS = ms
	}
	if err != nil {
		s.Errors++
	}
	e.mu.Unlock()
	return ev, err
}

func (e *Exec) call(ctx context.Context, component, op string, req, out any) (Evidence, error) {
	ev := Evidence{Component: component, Op: op}
	if req == nil {
		req = map[string]any{}
	}
	body, err := canon.Marshal(req)
	if err != nil {
		return ev, &Error{component, op, "INVALID_INPUT", err.Error(), nil}
	}
	if _, ok := ctx.Deadline(); !ok && e.Timeout > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, e.Timeout)
		defer cancel()
	}
	var stdout bytes.Buffer
	var runErr error
	if e.Workers > 0 && !oneShotOnly[op] {
		var b []byte
		b, runErr = e.roundTrip(ctx, component, op, body)
		stdout.Write(b)
	} else {
		cmd := exec.CommandContext(ctx, e.Python, filepath.Join(e.Root, "adapters", component, "adapter.py"), op)
		cmd.Stdin = bytes.NewReader(body)
		cmd.Env = append(childEnv(), e.Env...)
		var stderr bytes.Buffer
		cmd.Stdout, cmd.Stderr = &stdout, &stderr
		runErr = cmd.Run()
	}
	var env envelope
	if jerr := json.Unmarshal(bytes.TrimSpace(stdout.Bytes()), &env); jerr != nil {
		msg := "adapter produced no envelope"
		if ctx.Err() != nil {
			msg = "adapter call timed out: " + ctx.Err().Error()
		} else if runErr != nil {
			msg += ": " + runErr.Error()
		}
		return ev, &Error{component, op, "UNAVAILABLE", msg, nil}
	}
	if !env.OK {
		if env.Error == nil {
			return ev, &Error{component, op, "INTERNAL", "adapter returned ok=false without an error", nil}
		}
		return ev, &Error{component, op, env.Error.Code, env.Error.Message, env.Error.Native}
	}
	if err := json.Unmarshal(env.Evidence, &ev); err != nil {
		return ev, &Error{component, op, "CONTRACT_MISMATCH", "bad evidence block: " + err.Error(), nil}
	}
	ev.Component, ev.Op, ev.Extra = component, op, env.Evidence
	// The adapter states the hash of its result; verify it so a truncated or altered result cannot pass.
	got, err := canon.Hash(env.Result)
	if err != nil || got != ev.OutputHash {
		return ev, &Error{component, op, "CONTRACT_MISMATCH", "result does not match its stated output_hash", nil}
	}
	if out != nil {
		dec := json.NewDecoder(bytes.NewReader(env.Result))
		dec.UseNumber()
		if err := dec.Decode(out); err != nil {
			return ev, &Error{component, op, "CONTRACT_MISMATCH", "result does not decode: " + err.Error(), nil}
		}
	}
	return ev, nil
}

// childEnv passes through only what an adapter needs: no credentials.
func childEnv() []string {
	keep := []string{"PATH", "HOME", "TMPDIR", "LANG", "TRADING_MODE", "TRADING_INDIA_ROOT", "IATP_SCENARIO", "IATP_BUILD_DIR",
		"IATP_RUN_DIR", "IATP_PYTHON", "GOCACHE", "GOMODCACHE", "GOPATH"}
	var out []string
	for _, k := range keep {
		if v, ok := os.LookupEnv(k); ok {
			out = append(out, k+"="+v)
		}
	}
	return out
}

// Stats returns a copy of the call accounting.
func (e *Exec) Stats() map[string]Stat {
	e.mu.Lock()
	defer e.mu.Unlock()
	out := make(map[string]Stat, len(e.stats))
	for k, v := range e.stats {
		out[k] = *v
	}
	return out
}

// Fake is an in-memory Caller for unit tests and fault injection.
type Fake struct {
	mu       sync.Mutex
	Handlers map[string]func(req json.RawMessage) (any, error)
	Calls    []string
}

// Call implements Caller.
func (f *Fake) Call(_ context.Context, component, op string, req, out any) (Evidence, error) {
	key := component + "." + op
	f.mu.Lock()
	f.Calls = append(f.Calls, key)
	h := f.Handlers[key]
	f.mu.Unlock()
	ev := Evidence{Component: component, Op: op, ComponentRevision: "fake", ScenarioID: "fake"}
	if h == nil {
		return ev, &Error{component, op, "UNAVAILABLE", "no fake handler", nil}
	}
	body, err := canon.Marshal(req)
	if err != nil {
		return ev, &Error{component, op, "INVALID_INPUT", err.Error(), nil}
	}
	res, err := h(body)
	if err != nil {
		return ev, err
	}
	raw, err := canon.Marshal(res)
	if err != nil {
		return ev, &Error{component, op, "CONTRACT_MISMATCH", err.Error(), nil}
	}
	ev.InputHash, ev.OutputHash = canon.HashBytes(body), canon.HashBytes(raw)
	if out != nil {
		dec := json.NewDecoder(bytes.NewReader(raw))
		dec.UseNumber()
		if err := dec.Decode(out); err != nil {
			return ev, &Error{component, op, "CONTRACT_MISMATCH", err.Error(), nil}
		}
	}
	return ev, nil
}

// Count returns how many times component.op was called.
func (f *Fake) Count(key string) int {
	f.mu.Lock()
	defer f.mu.Unlock()
	n := 0
	for _, c := range f.Calls {
		if c == key {
			n++
		}
	}
	return n
}
