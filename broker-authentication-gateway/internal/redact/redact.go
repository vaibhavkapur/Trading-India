// Package redact keeps credentials out of logs, errors and serialised output.
//
// It provides three independent layers: a Secret type that refuses to print
// itself, a Registry of live secret values that are scrubbed from any string,
// and a slog handler that applies both plus key-name and pattern rules.
package redact

import (
	"context"
	"crypto/subtle"
	"fmt"
	"log/slog"
	"regexp"
	"sort"
	"strings"
	"sync"
)

// Placeholder replaces every redacted value.
const Placeholder = "[REDACTED]"

// Secret wraps credential material so it cannot leak through fmt, JSON or slog.
type Secret struct{ v string }

// NewSecret wraps a raw credential.
func NewSecret(raw string) Secret { return Secret{v: raw} }

// Reveal returns the raw value. Call it only where the value goes onto the
// wire to the broker or into the encrypted vault.
func (s Secret) Reveal() string { return s.v }

// IsZero reports whether the secret is empty.
func (s Secret) IsZero() bool { return s.v == "" }

// Equal compares two secrets in constant time.
func (s Secret) Equal(o Secret) bool {
	return subtle.ConstantTimeCompare([]byte(s.v), []byte(o.v)) == 1
}

func (s Secret) String() string               { return Placeholder }
func (s Secret) GoString() string             { return Placeholder }
func (s Secret) Format(f fmt.State, _ rune)   { _, _ = f.Write([]byte(Placeholder)) }
func (s Secret) MarshalText() ([]byte, error) { return []byte(Placeholder), nil }
func (s Secret) MarshalJSON() ([]byte, error) { return []byte(`"` + Placeholder + `"`), nil }
func (s Secret) LogValue() slog.Value         { return slog.StringValue(Placeholder) }

// minRegistered is the shortest value the registry will scrub. Shorter strings
// would cause false positives all over ordinary log text. Six covers broker
// client IDs, which are the shortest sensitive values the gateway handles.
const minRegistered = 6

// maxRegistered bounds memory; the oldest values are dropped first.
const maxRegistered = 4096

// Registry remembers live secret values and scrubs them from strings.
type Registry struct {
	mu     sync.RWMutex
	values []string // insertion order, for eviction
	// byLen holds the same values longest first. Scrubbing in that order
	// matters when one secret contains another: replacing the shorter one
	// first would leave the rest of the longer one in the output.
	byLen []string
	index map[string]struct{}
}

// NewRegistry returns an empty registry.
func NewRegistry() *Registry { return &Registry{index: map[string]struct{}{}} }

