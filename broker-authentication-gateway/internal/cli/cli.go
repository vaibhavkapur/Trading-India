// Package cli implements the authgateway command line.
package cli

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/config"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/demo"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/httpapi"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/report"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/vault"
)

// Hooks lets a build add what the dependency-free core leaves out.
type Hooks struct {
	// OpenPostgres opens the PostgreSQL store. The default binary has no
	// database driver; the authgateway-pg binary supplies one.
	OpenPostgres func(ctx context.Context, dsn string, mode contract.Mode) (store.Store, error)
}

// Env is the process environment the CLI runs in.
type Env struct {
	Environ []string
	Stdin   io.Reader
	Stdout  io.Writer
	Stderr  io.Writer
	Hooks   Hooks
}

type command struct {
	name  string
	usage string
	help  string
	run   func(ctx context.Context, c *ctxt, args []string) error
}

type ctxt struct {
	env Env
}

func commands() []command {
	return []command{
		{"serve", "serve", "Run the HTTP API: login redirect, callback, health, metrics, admin.", cmdServe},
		{"demo", "demo [--json FILE]", "Run the offline end-to-end demo against the synthetic fixture broker.", cmdDemo},
		{"report", "report [--out DIR] [--tests FILE] [--bench FILE] [--lint FILE] [--postgres-tests FILE]", "Write the machine-readable validation report.", cmdReport},
		{"brokers", "brokers [--markdown]", "Show each broker's documented authorization flow and prerequisites.", cmdBrokers},
		{"genkey", "genkey --out FILE", "Create a vault key file readable only by you.", cmdGenKey},
		{"account-add", "account-add --broker B --label L", "Register one of your accounts under a local label.", cmdAccountAdd},
		{"account-list", "account-list", "List registered accounts.", cmdAccountList},
		{"key-login", "key-login --account ID", "Request a token after you approved the API key on the broker's site (Groww).", cmdKeyLogin},
		{"token-import", "token-import --account ID [--expires-at RFC3339]", "Import a token you generated in the broker's console. Reads the token from stdin.", cmdTokenImport},
		{"token", "token --account ID", "Show token metadata (never the token).", cmdToken},
		{"status", "status", "Show health and per-account authorization state.", cmdStatus},
		{"capabilities", "capabilities --account ID [--refresh]", "Show the capability snapshot; --refresh runs the read-only probes.", cmdCapabilities},
		{"attest-static-ip", "attest-static-ip --account ID --configured=BOOL [--ip IP] [--reference TEXT]", "Record what you configured in the broker's console. Changes nothing at the broker.", cmdAttest},
		{"handle-grant", "handle-grant --account ID --consumer NAME --scopes a,b [--ttl 8h]", "Grant a consumer a scoped handle.", cmdHandleGrant},
		{"handle-list", "handle-list --account ID", "List handles for an account.", cmdHandleList},
		{"handle-revoke", "handle-revoke --id ID", "Revoke one handle.", cmdHandleRevoke},
		{"revoke", "revoke --account ID [--reason TEXT]", "End all access to an account: token, secret and every handle.", cmdRevoke},
		{"audit", "audit [--after SEQ] [--limit N]", "Print redacted audit events.", cmdAudit},
		{"sweep", "sweep", "Expire and purge tokens whose time has passed.", cmdSweep},
		{"env", "env [--example]", "List the environment variables the gateway reads.", cmdEnv},
	}
}

// Run executes the CLI and returns the process exit code.
func Run(ctx context.Context, args []string, env Env) int {
	if len(args) == 0 || args[0] == "help" || args[0] == "-h" || args[0] == "--help" {
		usage(env.Stdout)
		return 0
	}
	for _, c := range commands() {
		if c.name != args[0] {
			continue
		}
		err := c.run(ctx, &ctxt{env: env}, args[1:])
		var ce *contract.Error
		switch {
		case err == nil, errors.Is(err, flag.ErrHelp):
			return 0
		case errors.Is(err, errUsage):
			return 2
		case errors.As(err, &ce):
			// Contract errors carry messages written to be shown.
			fmt.Fprintf(env.Stderr, "error: %s: %s\n", ce.Code, ce.Message)
		default:
			// Anything else is reported by type only, so a wrapped path or
			// payload cannot reach the terminal.
			fmt.Fprintf(env.Stderr, "error: %s: unexpected failure (%T)\n", contract.CodeInternal, err)
		}
		return 1
	}
	fmt.Fprintf(env.Stderr, "unknown command %q\n\n", args[0])
	usage(env.Stderr)
	return 2
}

