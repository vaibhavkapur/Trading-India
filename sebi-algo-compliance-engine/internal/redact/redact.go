// Package redact provides deterministic hashing and sensitive-field scrubbing
// so logs, audit entries, metrics, and reports never leak tokens, API secrets,
// PANs, or raw brokerage client identifiers.
package redact

import (
	"crypto/sha256"
	"encoding/hex"
	"regexp"
	"strings"
)

var (
	bearerRE   = regexp.MustCompile(`(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}`)
	kvSecretRE = regexp.MustCompile(`(?i)((?:api[_-]?key|api[_-]?secret|access[_-]?token|refresh[_-]?token|password|secret|authorization|x-api-key)\s*[:=]\s*["']?)[^\s"',;}]+`)
	panRE      = regexp.MustCompile(`\b[A-Z]{5}[0-9]{4}[A-Z]\b`)
)

// HashIdentifier returns a stable, non-reversible redacted hash suitable for
// correlating an account or investor entity in audit records without exposing
// raw identifiers.
func HashIdentifier(namespace, value string) string {
	v := strings.TrimSpace(value)
	if v == "" {
		return ""
	}
	sum := sha256.Sum256([]byte("sace.redact/v1:" + namespace + ":" + v))
	return namespace + "_" + hex.EncodeToString(sum[:8])
}

// MaskIP masks the final octet/segment of an IP address for log output while
// preserving network prefix context for diagnosis.
func MaskIP(ip string) string {
	ip = strings.TrimSpace(ip)
	if ip == "" {
		return ""
	}
	if strings.Contains(ip, ".") {
		parts := strings.Split(ip, ".")
		if len(parts) == 4 {
			return parts[0] + "." + parts[1] + "." + parts[2] + ".xxx"
		}
	}
	if strings.Contains(ip, ":") {
		parts := strings.Split(ip, ":")
		if len(parts) > 2 {
			return parts[0] + ":" + parts[1] + ":xxxx"
		}
	}
	return "[REDACTED_IP]"
}

// Text scrubs bearer tokens, common secret key/value patterns, and Indian PANs.
func Text(in string) string {
	if in == "" {
		return ""
	}
	out := bearerRE.ReplaceAllString(in, "${1}[REDACTED]")
	out = kvSecretRE.ReplaceAllString(out, "${1}[REDACTED]")
	out = panRE.ReplaceAllString(out, "[REDACTED_PAN]")
	return out
}
