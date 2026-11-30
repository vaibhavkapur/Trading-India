package coordinator

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/money"
)

// account is an identity.accounts row.
type account struct {
	Ref, WorkspaceID, Broker, Alias string
	PaperExecution                  bool
}

func (s *Service) account(ctx context.Context, q querier, ref, workspace string) (account, error) {
	var a account
	err := q.QueryRow(ctx, "SELECT account_ref, workspace_id, broker, alias, paper_execution FROM identity.accounts WHERE account_ref=$1", ref).
		Scan(&a.Ref, &a.WorkspaceID, &a.Broker, &a.Alias, &a.PaperExecution)
	if errors.Is(err, pgx.ErrNoRows) || (err == nil && a.WorkspaceID != workspace) {
		// Another workspace's account is indistinguishable from a missing one.
		return a, errNotFound
	}
	return a, err
}

// grant is the currently effective grant for an account.
type grant struct {
	ID           string
	Version      int
	OwnerID      string
	Capabilities []string
	IssuedAt     time.Time
	ExpiresAt    time.Time
	RevokedAt    *time.Time
}

func (g grant) has(capability string) bool {
	for _, c := range g.Capabilities {
		if c == capability {
			return true
		}
	}
	return false
}

// activeGrant returns the grant that authorises capability on the account at
// now, or the reason there is none. Revocation and expiry are evaluated on
// every call; nothing is cached.
func (s *Service) activeGrant(ctx context.Context, q querier, accountRef, workspace, capability string, now time.Time) (grant, string, error) {
	rows, err := q.Query(ctx, `SELECT grant_id, grant_version, owner_id, capabilities, issued_at, expires_at, revoked_at
		FROM identity.grants WHERE account_ref=$1 AND workspace_id=$2 AND mode=$3 ORDER BY grant_version DESC`, accountRef, workspace, string(s.Mode))
	if err != nil {
		return grant{}, "", err
	}
	defer rows.Close()
	reason := "no grant for this account in this workspace"
	for rows.Next() {
		var g grant
		if err := rows.Scan(&g.ID, &g.Version, &g.OwnerID, &g.Capabilities, &g.IssuedAt, &g.ExpiresAt, &g.RevokedAt); err != nil {
			return grant{}, "", err
		}
		switch {
		case g.RevokedAt != nil && !g.RevokedAt.After(now):
			reason = "grant " + g.ID + " was revoked"
		case !now.Before(g.ExpiresAt):
			reason = "grant " + g.ID + " has expired"
		case now.Before(g.IssuedAt):
			reason = "grant " + g.ID + " is not yet valid"
		case !g.has(capability):
			reason = "grant " + g.ID + " does not include " + capability
		default:
			return g, "", rows.Err()
		}
	}
	return grant{}, reason, rows.Err()
}

// Terms are the exact, immutable order terms a proposal's hash covers.
type Terms struct {
	Mode        string `json:"mode"`
	WorkspaceID string `json:"workspace_id"`
	AccountRef  string `json:"account_ref"`
	Broker      string `json:"broker"`
	ListingID   string `json:"listing_id"`
	Side        string `json:"side"`
	Quantity    int64  `json:"quantity"`
	OrderType   string `json:"order_type"`
	LimitPaise  int64  `json:"limit_paise"`
	Product     string `json:"product"`
	TIF         string `json:"tif"`
	Route       struct {
		Broker   string `json:"broker"`
		Exchange string `json:"exchange"`
	} `json:"route"`
	FeeCeilingPaise     int64  `json:"fee_ceiling_paise"`
	PolicyRevision      string `json:"policy_revision"`
	FeeScheduleRevision string `json:"fee_schedule_revision"`
	ExpiresAt           string `json:"expires_at"`
}

// Notional is quantity x limit price. It must stay inside the range every
// contract document can carry exactly (2^53-1 paise); beyond that it is an overflow.
func (t Terms) Notional() (int64, error) {
	n, err := money.MulQty(money.Paise(t.LimitPaise), t.Quantity)
	if err == nil && int64(n) > 1<<53-1 {
		err = money.ErrOverflow
	}
	return int64(n), err
}