// Add registers raw secret values. Short and duplicate values are ignored.
func (r *Registry) Add(raw ...string) {
	if r == nil {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	changed := false
	for _, v := range raw {
		if len(v) < minRegistered {
			continue
		}
		if _, ok := r.index[v]; ok {
			continue
		}
		if len(r.values) >= maxRegistered {
			delete(r.index, r.values[0])
			r.values = r.values[1:]
		}
		r.values = append(r.values, v)
		r.index[v] = struct{}{}
		changed = true
	}
	if changed {
		r.byLen = append(r.byLen[:0:0], r.values...)
		sort.SliceStable(r.byLen, func(i, j int) bool { return len(r.byLen[i]) > len(r.byLen[j]) })
	}
}

// AddSecret registers a Secret.
func (r *Registry) AddSecret(s ...Secret) {
	for _, v := range s {
		r.Add(v.v)
	}
}

// Values returns a copy of the registered values. It exists for leak tests.
func (r *Registry) Values() []string {
	if r == nil {
		return nil
	}
	r.mu.RLock()
	defer r.mu.RUnlock()
	return append([]string(nil), r.values...)
}

var (
	// bearerRE matches "Bearer <token>" and Kite's "token <key>:<token>". The
	// length and colon requirements keep ordinary prose such as "token has
	// expired" intact.
	bearerRE = regexp.MustCompile(`(?i)\b(?:(bearer)\s+[A-Za-z0-9\-._~+/=]{16,}|(token)\s+[A-Za-z0-9\-._~]+:[A-Za-z0-9\-._~+/=]{8,})`)
	// jwtRE matches three base64url segments that start like a JWT.
	jwtRE = regexp.MustCompile(`\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}`)
	// paramRE matches sensitive key=value pairs in query strings, form bodies
	// and loosely formatted text.
	paramRE = regexp.MustCompile(`(?i)\b(access_token|extended_token|refresh_token|public_token|enctoken|request_token|token_?id|token|code|state|nonce|client_secret|api_secret|app_secret|secret|checksum|password|passphrase|totp|pin|api_key|app_id)=([^&\s"']+)`)
)

// Scrub removes registered secrets and anything that looks like a credential.
func (r *Registry) Scrub(s string) string {
	if s == "" {
		return s
	}
	if r != nil {
		r.mu.RLock()
		for _, v := range r.byLen {
			if strings.Contains(s, v) {
				s = strings.ReplaceAll(s, v, Placeholder)
			}
		}
		r.mu.RUnlock()
	}
	s = jwtRE.ReplaceAllString(s, Placeholder)
	s = bearerRE.ReplaceAllString(s, "${1}${2} "+Placeholder)
	s = paramRE.ReplaceAllString(s, "${1}="+Placeholder)
	return s
}

// sensitiveKeyParts are substrings of attribute keys whose values are always
// replaced, whatever they contain.
var sensitiveKeyParts = []string{
	"secret", "token", "password", "passphrase", "authorization", "cookie",
	"credential", "checksum", "api_key", "apikey", "app_id", "nonce", "totp",
	"otp", "pin",
}

// sensitiveKeysExact are whole keys that are always replaced.
var sensitiveKeysExact = map[string]bool{"code": true, "state": true, "query": true, "url": true, "body": true}

// safeKeys are keys that look sensitive by substring but only ever hold opaque
// gateway identifiers.
var safeKeys = map[string]bool{"token_id": true, "token_status": true, "token_generation": true}

// SensitiveKey reports whether a log attribute key must have its value hidden.
func SensitiveKey(key string) bool {
	k := strings.ToLower(key)
	if safeKeys[k] {
		return false
	}
	if sensitiveKeysExact[k] {
		return true
	}
	for _, part := range sensitiveKeyParts {
		if strings.Contains(k, part) {
			return true
		}
	}
	return false
}

// Handler is a slog.Handler that redacts every record before passing it on.
type Handler struct {
	inner slog.Handler
	reg   *Registry
}

// NewHandler wraps inner with redaction.
func NewHandler(inner slog.Handler, reg *Registry) *Handler {
	return &Handler{inner: inner, reg: reg}
}

// Enabled implements slog.Handler.
func (h *Handler) Enabled(ctx context.Context, l slog.Level) bool { return h.inner.Enabled(ctx, l) }

// Handle implements slog.Handler.
func (h *Handler) Handle(ctx context.Context, rec slog.Record) error {
	out := slog.NewRecord(rec.Time, rec.Level, h.reg.Scrub(rec.Message), rec.PC)
	rec.Attrs(func(a slog.Attr) bool {
		out.AddAttrs(h.attr(a))
		return true
	})
	return h.inner.Handle(ctx, out)
}

// WithAttrs implements slog.Handler.
func (h *Handler) WithAttrs(attrs []slog.Attr) slog.Handler {
	clean := make([]slog.Attr, len(attrs))
	for i, a := range attrs {
		clean[i] = h.attr(a)
	}
	return &Handler{inner: h.inner.WithAttrs(clean), reg: h.reg}
}

// WithGroup implements slog.Handler.
func (h *Handler) WithGroup(name string) slog.Handler {
	return &Handler{inner: h.inner.WithGroup(name), reg: h.reg}
}

func (h *Handler) attr(a slog.Attr) slog.Attr {
	if SensitiveKey(a.Key) {
		return slog.String(a.Key, Placeholder)
	}
	v := a.Value.Resolve()
	switch v.Kind() {
	case slog.KindGroup:
		group := v.Group()
		clean := make([]any, 0, len(group))
		for _, ga := range group {
			clean = append(clean, h.attr(ga))
		}
		return slog.Group(a.Key, clean...)
	case slog.KindString:
		return slog.String(a.Key, h.reg.Scrub(v.String()))
	case slog.KindAny:
		switch x := v.Any().(type) {
		case Secret, *Secret:
			return slog.String(a.Key, Placeholder)
		case error:
			return slog.String(a.Key, h.reg.Scrub(x.Error()))
		case fmt.Stringer:
			return slog.String(a.Key, h.reg.Scrub(x.String()))
		default:
			return slog.String(a.Key, h.reg.Scrub(fmt.Sprintf("%+v", x)))
		}
	default:
		return slog.Attr{Key: a.Key, Value: v}
	}
}
