// Package svcauth authenticates calls between the flagship's own processes.
//
// The BFF is the only process that talks to users. It forwards the
// authenticated principal to the coordinator in a header and signs the whole
// request (method, path, timestamp, principal, body hash) with a per-run
// service secret. The coordinator binds to loopback and rejects any request
// that does not verify, so reaching its port directly with a forged principal
// does not work.
package svcauth

import (
	"bytes"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strconv"
	"time"
)

const (
	hPrincipal = "X-Iatp-Principal"
	hTimestamp = "X-Iatp-Timestamp"
	hSignature = "X-Iatp-Signature"
	hService   = "X-Iatp-Service"
	maxSkew    = 30 * time.Second
	maxBody    = 1 << 20
)

// ErrUnauthenticated is returned when a request does not verify.
var ErrUnauthenticated = errors.New("svcauth: request is not signed by a trusted service")

func mac(secret []byte, method, uri, ts, service, principal string, body []byte) string {
	sum := sha256.Sum256(body)
	m := hmac.New(sha256.New, secret)
	for _, part := range []string{method, uri, ts, service, principal, hex.EncodeToString(sum[:])} {
		m.Write([]byte(part))
		m.Write([]byte{'\n'})
	}
	return hex.EncodeToString(m.Sum(nil))
}

// Sign attaches the principal and a signature to an outgoing request.
func Sign(req *http.Request, secret []byte, service string, principal any, body []byte) error {
	raw, err := json.Marshal(principal)
	if err != nil {
		return err
	}
	p := base64.RawURLEncoding.EncodeToString(raw)
	ts := strconv.FormatInt(time.Now().Unix(), 10)
	req.Header.Set(hPrincipal, p)
	req.Header.Set(hTimestamp, ts)
	req.Header.Set(hService, service)
	req.Header.Set(hSignature, mac(secret, req.Method, req.URL.RequestURI(), ts, service, p, body))
	return nil
}

// Verify checks the signature, decodes the principal into dst and returns the
// calling service's name and the request body (which it has consumed).
func Verify(r *http.Request, secret []byte, dst any) (service string, body []byte, err error) {
	body, err = io.ReadAll(io.LimitReader(r.Body, maxBody+1))
	if err != nil || len(body) > maxBody {
		return "", nil, ErrUnauthenticated
	}
	r.Body = io.NopCloser(bytes.NewReader(body))
	ts, p, service := r.Header.Get(hTimestamp), r.Header.Get(hPrincipal), r.Header.Get(hService)
	sec, perr := strconv.ParseInt(ts, 10, 64)
	if perr != nil || p == "" || service == "" {
		return "", nil, ErrUnauthenticated
	}
	if d := time.Since(time.Unix(sec, 0)); d > maxSkew || d < -maxSkew {
		return "", nil, ErrUnauthenticated
	}
	want := mac(secret, r.Method, r.URL.RequestURI(), ts, service, p, body)
	if !hmac.Equal([]byte(want), []byte(r.Header.Get(hSignature))) {
		return "", nil, ErrUnauthenticated
	}
	raw, derr := base64.RawURLEncoding.DecodeString(p)
	if derr != nil || json.Unmarshal(raw, dst) != nil {
		return "", nil, ErrUnauthenticated
	}
	return service, body, nil
}