func usage(w io.Writer) {
	fmt.Fprint(w, `authgateway: broker authentication gateway

Holds broker sessions for your own accounts and hands adapters scoped handles
instead of tokens. Default mode is fixture: offline and synthetic. There is no
live execution mode; live_read_only can never place, modify or cancel an order.

Usage: authgateway <command> [flags]

`)
	for _, c := range commands() {
		fmt.Fprintf(w, "  %s\n      %s\n", c.usage, c.help)
	}
	fmt.Fprint(w, `
Configuration comes from environment variables (authgateway env). Commands that
change state open the data directory directly, so stop "serve" first or use the
admin HTTP API while it is running.
`)
}

func (c *ctxt) flags(name string) *flag.FlagSet {
	fs := flag.NewFlagSet(name, flag.ContinueOnError)
	fs.SetOutput(c.env.Stderr)
	return fs
}

// errUsage reports bad arguments. The flag package has already printed the
// details and the command's flags.
var errUsage = errors.New("invalid arguments")

func parseFlags(fs *flag.FlagSet, args []string) error {
	switch err := fs.Parse(args); {
	case err == nil:
	case errors.Is(err, flag.ErrHelp):
		return err
	default:
		return errUsage
	}
	if fs.NArg() > 0 {
		fmt.Fprintf(fs.Output(), "unexpected argument %q\n", fs.Arg(0))
		return errUsage
	}
	return nil
}

func (c *ctxt) json(v any) error {
	enc := json.NewEncoder(c.env.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(v)
}

// open reads the configuration and opens the gateway.
func (c *ctxt) open(ctx context.Context) (*gateway.Gateway, config.Settings, error) {
	s, err := config.FromEnviron(c.env.Environ)
	if err != nil {
		return nil, s, err
	}
	var h slog.Handler
	opts := &slog.HandlerOptions{Level: s.LogLevel}
	if s.LogFormat == "text" {
		h = slog.NewTextHandler(c.env.Stderr, opts)
	} else {
		h = slog.NewJSONHandler(c.env.Stderr, opts)
	}
	s.Gateway.Logger = slog.New(h)
	if s.StoreKind == "postgres" {
		if c.env.Hooks.OpenPostgres == nil {
			return nil, s, contract.Errorf(contract.CodeConfigInvalid, "this binary has no PostgreSQL driver; build and run postgres/cmd/authgateway-pg instead")
		}
		st, err := c.env.Hooks.OpenPostgres(ctx, s.PostgresDSN.Reveal(), s.Gateway.Mode)
		if err != nil {
			return nil, s, err
		}
		s.Gateway.Store = st
	}
	gw, err := gateway.Open(ctx, s.Gateway)
	return gw, s, err
}

// with opens the gateway, runs fn and closes it.
func (c *ctxt) with(ctx context.Context, fn func(gw *gateway.Gateway, s config.Settings) error) error {
	gw, s, err := c.open(ctx)
	if err != nil {
		return err
	}
	defer gw.Close()
	return fn(gw, s)
}

func need(name, v string) error {
	if v == "" {
		return contract.Errorf(contract.CodeInvalidInput, "--%s is required", name)
	}
	return nil
}

func cmdServe(ctx context.Context, c *ctxt, args []string) error {
	if err := parseFlags(c.flags("serve"), args); err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, s config.Settings) error {
		h, err := gw.Handler(gateway.HandlerOptions{AdminToken: s.AdminToken, ExtraHosts: []string{s.ListenAddr}})
		if err != nil {
			return err
		}
		srv := &http.Server{
			Addr: s.ListenAddr, Handler: h,
			ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second,
			WriteTimeout: 60 * time.Second, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 32 << 10,
		}
		sctx, cancel := context.WithCancel(ctx)
		defer cancel()
		go gw.RunSweeper(sctx, s.SweepInterval)
		fmt.Fprintf(c.env.Stderr, "authgateway: mode=%s listening on http://%s (admin endpoints %s)\n", gw.Mode(), s.ListenAddr,
			map[bool]string{true: "enabled", false: "disabled: AUTHGW_ADMIN_TOKEN is not set"}[!s.AdminToken.IsZero()])
		if gw.Mode().Offline() {
			fmt.Fprintf(c.env.Stderr, "authgateway: offline mode; every broker is the synthetic fixture broker served at %s%s\n", s.Gateway.PublicBaseURL, gateway.FixtureBrokerPath)
		}
		err = httpapi.Serve(sctx, srv)
		if err == http.ErrServerClosed {
			return nil
		}
		return err
	})
}

