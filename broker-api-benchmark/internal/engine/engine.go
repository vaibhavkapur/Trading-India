// Package engine schedules probes: it turns plans into paired observation
// slots, sends each broker's probes through a shared rate limiter and collects
// raw samples. It knows nothing about statistics or reports.
package engine

import (
	"context"
	"hash/fnv"
	"log/slog"
	"math"
	"math/rand/v2"
	"net/http"
	"sort"
	"strconv"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/ratelimit"
)

// Environment is how the engine reaches brokers. The fixture and live
// environments implement it; the engine is identical for both.
type Environment interface {
	// Name is "simulated", "loopback" or "live".
	Name() string
	BaseURL(b domain.BrokerID) string
	// RoundTripper returns the transport of one probing stream.
	RoundTripper(b domain.BrokerID, policy domain.ConnPolicy) (http.RoundTripper, error)
	TickSource(b domain.BrokerID) (probe.TickSource, error)
	Credential(b domain.BrokerID) (brokers.Credential, error)
	CredentialSource() string
	Close()
}

// Observer receives events as they happen, for metrics. Implementations must
// be safe for concurrent use.
type Observer interface {
	Sample(s domain.Sample)
	Skipped(b domain.BrokerID, plan, reason string)
	Tick(b domain.BrokerID, plan string, hasSourceTs bool, ageNs int64)
	StreamConnect(b domain.BrokerID, plan string, status domain.Status)
	Outage(b domain.BrokerID, plan, cause string)
}

type noopObserver struct{}

func (noopObserver) Sample(domain.Sample)                                 {}
func (noopObserver) Skipped(domain.BrokerID, string, string)              {}
func (noopObserver) Tick(domain.BrokerID, string, bool, int64)            {}
func (noopObserver) StreamConnect(domain.BrokerID, string, domain.Status) {}
func (noopObserver) Outage(domain.BrokerID, string, string)               {}

// Spec is a validated run specification.
type Spec struct {
	RunID      string
	Seed       uint64
	Brokers    []domain.BrokerID
	Plans      []domain.ProbePlan
	Instrument domain.InstrumentRef
	// Stagger separates the brokers of one slot. Their order is reshuffled
	// (seeded) for every slot so that no broker is always probed first.
	Stagger time.Duration
	// AuthHaltAfter is the number of consecutive authentication failures
	// after which a broker is no longer probed.
	AuthHaltAfter int
	// BudgetUtilization is the fraction (0, 1] of every documented rate
	// budget that the client allows itself. A budget of N requests per W is
	// enforced as N per W/utilization, which leaves headroom for the
	// difference between when a request is sent and when the provider
	// counts it.
	BudgetUtilization float64
}

// RESTResult holds everything observed for one broker in one REST plan.
type RESTResult struct {
	Broker     domain.BrokerID
	Plan       domain.ProbePlan
	Endpoint   brokers.Endpoint
	Samples    []domain.Sample
	Coverage   domain.Coverage
	Halted     bool
	HaltReason string
}

// TickObs is one received tick.
type TickObs struct {
	Warmup           bool
	RecvNs           int64
	ObservedAtUnixNs int64
	SourceTsUnixNs   *int64
	Seq              *int64
}

// ConnectAttempt is one stream handshake.
type ConnectAttempt struct {
	StartNs, EndNs int64
	Status         domain.Status
	HTTPStatus     *int
}

// Outage causes.
const (
	CauseClosed  = "closed"
	CauseStalled = "stalled"
)

// Outage is one loss of the stream, from detection to the first tick after
// reconnecting.
type Outage struct {
	// DetectedNs is when the client noticed: the read failed or the stream
	// had been silent for StaleAfter.
	DetectedNs int64
	Cause      string
	// LastTickNs is when the last tick before the outage arrived; nil when
	// the connection never delivered one.
	LastTickNs *int64
	// Attempts counts the reconnect attempts made for this outage.
	Attempts int
	// RecoveredNs is when the first tick after reconnecting arrived. It stays
	// nil when the window ended first: recovery is then unknown.
	RecoveredNs *int64
}

// StreamResult holds everything observed for one broker in one stream plan.
type StreamResult struct {
	Broker     domain.BrokerID
	Plan       domain.ProbePlan
	Attempts   []ConnectAttempt
	Ticks      []TickObs
	Outages    []Outage
	Halted     bool
	HaltReason string
}

// GroupUsage reports how one rate group of one broker was used.
type GroupUsage struct {
	Broker domain.BrokerID
	Group  string
	Grants int64
	// Documented is the peak use of each documented budget; Enforced is the
	// peak use of the stricter budget the client applied to itself.
	Documented []ratelimit.BudgetStats
	Enforced   []ratelimit.BudgetStats
}

// Result is the raw outcome of a run.
type Result struct {
	RunID    string
	Epoch    time.Time
	Finished time.Time
	REST     []RESTResult
	Streams  []StreamResult
	Groups   []GroupUsage
	// Canceled is set when the run was stopped before all slots were due.
	Canceled bool
}

