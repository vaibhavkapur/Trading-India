package redact

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"testing"
)

const raw = "synthetic-token-value-0123456789"

func TestSecretNeverPrintsItself(t *testing.T) {
	s := NewSecret(raw)
	type holder struct {
		Name  string
		Token Secret
		Ptr   *Secret
	}
	h := holder{Name: "n", Token: s, Ptr: &s}
	j, err := json.Marshal(h)
	if err != nil {
		t.Fatal(err)
	}
	outputs := map[string]string{
		"%v": fmt.Sprintf("%v", s), "%+v": fmt.Sprintf("%+v", s), "%#v": fmt.Sprintf("%#v", s), "%s": fmt.Sprintf("%s", s),
		"%q": fmt.Sprintf("%q", s), "%x": fmt.Sprintf("%x", s), "%d": fmt.Sprintf("%d", s),
		"struct %+v": fmt.Sprintf("%+v", h), "struct %#v": fmt.Sprintf("%#v", h), "pointer": fmt.Sprintf("%v", &s),
		"Sprint": fmt.Sprint(s), "json": string(j), "String": s.String(),
		"error": fmt.Errorf("failed with %v", s).Error(),
	}
	for name, out := range outputs {
		if strings.Contains(out, raw) || strings.Contains(out, fmt.Sprintf("%x", raw)) {
			t.Errorf("%s exposes the secret: %s", name, out)
		}
	}
	if !strings.Contains(outputs["json"], Placeholder) {
		t.Errorf("json = %s", j)
	}
	if s.Reveal() != raw {
		t.Error("Reveal does not return the value")
	}
	if !s.Equal(NewSecret(raw)) || s.Equal(NewSecret(raw+"x")) || s.Equal(Secret{}) {
		t.Error("Equal is wrong")
	}
	if !(Secret{}).IsZero() || s.IsZero() {
		t.Error("IsZero is wrong")
	}
}

func TestScrubRegisteredValues(t *testing.T) {
	r := NewRegistry()
	r.Add(raw, "short", "", raw)
	r.AddSecret(NewSecret("FXD0001"))
	if got := r.Values(); len(got) != 2 {
		t.Fatalf("registered %v; short and duplicate values must be ignored", got)
	}
	in := "calling with " + raw + " for client FXD0001, again " + raw + "; short stays"
	out := r.Scrub(in)
	if strings.Contains(out, raw) || strings.Contains(out, "FXD0001") {
		t.Fatalf("not scrubbed: %s", out)
	}
	if !strings.Contains(out, "short stays") || strings.Count(out, Placeholder) != 3 {
		t.Fatalf("over- or under-scrubbed: %s", out)
	}
	if r.Scrub("") != "" {
		t.Error("empty input changed")
	}
	var nilReg *Registry
	nilReg.Add("whatever-value")
	if nilReg.Values() != nil {
		t.Error("nil registry returned values")
	}
	// A nil registry still applies the pattern rules.
	if got := nilReg.Scrub("Authorization: Bearer syntheticbearervalue0123456789"); strings.Contains(got, "syntheticbearerv") {
		t.Errorf("nil registry did not scrub a bearer token: %s", got)
	}
}

// One registered value can contain another. Whatever the order they were
// added in, no fragment of the longer one may survive.
func TestScrubOverlappingValues(t *testing.T) {
	for _, order := range [][]string{{"FXD0001", "FXD0001-extended-credential"}, {"FXD0001-extended-credential", "FXD0001"}} {
		r := NewRegistry()
		r.Add(order...)
		out := r.Scrub("value=FXD0001-extended-credential end")
		if strings.Contains(out, "extended") || strings.Contains(out, "FXD0001") {
			t.Errorf("added as %v: fragment survived: %s", order, out)
		}
	}
}

func TestRegistryIsBounded(t *testing.T) {
	r := NewRegistry()
	for i := 0; i < maxRegistered+10; i++ {
		r.Add(fmt.Sprintf("synthetic-value-%06d", i))
	}
	vals := r.Values()
	if len(vals) != maxRegistered {
		t.Fatalf("registry holds %d values, want %d", len(vals), maxRegistered)
	}
	if vals[0] != "synthetic-value-000010" || vals[len(vals)-1] != fmt.Sprintf("synthetic-value-%06d", maxRegistered+9) {
		t.Fatalf("oldest values were not the ones dropped: %s .. %s", vals[0], vals[len(vals)-1])
	}
	// A dropped value can be registered again.
	r.Add("synthetic-value-000000")
	if got := r.Scrub("x synthetic-value-000000"); strings.Contains(got, "000000") {
		t.Error("re-added value is not scrubbed")
	}
}