func cmdDemo(ctx context.Context, c *ctxt, args []string) error {
	fs := c.flags("demo")
	out := fs.String("json", "", "also write the machine-readable report to this file")
	if err := parseFlags(fs, args); err != nil {
		return err
	}
	rep, err := demo.Run(ctx, c.env.Stdout)
	if err != nil {
		return err
	}
	if *out != "" {
		raw, err := json.MarshalIndent(rep, "", "  ")
		if err != nil {
			return err
		}
		if err := os.WriteFile(*out, append(raw, '\n'), 0o644); err != nil {
			return contract.Errorf(contract.CodeInvalidInput, "could not write the --json file")
		}
	}
	if !rep.Passed {
		return contract.Errorf(contract.CodeInternal, "the demo did not behave as expected")
	}
	return nil
}

func cmdReport(ctx context.Context, c *ctxt, args []string) error {
	fs := c.flags("report")
	out := fs.String("out", "reports", "output directory")
	tests := fs.String("tests", "", "go test -json output to summarise")
	bench := fs.String("bench", "", "go test -bench output to summarise")
	lint := fs.String("lint", "", "lint results (JSON lines) to include")
	pg := fs.String("postgres-tests", "", "go test -json output from the postgres module, if its opt-in tests were run")
	if err := parseFlags(fs, args); err != nil {
		return err
	}
	res, err := report.Build(ctx, report.Inputs{OutDir: *out, TestJSON: *tests, BenchText: *bench, LintJSON: *lint, PostgresTestJSON: *pg})
	if err != nil {
		return err
	}
	fmt.Fprintf(c.env.Stdout, "wrote %s\n", strings.Join(res.Files, "\nwrote "))
	fmt.Fprintf(c.env.Stdout, "overall: %s\n", res.Overall)
	if res.Overall != "pass" {
		return contract.Errorf(contract.CodeInternal, "validation report is not a pass: %s", res.Overall)
	}
	return nil
}

func cmdBrokers(_ context.Context, c *ctxt, args []string) error {
	fs := c.flags("brokers")
	md := fs.Bool("markdown", false, "print the matrix as Markdown")
	if err := parseFlags(fs, args); err != nil {
		return err
	}
	if *md {
		_, err := io.WriteString(c.env.Stdout, gateway.MatrixMarkdown())
		return err
	}
	return c.json(gateway.Descriptors())
}

func cmdGenKey(_ context.Context, c *ctxt, args []string) error {
	fs := c.flags("genkey")
	out := fs.String("out", "", "key file to create; fails if it exists")
	if err := parseFlags(fs, args); err != nil {
		return err
	}
	if err := need("out", *out); err != nil {
		return err
	}
	if err := vault.WriteKeyFile(*out); err != nil {
		return err
	}
	fmt.Fprintf(c.env.Stdout, "wrote %s (mode 0600). Keep it out of version control and back it up; without it the vault cannot be opened.\n", *out)
	return nil
}

