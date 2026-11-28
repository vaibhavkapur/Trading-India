package obs

import (
	"io"
	"log/slog"
	"regexp"
)

// sensitiveKey matches attribute names whose values must never be logged.
var sensitiveKey = regexp.MustCompile(`(?i)(token|secret|authorization|password|api[_-]?key|credential|cookie)`)

// Redacted replaces the value of a sensitive attribute.
const Redacted = "[REDACTED]"

// NewLogger returns a JSON logger. Attributes whose key looks like a
// credential are redacted whatever their value, in addition to the Secret
// type redacting itself; the two guards are independent on purpose.
func NewLogger(w io.Writer, level slog.Level) *slog.Logger {
	h := slog.NewJSONHandler(w, &slog.HandlerOptions{
		Level: level,
		ReplaceAttr: func(_ []string, a slog.Attr) slog.Attr {
			if sensitiveKey.MatchString(a.Key) {
				return slog.String(a.Key, Redacted)
			}
			return a
		},
	})
	return slog.New(h)
}