// localRisk is the outcome of the reservation-aware account checks.
type localRisk struct {
	Reasons       []string // non-empty = denied
	CashAvailable int64
	FreeUnits     int64
	ReservePaise  int64 // cash to reserve for a BUY
	ExposurePaise int64 // notional counted toward exposure while open
}

// checkLocalRisk evaluates the account-level limits that must hold atomically
// with the reservation: free cash (BUY), free shares (SELL, no short selling),
// open-order count, gross exposure, single-name concentration and daily
// turnover — each including every open reservation. When lock is true the
// account row is locked FOR UPDATE, which serialises concurrent submissions on
// one account. An input the check needs but cannot find (a price, a balance)
// denies; it is never treated as zero.
func (s *Service) checkLocalRisk(ctx context.Context, tx querier, t Terms, now time.Time, lock bool) (localRisk, error) {
	var lr localRisk
	r := s.Sc.Policy.Risk
	notional, err := t.Notional()
	if err != nil {
		lr.Reasons = append(lr.Reasons, "notional overflows exact arithmetic")
		return lr, nil
	}
	lr.ExposurePaise = notional
	if notional > r.MaxOrderNotionalPaise {
		lr.Reasons = append(lr.Reasons, fmt.Sprintf("order notional %s exceeds the fixture limit %s", money.Paise(notional), money.Paise(r.MaxOrderNotionalPaise)))
	}
	suffix := ""
	if lock {
		suffix = " FOR UPDATE"
	}
	var cash int64
	err = tx.QueryRow(ctx, "SELECT cash_paise FROM ledger.paper_accounts WHERE account_ref=$1"+suffix, t.AccountRef).Scan(&cash)
	if errors.Is(err, pgx.ErrNoRows) {
		lr.Reasons = append(lr.Reasons, "account has no paper balance; paper execution is not enabled for it")
		return lr, nil
	}
	if err != nil {
		return lr, err
	}
	var reservedCash, reservedExposure, openOrders int64
	if err := tx.QueryRow(ctx, `SELECT COALESCE(SUM(reserved_paise),0), COALESCE(SUM(exposure_paise),0), COUNT(*)
		FROM workflow.reservations WHERE account_ref=$1 AND status='open'`, t.AccountRef).Scan(&reservedCash, &reservedExposure, &openOrders); err != nil {
		return lr, err
	}
	lr.CashAvailable = cash - reservedCash
	if openOrders >= r.MaxOpenOrdersPerAccount {
		lr.Reasons = append(lr.Reasons, fmt.Sprintf("account already has %d open orders (limit %d)", openOrders, r.MaxOpenOrdersPerAccount))
	}

	// Value current paper positions at the route broker's last price.
	rows, err := tx.Query(ctx, `SELECT p.listing_id, p.quantity, q.last_paise FROM ledger.paper_positions p
		LEFT JOIN reference.quotes q ON q.listing_id = p.listing_id AND q.broker = $2 WHERE p.account_ref=$1`, t.AccountRef, t.Broker)
	if err != nil {
		return lr, err
	}
	var holdingsValue, nameValue, heldUnits int64
	var unpriced []string
	for rows.Next() {
		var listing string
		var qty int64
		var last *int64
		if err := rows.Scan(&listing, &qty, &last); err != nil {
			rows.Close()
			return lr, err
		}
		if listing == t.ListingID {
			heldUnits = qty
		}
		if qty == 0 {
			continue
		}
		if last == nil {
			unpriced = append(unpriced, listing)
			continue
		}
		v, err := money.MulQty(money.Paise(*last), qty)
		if err != nil {
			rows.Close()
			return lr, err
		}
		holdingsValue += int64(v)
		if sameSecurity(listing, t.ListingID) {
			nameValue += int64(v)
		}
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return lr, err
	}
	if len(unpriced) > 0 {
		lr.Reasons = append(lr.Reasons, "exposure cannot be evaluated: no price for "+strings.Join(unpriced, ", "))
	}

	switch t.Side {
	case "BUY":
		lr.ReservePaise = notional + t.FeeCeilingPaise
		if lr.CashAvailable < lr.ReservePaise {
			lr.Reasons = append(lr.Reasons, fmt.Sprintf("insufficient free cash: need %s including the fee ceiling, %s available after open reservations",
				money.Paise(lr.ReservePaise), money.Paise(lr.CashAvailable)))
		}
		gross := holdingsValue + reservedExposure + notional
		if gross > r.MaxAccountGrossExposure {
			lr.Reasons = append(lr.Reasons, fmt.Sprintf("projected gross exposure %s exceeds the fixture limit %s", money.Paise(gross), money.Paise(r.MaxAccountGrossExposure)))
		}
		// Concentration of the name after the order, against holdings + cash. Integer cross-multiplication, no division.
		equity := holdingsValue + cash
		if equity > 0 && (nameValue+notional)*10000 > r.MaxSingleNameConcentration*equity {
			lr.Reasons = append(lr.Reasons, fmt.Sprintf("single-name concentration after the order would exceed %d bps of account equity", r.MaxSingleNameConcentration))
		}
	case "SELL":
		var reservedUnits int64
		if err := tx.QueryRow(ctx, `SELECT COALESCE(SUM(reserved_units),0) FROM workflow.reservations
			WHERE account_ref=$1 AND listing_id=$2 AND status='open' AND kind='shares'`, t.AccountRef, t.ListingID).Scan(&reservedUnits); err != nil {
			return lr, err
		}
		lr.FreeUnits = heldUnits - reservedUnits
		if lr.FreeUnits < t.Quantity {
			lr.Reasons = append(lr.Reasons, fmt.Sprintf("insufficient free shares: %d requested, %d free after pledges and open sell reservations (short selling is not permitted)",
				t.Quantity, lr.FreeUnits))
		}
	}

	var turnover int64
	if err := tx.QueryRow(ctx, `SELECT COALESCE(SUM(f.quantity * f.price_paise),0) FROM workflow.fill_refs f JOIN workflow.orders o USING (order_id)
		WHERE o.account_ref=$1`, t.AccountRef).Scan(&turnover); err != nil {
		return lr, err
	}
	if turnover+reservedExposure+notional > r.MaxDailyTurnoverPaise {
		lr.Reasons = append(lr.Reasons, fmt.Sprintf("daily turnover including open orders would exceed the fixture limit %s", money.Paise(r.MaxDailyTurnoverPaise)))
	}
	return lr, nil
}

