// Package canon implements the platform's versioned canonical JSON form and
// content hashing ("platform.canon/v1").
//
// Rules (a strict subset of RFC 8785 JCS):
//   - UTF-8, object keys sorted by UTF-16 code unit order, no insignificant whitespace;
//   - numbers must be integers within the IEEE-754 safe range, written without
//     exponent, fraction, sign on zero or leading zeros. Fractions and exponents
//     are rejected: money and prices travel as integer paise or decimal strings;
//   - duplicate object keys are rejected;
//   - strings use the minimal JCS escaping.
//
// The same scheme is implemented in orchestrator/platform_contracts/canon.py and
// both are tested against contracts/canon-vectors.json.
package canon

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"sort"
	"strings"
	"unicode/utf16"
	"unicode/utf8"
)

// Scheme identifies this canonicalisation; it is recorded next to every hash.
const Scheme = "platform.canon/v1"

const maxSafeInt = 1<<53 - 1

// ErrNotCanonicalisable is wrapped by every rejection.
var ErrNotCanonicalisable = errors.New("canon: value cannot be canonicalised")

// Bytes returns the canonical form of a JSON document.
func Bytes(doc []byte) ([]byte, error) {
	if !utf8.Valid(doc) {
		return nil, fmt.Errorf("%w: invalid UTF-8", ErrNotCanonicalisable)
	}
	dec := json.NewDecoder(bytes.NewReader(doc))
	dec.UseNumber()
	var out bytes.Buffer
	if err := encodeValue(dec, &out); err != nil {
		return nil, err
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, fmt.Errorf("%w: trailing data", ErrNotCanonicalisable)
	}
	return out.Bytes(), nil
}

// Marshal canonicalises any Go value that encoding/json can encode.
func Marshal(v any) ([]byte, error) {
	raw, err := json.Marshal(v)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", ErrNotCanonicalisable, err)
	}
	return Bytes(raw)
}

// Hash returns "sha256:<hex>" over the canonical form of a JSON document.
func Hash(doc []byte) (string, error) {
	c, err := Bytes(doc)
	if err != nil {
		return "", err
	}
	return HashBytes(c), nil
}

// HashValue canonicalises and hashes a Go value.
func HashValue(v any) (string, error) {
	c, err := Marshal(v)
	if err != nil {
		return "", err
	}
	return HashBytes(c), nil
}

// HashBytes returns "sha256:<hex>" of raw bytes (no canonicalisation).
func HashBytes(b []byte) string {
	sum := sha256.Sum256(b)
	return "sha256:" + hex.EncodeToString(sum[:])
}

func encodeValue(dec *json.Decoder, out *bytes.Buffer) error {
	tok, err := dec.Token()
	if err != nil {
		return fmt.Errorf("%w: %v", ErrNotCanonicalisable, err)
	}
	return encodeToken(dec, tok, out)
}

func encodeToken(dec *json.Decoder, tok json.Token, out *bytes.Buffer) error {
	switch t := tok.(type) {
	case nil:
		out.WriteString("null")
	case bool:
		if t {
			out.WriteString("true")
		} else {
			out.WriteString("false")
		}
	case string:
		writeString(out, t)
	case json.Number:
		s, err := canonicalInt(string(t))
		if err != nil {
			return err
		}
		out.WriteString(s)
	case json.Delim:
		switch t {
		case '[':
			out.WriteByte('[')
			for i := 0; dec.More(); i++ {
				if i > 0 {
					out.WriteByte(',')
				}
				if err := encodeValue(dec, out); err != nil {
					return err
				}
			}
			if _, err := dec.Token(); err != nil {
				return fmt.Errorf("%w: %v", ErrNotCanonicalisable, err)
			}
			out.WriteByte(']')
		case '{':
			type member struct {
				key string
				val []byte
			}
			var members []member
			seen := map[string]bool{}
			for dec.More() {
				kt, err := dec.Token()
				if err != nil {
					return fmt.Errorf("%w: %v", ErrNotCanonicalisable, err)
				}
				k, ok := kt.(string)
				if !ok {
					return fmt.Errorf("%w: non-string key", ErrNotCanonicalisable)
				}
				if seen[k] {
					return fmt.Errorf("%w: duplicate key %q", ErrNotCanonicalisable, k)
				}
				seen[k] = true
				var vb bytes.Buffer
				if err := encodeValue(dec, &vb); err != nil {
					return err
				}
				members = append(members, member{k, vb.Bytes()})
			}
			if _, err := dec.Token(); err != nil {
				return fmt.Errorf("%w: %v", ErrNotCanonicalisable, err)
			}
			sort.Slice(members, func(i, j int) bool { return lessUTF16(members[i].key, members[j].key) })
			out.WriteByte('{')
			for i, m := range members {
				if i > 0 {
					out.WriteByte(',')
				}
				writeString(out, m.key)
				out.WriteByte(':')
				out.Write(m.val)
			}
			out.WriteByte('}')
		default:
			return fmt.Errorf("%w: unexpected delimiter %q", ErrNotCanonicalisable, t)
		}
	default:
		return fmt.Errorf("%w: unexpected token %T", ErrNotCanonicalisable, tok)
	}
	return nil
}

func canonicalInt(s string) (string, error) {
	if strings.ContainsAny(s, ".eE") {
		return "", fmt.Errorf("%w: non-integer number %s (use integer paise or a decimal string)", ErrNotCanonicalisable, s)
	}
	neg := strings.HasPrefix(s, "-")
	digits := strings.TrimPrefix(s, "-")
	if digits == "" {
		return "", fmt.Errorf("%w: bad number %q", ErrNotCanonicalisable, s)
	}
	if len(digits) > 16 {
		return "", fmt.Errorf("%w: integer %s outside the safe range", ErrNotCanonicalisable, s)
	}
	var v int64
	for _, c := range digits {
		if c < '0' || c > '9' {
			return "", fmt.Errorf("%w: bad number %q", ErrNotCanonicalisable, s)
		}
		v = v*10 + int64(c-'0')
	}
	if v > maxSafeInt {
		return "", fmt.Errorf("%w: integer %s outside the safe range", ErrNotCanonicalisable, s)
	}
	if v == 0 {
		return "0", nil // "-0" canonicalises to "0"
	}
	if neg {
		return fmt.Sprintf("-%d", v), nil
	}
	return fmt.Sprintf("%d", v), nil
}

func lessUTF16(a, b string) bool {
	ua, ub := utf16.Encode([]rune(a)), utf16.Encode([]rune(b))
	for i := 0; i < len(ua) && i < len(ub); i++ {
		if ua[i] != ub[i] {
			return ua[i] < ub[i]
		}
	}
	return len(ua) < len(ub)
}

const hexDigits = "0123456789abcdef"

func writeString(out *bytes.Buffer, s string) {
	out.WriteByte('"')
	for _, r := range s {
		switch r {
		case '"':
			out.WriteString(`\"`)
		case '\\':
			out.WriteString(`\\`)
		case '\b':
			out.WriteString(`\b`)
		case '\f':
			out.WriteString(`\f`)
		case '\n':
			out.WriteString(`\n`)
		case '\r':
			out.WriteString(`\r`)
		case '\t':
			out.WriteString(`\t`)
		default:
			if r < 0x20 {
				out.WriteString(`\u00`)
				out.WriteByte(hexDigits[r>>4])
				out.WriteByte(hexDigits[r&0xf])
			} else {
				out.WriteRune(r)
			}
		}
	}
	out.WriteByte('"')
}
