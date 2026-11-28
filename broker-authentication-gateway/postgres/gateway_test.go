package postgres

import (
	"context"
	"database/sql"
	"io"
	"net/http"
	"net/url"
	"strings"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway"
)

const baseURL = "http://127.0.0.1:8787"

func openGateway(t *testing.T, dsn, dataDir string) *gateway.Gateway {
	t.Helper()
	ctx := context.Background()
	st, err := Open(ctx, dsn, contract.ModeFixture)
	if err != nil {
		t.Fatal(err)
	}
	gw, err := gateway.Open(ctx, gateway.Config{Mode: contract.ModeFixture, DataDir: dataDir, PublicBaseURL: baseURL, Store: st})
	if err != nil {
		_ = st.Close()
		t.Fatal(err)
	}
	return gw
}

func get(t *testing.T, gw *gateway.Gateway, handleID, rawURL string) (int, contract.Code) {
	t.Helper()
	req, _ := http.NewRequest(http.MethodGet, rawURL, nil)
	resp, err := gw.Client(handleID, gateway.AccessRequest{Mode: contract.ModeFixture, Consumer: "reader"}).Do(req)
	if err != nil {
		return 0, contract.CodeOf(err)
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	return resp.StatusCode, ""
}

// The whole gateway running on PostgreSQL metadata: login, access through a
// handle, restart, replay rejection, revocation, and a check that the database
// never holds a credential.
func TestGatewayOnPostgres(t *testing.T) {
	dsn := requireDSN(t)
	dropSchemas(t, dsn)
	ctx := context.Background()
	dir := t.TempDir()
	gw := openGateway(t, dsn, dir)

	acct, err := gw.RegisterAccount(ctx, contract.BrokerUpstox, "main")
	if err != nil {
		t.Fatal(err)
	}
	ticket, err := gw.StartLogin(ctx, acct.ID)
	if err != nil {
		t.Fatal(err)
	}
	redirect, err := gw.FixtureConsent(ticket.AuthURL.Reveal(), true)
	if err != nil {
		t.Fatal(err)
	}
	u, _ := url.Parse(redirect)
	if _, err := gw.CompleteLogin(ctx, acct.Broker, u.Query(), ticket.Nonce.Reveal()); err != nil {
		t.Fatalf("complete login: %v", err)
	}
	h, err := gw.GrantHandle(ctx, acct.ID, "reader", []contract.Scope{contract.ScopeProfileRead}, 0)
	if err != nil {
		t.Fatal(err)
	}
	profile := baseURL + gateway.FixtureBrokerPath + "/upstox/v2/user/profile"
	if status, code := get(t, gw, h.ID, profile); status != http.StatusOK {
		t.Fatalf("authorized call: status %d, code %s", status, code)
	}
	secrets := gw.KnownSecrets()
	if len(secrets) == 0 {
		t.Fatal("the gateway knows no secrets after a login; the leak check below would be vacuous")
	}

	// Restart: metadata comes back from PostgreSQL. The synthetic broker is in
	// memory, so after a restart it no longer knows the old token and answers
	// 401, exactly as a real broker does once it has ended a session.
	if err := gw.Close(); err != nil {
		t.Fatal(err)
	}
	gw = openGateway(t, dsn, dir)
	defer gw.Close()
	if hh, err := gw.Handles(ctx, acct.ID); err != nil || len(hh) != 1 || hh[0].ID != h.ID || hh[0].Status != contract.HandleActive {
		t.Fatalf("handles after restart = %+v, %v", hh, err)
	}
	if status, code := get(t, gw, h.ID, profile); status != http.StatusUnauthorized {
		t.Fatalf("call after restart: status %d, code %s; want the broker's 401", status, code)
	}
	// The 401 marked the token expired, so the next call never leaves the gateway.
	if status, code := get(t, gw, h.ID, profile); status != 0 || code != contract.CodeAuthExpired {
		t.Fatalf("call after the broker rejected the token: status %d, code %s", status, code)
	}
	// The consumed login cannot be replayed after the restart.
	if _, err := gw.CompleteLogin(ctx, acct.Broker, u.Query(), ticket.Nonce.Reveal()); !contract.IsCode(err, contract.CodeSessionReplayed) {
		t.Fatalf("replayed callback after restart: %v, want %s", err, contract.CodeSessionReplayed)
	}
	// Reauthorizing restores the same handle.
	ticket2, err := gw.StartLogin(ctx, acct.ID)
	if err != nil {
		t.Fatal(err)
	}
	redirect2, err := gw.FixtureConsent(ticket2.AuthURL.Reveal(), true)
	if err != nil {
		t.Fatal(err)
	}
	u2, _ := url.Parse(redirect2)
	tok2, err := gw.CompleteLogin(ctx, acct.Broker, u2.Query(), ticket2.Nonce.Reveal())
	if err != nil {
		t.Fatalf("reauthorize: %v", err)
	}
	if tok2.Generation != 2 {
		t.Fatalf("reauthorized token generation = %d, want 2", tok2.Generation)
	}
	if status, code := get(t, gw, h.ID, profile); status != http.StatusOK {
		t.Fatalf("call after reauthorization: status %d, code %s", status, code)
	}
	secrets = append(secrets, gw.KnownSecrets()...)

	res, err := gw.Revoke(ctx, acct.ID, "test")
	if err != nil {
		t.Fatal(err)
	}
	if res.HandlesRevoked != 1 || !res.SecretPurged {
		t.Fatalf("revoke = %+v", res)
	}
	if status, code := get(t, gw, h.ID, profile); status != 0 || code != contract.CodeAuthRevoked {
		t.Fatalf("call after revocation: status %d, code %s", status, code)
	}

	// No credential in any column of any table.
	db, err := sql.Open("pgx", dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	rows, err := db.Query(`SELECT table_name FROM information_schema.tables WHERE table_schema = 'authgw_fixture'`)
	if err != nil {
		t.Fatal(err)
	}
	var tables []string
	for rows.Next() {
		var n string
		if err := rows.Scan(&n); err != nil {
			t.Fatal(err)
		}
		tables = append(tables, n)
	}
	rows.Close()
	if len(tables) < 8 {
		t.Fatalf("found only %d tables: %v", len(tables), tables)
	}
	total := 0
	for _, tbl := range tables {
		rs, err := db.Query(`SELECT row_to_json(t)::text FROM authgw_fixture.` + tbl + ` t`)
		if err != nil {
			t.Fatal(err)
		}
		for rs.Next() {
			var row string
			if err := rs.Scan(&row); err != nil {
				t.Fatal(err)
			}
			total++
			for _, s := range secrets {
				if strings.Contains(row, s) {
					t.Errorf("table %s holds a credential", tbl)
				}
			}
		}
		rs.Close()
	}
	if total < 8 {
		t.Fatalf("scanned only %d rows; expected accounts, sessions, tokens, handles and audit events", total)
	}
}