func TestScrubPatterns(t *testing.T) {
	r := NewRegistry()
	jwt := "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiJzeW50aGV0aWMifQ" + ".c2lnbmF0dXJlLXN5bnRoZXRpYw" // split so the repository scan does not flag it
	cases := []struct{ in, mustNot, must string }{
		{"Authorization: Bearer syntheticbearervalue0123456789", "syntheticbearerv", "Bearer " + Placeholder},
		{"authorization: bearer syntheticbearervalue0123456789", "syntheticbearerv", Placeholder},
		{"Authorization: token examplekey123:exampleaccesstoken456", "exampleaccesstoken456", "token " + Placeholder},
		{"got " + jwt + " back", "eyJhbGci", Placeholder},
		{"GET /callback/upstox?code=synthcode123&state=synthstate456", "synthcode123", "code=" + Placeholder},
		{"GET /callback/upstox?code=synthcode123&state=synthstate456", "synthstate456", "state=" + Placeholder},
		{"/cb?request_token=synthreq789&action=login&status=success", "synthreq789", "action=login"},
		{"/cb?tokenId=synthtokenid42", "synthtokenid42", Placeholder},
		{"body: client_secret=synthsecret1&grant_type=authorization_code", "synthsecret1", "grant_type=authorization_code"},
		{"api_key=synthkey1 checksum=synthsum1 totp=123456 pin=4321", "synthkey1", Placeholder},
		{"api_key=synthkey1 checksum=synthsum1 totp=123456 pin=4321", "123456", Placeholder},
		{"api_key=synthkey1 checksum=synthsum1 totp=123456 pin=4321", "4321", Placeholder},
		{"api_key=synthkey1 checksum=synthsum1 totp=123456 pin=4321", "synthsum1", Placeholder},
		{"ACCESS_TOKEN=UPPERCASEVALUE", "UPPERCASEVALUE", Placeholder},
	}
	for _, c := range cases {
		out := r.Scrub(c.in)
		if strings.Contains(out, c.mustNot) {
			t.Errorf("Scrub(%q) = %q still contains %q", c.in, out, c.mustNot)
		}
		if !strings.Contains(out, c.must) {
			t.Errorf("Scrub(%q) = %q, want it to contain %q", c.in, out, c.must)
		}
	}
	// Ordinary operator-facing prose must stay readable.
	for _, plain := range []string{
		"token has expired; the user must reauthorize",
		"token was revoked",
		"bearer of bad news",
		"handle hnd_0123456789abcdef denied: AUTH_EXPIRED",
		"status=ok broker=upstox mode=fixture",
		"the state did not match any pending login",
	} {
		if got := r.Scrub(plain); got != plain {
			t.Errorf("Scrub changed harmless text %q to %q", plain, got)
		}
	}
}

func TestSensitiveKey(t *testing.T) {
	for _, k := range []string{"access_token", "Authorization", "Set-Cookie", "client_secret", "API_KEY", "apiKey", "state", "code", "url", "query",
		"body", "nonce", "password", "vault_passphrase", "request_token", "totp", "otp", "pin", "checksum", "app_id", "credential_ref"} {
		if !SensitiveKey(k) {
			t.Errorf("SensitiveKey(%q) = false", k)
		}
	}
	for _, k := range []string{"token_id", "token_status", "token_generation", "broker", "mode", "account_ref_id", "handle_id", "error_code", "path", "status", "duration_ms"} {
		if SensitiveKey(k) {
			t.Errorf("SensitiveKey(%q) = true; the audit trail needs this value", k)
		}
	}
}

type stringer struct{ s string }

func (s stringer) String() string { return s.s }

func TestHandlerRedactsEverything(t *testing.T) {
	for _, format := range []string{"json", "text"} {
		t.Run(format, func(t *testing.T) {
			var buf bytes.Buffer
			reg := NewRegistry()
			reg.Add(raw)
			var inner slog.Handler = slog.NewJSONHandler(&buf, &slog.HandlerOptions{Level: slog.LevelDebug})
			if format == "text" {
				inner = slog.NewTextHandler(&buf, &slog.HandlerOptions{Level: slog.LevelDebug})
			}
			log := slog.New(NewHandler(inner, reg))

			type payload struct{ Inner string }
			log.Info("message with "+raw,
				"access_token", "unregistered-token-value-A",
				"note", "inline "+raw,
				"err", errors.New("upstream said "+raw),
				"secret_typed", NewSecret("unregistered-token-value-B"),
				"plain_typed", NewSecret("unregistered-token-value-C"),
				"stringer", stringer{"via stringer " + raw},
				"struct", payload{Inner: raw},
				"url", "https://api.example.invalid/x?harmless=1",
				"header", "Bearer unregisteredsyntheticvalue0123456789",
				slog.Group("req", slog.String("authorization", "unregistered-token-value-D"), slog.String("detail", raw),
					slog.Group("deep", slog.String("cookie", "unregistered-token-value-E"), slog.Any("v", stringer{raw}))),
				"count", 3, "ok", true, "token_id", "tok_0123456789abcdef",
			)
			log.With("password", "unregistered-token-value-F", "ctx", raw).WithGroup("g").Warn("second", "api_key", "unregistered-token-value-G", "x", raw)
			log.Debug("debug " + raw)

			out := buf.String()
			for _, leak := range []string{raw, "unregistered-token-value-", "unregisteredsyntheticvalue", "api.example.invalid"} {
				if strings.Contains(out, leak) {
					t.Errorf("log output contains %q:\n%s", leak, out)
				}
			}
			for _, keep := range []string{"tok_0123456789abcdef", "count", "second", "message with", "upstream said"} {
				if !strings.Contains(out, keep) {
					t.Errorf("log output lost %q:\n%s", keep, out)
				}
			}
			if strings.Count(out, "\n") != 3 {
				t.Errorf("expected 3 records:\n%s", out)
			}
		})
	}
}

func TestHandlerRespectsLevel(t *testing.T) {
	var buf bytes.Buffer
	log := slog.New(NewHandler(slog.NewTextHandler(&buf, &slog.HandlerOptions{Level: slog.LevelWarn}), NewRegistry()))
	log.Info("dropped")
	log.Warn("kept")
	if strings.Contains(buf.String(), "dropped") || !strings.Contains(buf.String(), "kept") {
		t.Errorf("level filtering is wrong: %s", buf.String())
	}
}