// Engine executes a Spec.
type Engine struct {
	Clock    clock.Clock
	Env      Environment
	Log      *slog.Logger
	Observer Observer
}

// brokerState is shared by all streams of one broker. A credential is per
// broker, so authentication failures in any stream count against all.
type brokerState struct {
	mu          sync.Mutex
	limit       int
	consecutive int
	halted      bool
	reason      string
}

func (s *brokerState) isHalted() (bool, string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.halted, s.reason
}

// record updates the consecutive-failure count and reports whether the broker
// has just been halted.
func (s *brokerState) record(st domain.Status) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !st.IsAuthFailure() {
		if st == domain.StatusOK {
			s.consecutive = 0
		}
		return false
	}
	s.consecutive++
	if !s.halted && s.consecutive >= s.limit {
		s.halted = true
		s.reason = "halted after " + strconv.Itoa(s.consecutive) + " consecutive " + string(st) + " responses"
		return true
	}
	return false
}

type groupKey struct {
	broker domain.BrokerID
	group  string
}

type run struct {
	e     *Engine
	spec  Spec
	epoch time.Time
	ctx   context.Context
	fail  context.CancelCauseFunc
	obs   Observer
	log   *slog.Logger
}

// Run executes the spec and blocks until every stream has finished. It
// returns an error only when the run had to be aborted (for example because
// the read-only guard refused a request); cancelling ctx is not an error and
// yields a partial Result with Canceled set.
func (e *Engine) Run(parent context.Context, spec Spec) (*Result, error) {
	ctx, fail := context.WithCancelCause(parent)
	defer fail(nil)
	r := &run{e: e, spec: spec, epoch: e.Clock.Now(), ctx: ctx, fail: fail, obs: e.Observer, log: e.Log}
	if r.obs == nil {
		r.obs = noopObserver{}
	}
	if r.log == nil {
		r.log = slog.New(slog.DiscardHandler)
	}
	if spec.AuthHaltAfter < 1 {
		return nil, domain.EF(domain.CodeInvalidInput, "auth_halt_after", "must be at least 1")
	}
	// Fail closed: a schedule that cannot fit the budgets is never started.
	if err := Preflight(spec); err != nil {
		return nil, err
	}

	res := &Result{RunID: spec.RunID, Epoch: r.epoch}
	limiters := map[groupKey]*ratelimit.Limiter{}
	var groupOrder []groupKey
	states := map[domain.BrokerID]*brokerState{}
	type job func()
	var jobs []job

	nREST, nStream := 0, 0
	for _, p := range spec.Plans {
		if p.Endpoint.IsStream() {
			nStream += len(spec.Brokers)
		} else {
			nREST += len(spec.Brokers)
		}
	}
	res.REST = make([]RESTResult, 0, nREST)
	res.Streams = make([]StreamResult, 0, nStream)

	for _, plan := range spec.Plans {
		for bi, b := range spec.Brokers {
			adapter, err := brokers.Get(b)
			if err != nil {
				return nil, err
			}
			profile := adapter.Profile()
			group, err := profile.GroupFor(plan.Endpoint)
			if err != nil {
				return nil, err
			}
			key := groupKey{b, group.Name}
			lim, ok := limiters[key]
			if !ok {
				// Documented budgets first, then the enforced ones; Stats
				// returns them in this order.
				budgets := append(documentedBudgets(group), enforcedBudgets(group, spec.BudgetUtilization)...)
				if lim, err = ratelimit.New(e.Clock, budgets...); err != nil {
					return nil, domain.E(domain.CodeInternal, "%v", err)
				}
				limiters[key] = lim
				groupOrder = append(groupOrder, key)
			}
			st, ok := states[b]
			if !ok {
				st = &brokerState{limit: spec.AuthHaltAfter}
				states[b] = st
			}

			if plan.Endpoint.IsStream() {
				src, err := e.Env.TickSource(b)
				if err != nil {
					return nil, err
				}
				res.Streams = append(res.Streams, StreamResult{Broker: b, Plan: plan})
				out := &res.Streams[len(res.Streams)-1]
				jobs = append(jobs, func() { r.runStream(plan, src, st, lim, out) })
				continue
			}

			ep, err := profile.Endpoint(plan.Endpoint)
			if err != nil {
				return nil, err
			}
			cred, err := e.Env.Credential(b)
			if err != nil {
				return nil, err
			}
			rt, err := e.Env.RoundTripper(b, plan.Connection)
			if err != nil {
				return nil, err
			}
			guard, err := probe.NewGuard(rt, e.Env.BaseURL(b), profile)
			if err != nil {
				return nil, err
			}
			prober := &probe.HTTP{
				Clock: e.Clock, Client: probe.NewClient(guard), Adapter: adapter, BaseURL: e.Env.BaseURL(b),
				Cred: cred, Inst: spec.Instrument, Epoch: r.epoch, RunID: spec.RunID,
			}
			res.REST = append(res.REST, RESTResult{Broker: b, Plan: plan, Endpoint: ep})
			out := &res.REST[len(res.REST)-1]
			jobs = append(jobs, func() { r.runREST(plan, bi, prober, st, lim, out) })
		}
	}

	// The result slices are fully allocated above, so the pointers handed to
	// the jobs stay valid; each job writes only its own element.
	for _, j := range jobs {
		e.Clock.Go(j)
	}
	e.Clock.Wait()
	res.Finished = e.Clock.Now()

	if cause := context.Cause(ctx); cause != nil && parent.Err() == nil {
		return nil, cause
	}
	res.Canceled = parent.Err() != nil
	for _, k := range groupOrder {
		lim := limiters[k]
		stats := lim.Stats()
		half := len(stats) / 2
		res.Groups = append(res.Groups, GroupUsage{
			Broker: k.broker, Group: k.group, Grants: lim.Total(), Documented: stats[:half], Enforced: stats[half:],
		})
	}
	return res, nil
}

