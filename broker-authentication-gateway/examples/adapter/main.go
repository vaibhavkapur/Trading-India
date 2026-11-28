// Command adapter shows how a broker adapter uses the gateway: it never sees
// a token. It asks for a scoped handle and makes its HTTP calls through the
// client the gateway gives it; the gateway decides each request and signs the
// ones it allows.
//
// It runs offline in fixture mode against the synthetic broker:
//
//	go run ./examples/adapter
//
// The only step that is simulated is the user's: where a person would approve
// the login on the broker's page, the example calls FixtureConsent, which
// exists only for the synthetic broker.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/url"
	"os"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway"
)

const baseURL = "http://127.0.0.1:8787"

func main() {
	if err := run(context.Background(), os.Stdout); err != nil {
		log.Fatal(err)
	}
}

func run(ctx context.Context, out io.Writer) error {
	dir, err := os.MkdirTemp("", "authgw-example-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)

	gw, err := gateway.Open(ctx, gateway.Config{Mode: contract.ModeFixture, DataDir: dir, PublicBaseURL: baseURL})
	if err != nil {
		return err
	}
	defer gw.Close()

	// 1. The user registers an account under a local label and logs in.
	acct, err := gw.RegisterAccount(ctx, contract.BrokerUpstox, "main")
	if err != nil {
		return err
	}
	ticket, err := gw.StartLogin(ctx, acct.ID)
	if err != nil {
		return err
	}
	redirect, err := gw.FixtureConsent(ticket.AuthURL.Reveal(), true) // the user's step, simulated
	if err != nil {
		return err
	}
	cb, err := url.Parse(redirect)
	if err != nil {
		return err
	}
	tok, err := gw.CompleteLogin(ctx, acct.Broker, cb.Query(), ticket.Nonce.Reveal())
	if err != nil {
		return err
	}
	fmt.Fprintf(out, "authorized: token %s expires %s (%s); the token itself stays in the vault\n",
		tok.ID, tok.ExpiresAt.Format("2006-01-02T15:04Z"), tok.ExpiryBasis)

	// 2. The adapter is granted a handle limited to what it needs.
	const consumer = "portfolio-reader"
	h, err := gw.GrantHandle(ctx, acct.ID, consumer, []contract.Scope{contract.ScopeProfileRead, contract.ScopePortfolioRead}, 0)
	if err != nil {
		return err
	}
	// The adapter states its own mode with every request. A handle from one
	// mode is refused in another.
	client := gw.Client(h.ID, gateway.AccessRequest{Mode: contract.ModeFixture, Consumer: consumer})
	api := baseURL + gateway.FixtureBrokerPath + "/upstox"

	// 3. A permitted read.
	resp, err := client.Get(api + "/v2/user/profile")
	if err != nil {
		return err
	}
	var profile struct {
		Data struct {
			Exchanges []string `json:"exchanges"`
		} `json:"data"`
	}
	err = json.NewDecoder(resp.Body).Decode(&profile)
	resp.Body.Close()
	if err != nil {
		return err
	}
	fmt.Fprintf(out, "read profile: HTTP %d, exchanges %v\n", resp.StatusCode, profile.Data.Exchanges)

	// 4. A request outside the handle's scopes never leaves the gateway.
	_, err = client.Post(api+"/v2/order/place", "application/json", nil)
	fmt.Fprintf(out, "place order with a read-only handle: refused with %s\n", contract.CodeOf(err))

	// 5. Capabilities are checked, not assumed.
	if _, err := gw.Capabilities(ctx, acct.ID, true); err != nil {
		return err
	}
	fmt.Fprintf(out, "exchange.NSE: %s\n", verdict(gw.RequireCapability(ctx, acct.ID, "exchange.NSE")))
	fmt.Fprintf(out, "exchange.MCX: %s\n", verdict(gw.RequireCapability(ctx, acct.ID, "exchange.MCX")))

	// 6. The user revokes. The same client stops working at once.
	if _, err := gw.Revoke(ctx, acct.ID, "example_finished"); err != nil {
		return err
	}
	_, err = client.Get(api + "/v2/user/profile")
	fmt.Fprintf(out, "read profile after revocation: refused with %s\n", contract.CodeOf(err))
	return nil
}

func verdict(err error) string {
	if err == nil {
		return "supported"
	}
	return "refused with " + string(contract.CodeOf(err))
}
