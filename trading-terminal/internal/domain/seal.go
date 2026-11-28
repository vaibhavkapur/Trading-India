package domain

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"strings"
)

// CanonicalTicketHash produces a deterministic SHA-256 digest of all economically and operationally
// relevant OrderTicket terms so any post-approval mutation is immediately detected.
func CanonicalTicketHash(t OrderTicket) string {
	pricePart := "NONE"
	if t.LimitPricePaise != nil {
		pricePart = fmt.Sprintf("%d", *t.LimitPricePaise)
	}
	canonical := strings.Join([]string{
		"v1",
		strings.TrimSpace(t.AccountID),
		strings.ToLower(strings.TrimSpace(t.Broker)),
		strings.TrimSpace(t.InstrumentID),
		strings.ToUpper(strings.TrimSpace(t.Exchange)),
		strings.ToUpper(strings.TrimSpace(t.Symbol)),
		strings.ToUpper(strings.TrimSpace(t.Side)),
		strings.ToUpper(strings.TrimSpace(t.OrderType)),
		strings.ToUpper(strings.TrimSpace(t.Product)),
		fmt.Sprintf("%d", t.Quantity),
		pricePart,
		strings.ToLower(strings.TrimSpace(string(t.ExecutionMode))),
	}, "|")
	sum := sha256.Sum256([]byte(canonical))
	return hex.EncodeToString(sum[:])
}

// ComputeApprovalDigest computes the HMAC-SHA256 seal binding an ApprovalReceipt to its exact RiskPreview terms.
func ComputeApprovalDigest(secret []byte, previewID, accountID, ticketHash string, refPrice, marginReq, charges int64, mode ExecutionMode, expiresAt string) string {
	payload := fmt.Sprintf("v1|%s|%s|%s|%d|%d|%d|%s|%s",
		previewID, accountID, ticketHash, refPrice, marginReq, charges, mode, expiresAt)
	mac := hmac.New(sha256.New, secret)
	mac.Write([]byte(payload))
	return hex.EncodeToString(mac.Sum(nil))
}

// VerifyApprovalDigest performs a constant-time check of an ApprovalReceipt's cryptographic seal.
func VerifyApprovalDigest(secret []byte, r ApprovalReceipt) bool {
	expected := ComputeApprovalDigest(
		secret,
		r.PreviewID,
		r.AccountID,
		r.TicketHash,
		r.ReferencePricePaise,
		r.MarginRequiredPaise,
		r.TotalChargesPaise,
		r.ExecutionMode,
		r.ExpiresAt,
	)
	return hmac.Equal([]byte(expected), []byte(r.PreviewDigest))
}

// RedactAccountRef returns a deterministic, non-reversible 12-char correlation reference for logs/metrics.
func RedactAccountRef(accountID string) string {
	sum := sha256.Sum256([]byte("terminal-acct-ref|" + accountID))
	return "acct_" + hex.EncodeToString(sum[:6])
}