func cmdAccountAdd(ctx context.Context, c *ctxt, args []string) error {
	fs := c.flags("account-add")
	b := fs.String("broker", "", "upstox, zerodha, dhan or groww")
	label := fs.String("label", "", "local alias, e.g. main (not your client ID)")
	if err := parseFlags(fs, args); err != nil {
		return err
	}
	bk, err := contract.ParseBroker(*b)
	if err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, s config.Settings) error {
		acct, err := gw.RegisterAccount(ctx, bk, *label)
		if err != nil {
			return err
		}
		return c.json(map[string]any{
			"account":   acct,
			"login_url": strings.TrimSuffix(s.Gateway.PublicBaseURL, "/") + "/v1/login/start?account=" + url.QueryEscape(acct.ID),
			"next":      "Run `authgateway serve` and open login_url in your browser, or use key-login / token-import where the broker has no redirect flow.",
		})
	})
}

func cmdAccountList(ctx context.Context, c *ctxt, args []string) error {
	if err := parseFlags(c.flags("account-list"), args); err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		accts, err := gw.Accounts(ctx)
		if err != nil {
			return err
		}
		return c.json(map[string]any{"mode": gw.Mode(), "accounts": accts})
	})
}

func accountFlag(c *ctxt, name string, args []string, extra func(fs *flag.FlagSet)) (string, error) {
	fs := c.flags(name)
	id := fs.String("account", "", "account reference ID (acct_...)")
	if extra != nil {
		extra(fs)
	}
	if err := parseFlags(fs, args); err != nil {
		return "", err
	}
	return *id, need("account", *id)
}

func cmdKeyLogin(ctx context.Context, c *ctxt, args []string) error {
	id, err := accountFlag(c, "key-login", args, nil)
	if err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		tok, err := gw.KeyLogin(ctx, id)
		if err != nil {
			return err
		}
		return c.json(tok)
	})
}

func cmdTokenImport(ctx context.Context, c *ctxt, args []string) error {
	var expires string
	id, err := accountFlag(c, "token-import", args, func(fs *flag.FlagSet) {
		fs.StringVar(&expires, "expires-at", "", "expiry as RFC 3339, when the token does not state one")
	})
	if err != nil {
		return err
	}
	var exp *time.Time
	if expires != "" {
		t, err := time.Parse(time.RFC3339, expires)
		if err != nil {
			return contract.Errorf(contract.CodeInvalidInput, "--expires-at must be RFC 3339, e.g. 2026-12-30T03:30:00+05:30")
		}
		exp = &t
	}
	// The token comes from stdin so that it never appears in the process
	// list or shell history.
	const maxToken = 16 << 10
	line, err := bufio.NewReaderSize(io.LimitReader(c.env.Stdin, maxToken+1), maxToken+1).ReadString('\n')
	if err != nil && err != io.EOF {
		return contract.Errorf(contract.CodeInvalidInput, "could not read the token from stdin")
	}
	if len(line) > maxToken {
		// Never import a silently truncated credential.
		return contract.Errorf(contract.CodeInvalidInput, "the token on stdin is longer than %d bytes", maxToken)
	}
	token := strings.TrimSpace(line)
	if token == "" {
		return contract.Errorf(contract.CodeInvalidInput, "no token on stdin")
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		tok, err := gw.ImportToken(ctx, id, gateway.NewSecret(token), exp)
		if err != nil {
			return err
		}
		return c.json(tok)
	})
}

func cmdToken(ctx context.Context, c *ctxt, args []string) error {
	id, err := accountFlag(c, "token", args, nil)
	if err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		tok, err := gw.Token(ctx, id)
		if err != nil {
			return err
		}
		return c.json(tok)
	})
}

func cmdStatus(ctx context.Context, c *ctxt, args []string) error {
	if err := parseFlags(c.flags("status"), args); err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		return c.json(gw.Health(ctx))
	})
}

func cmdCapabilities(ctx context.Context, c *ctxt, args []string) error {
	var refresh bool
	id, err := accountFlag(c, "capabilities", args, func(fs *flag.FlagSet) {
		fs.BoolVar(&refresh, "refresh", false, "run the read-only probes now")
	})
	if err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		snap, err := gw.Capabilities(ctx, id, refresh)
		if err != nil {
			return err
		}
		return c.json(snap)
	})
}

