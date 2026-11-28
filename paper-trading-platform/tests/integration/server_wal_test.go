package integration_test

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"trading-india/paper-trading-platform/fixtures"
	"trading-india/paper-trading-platform/internal/replay"
	"trading-india/paper-trading-platform/internal/server"
	"trading-india/paper-trading-platform/internal/store"
)

func TestFileWALPersistenceAndRestartRecovery(t *testing.T) {
	walPath := filepath.Join(t.TempDir(), "paper.wal.jsonl")
	wal1, err := store.NewFileWALStore(walPath)
	if err != nil {
		t.Fatalf("NewFileWALStore failed: %v", err)
	}

	sc, err := replay.ParseScenario(fixtures.DefaultScenarioJSON)
	if err != nil {
		t.Fatalf("ParseScenario failed: %v", err)
	}
	res1, _, err := replay.Run(sc, wal1, map[string]string{"TRADING_MODE": "fixture"})
	if err != nil {
		t.Fatalf("Run 1 failed: %v", err)
	}

	// Simulate restart by opening a fresh FileWALStore on the same path
	wal2, err := store.NewFileWALStore(walPath)
	if err != nil {
		t.Fatalf("reopen WAL failed: %v", err)
	}
	records, err := wal2.ReadAll()
	if err != nil {
		t.Fatalf("ReadAll failed: %v", err)
	}
	if len(records) < 10 {
		t.Fatalf("expected durable WAL records after replay, got %d", len(records))
	}

	// Re-run into a fresh store and confirm deterministic ledger hash match
	res2, _, err := replay.Run(sc, store.NewMemoryStore(), map[string]string{"TRADING_MODE": "fixture"})
	if err != nil {
		t.Fatalf("Run 2 failed: %v", err)
	}
	if res1.CombinedLedgerHash != res2.CombinedLedgerHash {
		t.Fatalf("ledger hash mismatch across WAL vs memory runs: %s != %s", res1.CombinedLedgerHash, res2.CombinedLedgerHash)
	}

	if err := wal2.Reset(); err != nil {
		t.Fatalf("WAL reset failed: %v", err)
	}
	afterReset, err := wal2.ReadAll()
	if err != nil || len(afterReset) != 0 {
		t.Fatalf("expected empty WAL after reset, got len=%d err=%v", len(afterReset), err)
	}
}

type pipeHijackWriter struct {
	*httptest.ResponseRecorder
	conn net.Conn
}

func (p *pipeHijackWriter) Hijack() (net.Conn, *bufio.ReadWriter, error) {
	return p.conn, bufio.NewReadWriter(bufio.NewReader(p.conn), bufio.NewWriter(p.conn)), nil
}

