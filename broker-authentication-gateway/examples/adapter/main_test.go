package main

import (
	"bytes"
	"context"
	"strings"
	"testing"
)

// The example is documentation that runs. This keeps it true.
func TestExample(t *testing.T) {
	var out bytes.Buffer
	if err := run(context.Background(), &out); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		"the token itself stays in the vault",
		"read profile: HTTP 200, exchanges [NSE BSE NFO]",
		"place order with a read-only handle: refused with SCOPE_DENIED",
		"exchange.NSE: supported",
		"exchange.MCX: refused with UNSUPPORTED_CAPABILITY",
		"read profile after revocation: refused with AUTH_REVOKED",
	} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("output lacks %q:\n%s", want, out.String())
		}
	}
}