// rank is the position (0-based) of broker index bi within slot k of a plan.
// The order is a permutation drawn from the seed, the plan and the slot only,
// so it is the same in every stream and in every rerun.
func rank(seed uint64, brokers int, planID string, k, bi int) int {
	if brokers <= 1 {
		return 0
	}
	h := fnv.New64a()
	_, _ = h.Write([]byte(planID))
	rng := rand.New(rand.NewPCG(seed, h.Sum64()^uint64(k)*0x9e3779b97f4a7c15))
	for pos, idx := range rng.Perm(brokers) {
		if idx == bi {
			return pos
		}
	}
	return 0
}

// slotOffset is when broker index bi is due in slot k of the plan, relative
// to the start of the run.
func slotOffset(spec Spec, plan domain.ProbePlan, k, bi int) time.Duration {
	return plan.Phase.D() + time.Duration(k)*plan.Rate.Interval() +
		time.Duration(rank(spec.Seed, len(spec.Brokers), plan.ID, k, bi))*spec.Stagger
}

func (r *run) slotTime(plan domain.ProbePlan, k, bi int) time.Time {
	return r.epoch.Add(slotOffset(r.spec, plan, k, bi))
}

func documentedBudgets(g brokers.RateGroup) []ratelimit.Budget {
	out := make([]ratelimit.Budget, len(g.Budgets))
	for i, b := range g.Budgets {
		out[i] = ratelimit.Budget{Max: b.MaxRequests, Window: b.Window.D()}
	}
	return out
}

// enforcedBudgets stretches every documented window by 1/utilization.
func enforcedBudgets(g brokers.RateGroup, utilization float64) []ratelimit.Budget {
	out := documentedBudgets(g)
	for i := range out {
		out[i].Window = time.Duration(math.Ceil(float64(out[i].Window) / utilization))
	}
	return out
}

// Preflight checks, without sending anything, that the schedule a spec asks
// for fits inside the enforced rate budgets of every broker. The limiter
// would hold back the excess anyway, but probes would then run late and the
// brokers would no longer be observed at the same moments; such a plan is
// rejected instead.
func Preflight(spec Spec) error {
	if !(spec.BudgetUtilization > 0 && spec.BudgetUtilization <= 1) {
		return domain.EF(domain.CodeInvalidInput, "budget_utilization", "must be in (0, 1]")
	}
	for bi, b := range spec.Brokers {
		adapter, err := brokers.Get(b)
		if err != nil {
			return err
		}
		profile := adapter.Profile()
		due := map[string][]time.Time{}
		groups := map[string]brokers.RateGroup{}
		var order []string
		for _, plan := range spec.Plans {
			if plan.Endpoint.IsStream() {
				continue // reconnects are reactive; the limiter alone bounds them
			}
			g, err := profile.GroupFor(plan.Endpoint)
			if err != nil {
				return err
			}
			if _, ok := groups[g.Name]; !ok {
				groups[g.Name] = g
				order = append(order, g.Name)
			}
			for k := range plan.Slots() {
				due[g.Name] = append(due[g.Name], time.Unix(0, 0).Add(slotOffset(spec, plan, k, bi)))
			}
		}
		for _, name := range order {
			times := due[name]
			sort.Slice(times, func(i, j int) bool { return times[i].Before(times[j]) })
			for i, eb := range enforcedBudgets(groups[name], spec.BudgetUtilization) {
				if n := ratelimit.MaxInWindow(times, eb.Window); n > eb.Max {
					doc := groups[name].Budgets[i]
					return domain.EF(domain.CodeRateBudgetExceeded, "plans",
						"%s: the schedule puts %d requests of rate group %q in a window of %s; "+
							"at most %d are allowed (documented budget %d per %s at utilization %.2f)",
						b, n, name, eb.Window, eb.Max, doc.MaxRequests, doc.Window.D(), spec.BudgetUtilization)
				}
			}
		}
	}
	return nil
}