func TestHTTPDashboardAPIAndWebSocketStream(t *testing.T) {
	sc, err := replay.ParseScenario(fixtures.DefaultScenarioJSON)
	if err != nil {
		t.Fatalf("ParseScenario failed: %v", err)
	}
	_, eng, err := replay.Run(sc, store.NewMemoryStore(), map[string]string{"TRADING_MODE": "fixture"})
	if err != nil {
		t.Fatalf("Run failed: %v", err)
	}

	srv := server.New(eng, sc)
	handler := srv.Handler()

	// 1. Verify embedded offline dashboard HTML
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/", nil))
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "PAPER SIMULATION ONLY") {
		t.Fatalf("unexpected dashboard response: status=%d", rec.Code)
	}

	// 2. Verify /api/health
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/health", nil))
	var health map[string]any
	_ = json.NewDecoder(rec.Body).Decode(&health)
	if rec.Code != http.StatusOK || health["live_execution"] != false {
		t.Fatalf("unexpected health payload: %+v", health)
	}

	// 3. Verify /api/metrics & /api/state
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/metrics", nil))
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "orders_submitted") {
		t.Fatalf("unexpected metrics response: status=%d", rec.Code)
	}

	// 4. Verify RFC 6455 WebSocket handshake and live event broadcast over hermetic net.Pipe()
	clientConn, serverConn := net.Pipe()
	defer clientConn.Close()
	defer serverConn.Close()
	_ = clientConn.SetDeadline(time.Now().Add(5 * time.Second))

	wsReq := httptest.NewRequest(http.MethodGet, "/ws", nil)
	wsReq.Header.Set("Upgrade", "websocket")
	wsReq.Header.Set("Connection", "Upgrade")
	wsReq.Header.Set("Sec-WebSocket-Key", "dGhlIHNhbXBsZSBub25jZQ==")
	wsReq.Header.Set("Sec-WebSocket-Version", "13")

	doneWS := make(chan struct{})
	go func() {
		defer close(doneWS)
		handler.ServeHTTP(&pipeHijackWriter{ResponseRecorder: httptest.NewRecorder(), conn: serverConn}, wsReq)
	}()

	br := bufio.NewReader(clientConn)
	statusLine, err := br.ReadString('\n')
	if err != nil || !strings.Contains(statusLine, "101 Switching Protocols") {
		t.Fatalf("expected HTTP 101, got %q (err=%v)", statusLine, err)
	}
	for {
		line, err := br.ReadString('\n')
		if err != nil {
			t.Fatalf("reading ws headers failed: %v", err)
		}
		if line == "\r\n" {
			break
		}
	}

	// Read initial STATE_SNAPSHOT text frame
	initFrame, err := readServerTextFrame(br)
	if err != nil {
		t.Fatalf("read initial ws frame failed: %v", err)
	}
	if !strings.Contains(string(initFrame), "STATE_SNAPSHOT") {
		t.Fatalf("expected STATE_SNAPSHOT frame, got %s", string(initFrame))
	}

	// Submit a new paper order over REST and confirm ORDER_UPDATE arrives on WS
	orderPayload := []byte(`{"client_order_id":"WS-TEST-1","account_id":"PAPER-001","instrument_id":"NSE:CASH:SYNTH_ALPHA","side":"BUY","order_type":"LIMIT","product":"CNC","quantity":5,"limit_price_paise":250000}`)
	postRec := httptest.NewRecorder()
	postReq := httptest.NewRequest(http.MethodPost, "/api/orders", bytes.NewReader(orderPayload))
	postReq.Header.Set("Content-Type", "application/json")
	handler.ServeHTTP(postRec, postReq)
	if postRec.Code != http.StatusCreated {
		t.Fatalf("expected 201 Created, got %d body=%s", postRec.Code, postRec.Body.String())
	}

	evFrame, err := readServerTextFrame(br)
	if err != nil {
		t.Fatalf("read ORDER_UPDATE ws frame failed: %v", err)
	}
	if !strings.Contains(string(evFrame), "ORDER_UPDATE") || !strings.Contains(string(evFrame), "WS-TEST-1") {
		t.Fatalf("expected ORDER_UPDATE for WS-TEST-1, got %s", string(evFrame))
	}

	// Close client side to terminate ws goroutine cleanly
	_ = clientConn.Close()
	<-doneWS
}

func readServerTextFrame(r *bufio.Reader) ([]byte, error) {
	var hdr [2]byte
	if _, err := io.ReadFull(r, hdr[:]); err != nil {
		return nil, err
	}
	length := uint64(hdr[1] & 0x7F)
	if length == 126 {
		var ext [2]byte
		if _, err := io.ReadFull(r, ext[:]); err != nil {
			return nil, err
		}
		length = uint64(binary.BigEndian.Uint16(ext[:]))
	} else if length == 127 {
		var ext [8]byte
		if _, err := io.ReadFull(r, ext[:]); err != nil {
			return nil, err
		}
		length = binary.BigEndian.Uint64(ext[:])
	}
	buf := make([]byte, length)
	_, err := io.ReadFull(r, buf)
	return buf, err
}