func cmdAttest(ctx context.Context, c *ctxt, args []string) error {
	var configured bool
	var ip, ref string
	id, err := accountFlag(c, "attest-static-ip", args, func(fs *flag.FlagSet) {
		fs.BoolVar(&configured, "configured", false, "whether you have configured a static IP at the broker")
		fs.StringVar(&ip, "ip", "", "the address you configured; only a masked form is stored")
		fs.StringVar(&ref, "reference", "", "where and when you checked, in your own words")
	})
	if err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		ev, err := gw.AttestStaticIP(ctx, id, configured, ip, ref)
		if err != nil {
			return err
		}
		return c.json(ev)
	})
}

func cmdHandleGrant(ctx context.Context, c *ctxt, args []string) error {
	var consumer, scopes string
	var ttl time.Duration
	id, err := accountFlag(c, "handle-grant", args, func(fs *flag.FlagSet) {
		fs.StringVar(&consumer, "consumer", "", "name of the adapter that will use the handle")
		fs.StringVar(&scopes, "scopes", "", "comma-separated: profile.read,portfolio.read,orders.read,marketdata.read,orders.write")
		fs.DurationVar(&ttl, "ttl", 0, "handle lifetime; 0 means bounded only by the token")
	})
	if err != nil {
		return err
	}
	sc, err := contract.ParseScopes(strings.Split(scopes, ","))
	if err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		h, err := gw.GrantHandle(ctx, id, consumer, sc, ttl)
		if err != nil {
			return err
		}
		return c.json(h)
	})
}

func cmdHandleList(ctx context.Context, c *ctxt, args []string) error {
	id, err := accountFlag(c, "handle-list", args, nil)
	if err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		if _, err := gw.Account(ctx, id); err != nil {
			return err
		}
		hs, err := gw.Handles(ctx, id)
		if err != nil {
			return err
		}
		return c.json(map[string]any{"handles": hs})
	})
}

func cmdHandleRevoke(ctx context.Context, c *ctxt, args []string) error {
	fs := c.flags("handle-revoke")
	id := fs.String("id", "", "handle ID (hnd_...)")
	if err := parseFlags(fs, args); err != nil {
		return err
	}
	if err := need("id", *id); err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		if err := gw.RevokeHandle(ctx, *id, "cli_request"); err != nil {
			return err
		}
		return c.json(map[string]string{"handle_id": *id, "status": "revoked"})
	})
}

func cmdRevoke(ctx context.Context, c *ctxt, args []string) error {
	var reason string
	id, err := accountFlag(c, "revoke", args, func(fs *flag.FlagSet) {
		fs.StringVar(&reason, "reason", "user_requested", "short reason recorded in the audit trail")
	})
	if err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		res, err := gw.Revoke(ctx, id, reason)
		if err != nil {
			return err
		}
		return c.json(res)
	})
}

func cmdAudit(ctx context.Context, c *ctxt, args []string) error {
	fs := c.flags("audit")
	after := fs.Int64("after", 0, "only events after this sequence number")
	limit := fs.Int("limit", 200, "maximum events")
	if err := parseFlags(fs, args); err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		evs, err := gw.Audit(ctx, *after, *limit)
		if err != nil {
			return err
		}
		enc := json.NewEncoder(c.env.Stdout)
		for _, e := range evs {
			if err := enc.Encode(e); err != nil {
				return err
			}
		}
		return nil
	})
}

func cmdSweep(ctx context.Context, c *ctxt, args []string) error {
	if err := parseFlags(c.flags("sweep"), args); err != nil {
		return err
	}
	return c.with(ctx, func(gw *gateway.Gateway, _ config.Settings) error {
		res, err := gw.Sweep(ctx)
		if err != nil {
			return err
		}
		return c.json(res)
	})
}

func cmdEnv(_ context.Context, c *ctxt, args []string) error {
	fs := c.flags("env")
	example := fs.Bool("example", false, "print the contents of .env.example")
	if err := parseFlags(fs, args); err != nil {
		return err
	}
	if *example {
		_, err := io.WriteString(c.env.Stdout, config.ExampleEnv())
		return err
	}
	for _, v := range config.Vars() {
		line := v.Name
		if v.Default != "" {
			line += " (default " + v.Default + ")"
		}
		if v.Secret {
			line += " [secret]"
		}
		fmt.Fprintf(c.env.Stdout, "%s\n    %s\n", line, v.Help)
	}
	return nil
}