// sameSecurity reports whether two listing ids are the same symbol on any venue.
func sameSecurity(a, b string) bool {
	return a[strings.LastIndex(a, ":")+1:] == b[strings.LastIndex(b, ":")+1:]
}

// checkQuote validates the route source's quote for a price-dependent
// decision: it must exist, be connected, be fresh at now, carry the side the
// order trades against, and the limit must be inside the permitted band.
func (s *Service) checkQuote(q Quote, found bool, t Terms, now time.Time) []string {
	r := s.Sc.Policy.Risk
	if !found {
		return []string{"no quote from " + t.Broker + " for " + t.ListingID}
	}
	var reasons []string
	switch q.Quality(now, r.MaxQuoteAgeMS) {
	case "gap":
		reasons = append(reasons, t.Broker+" feed is disconnected for this listing")
	case "unknown":
		reasons = append(reasons, "quote source time is unknown; freshness cannot be established")
	case "stale":
		reasons = append(reasons, fmt.Sprintf("quote is stale: %d ms old, limit %d ms", *q.AgeMS(now), r.MaxQuoteAgeMS))
	}
	ref := q.AskPaise
	side := "ask"
	if t.Side == "SELL" {
		ref, side = q.BidPaise, "bid"
	}
	if ref == nil {
		reasons = append(reasons, "quote has no "+side+"; a price-dependent preview cannot be produced")
		return reasons
	}
	diff := t.LimitPaise - *ref
	if diff < 0 {
		diff = -diff
	}
	if diff*10000 > r.LimitPriceBandBps**ref {
		reasons = append(reasons, fmt.Sprintf("limit %s is more than %d bps from the %s %s", money.Paise(t.LimitPaise), r.LimitPriceBandBps, side, money.Paise(*ref)))
	}
	return reasons
}
