package service

import (
	"fmt"
	"io"
	"sort"
	"strings"
	"sync"
)

// Metrics is a small, dependency-free metrics registry that renders the
// Prometheus text format. Labels never carry account identifiers or payloads:
// only broker, mode, outcome and error-code style values.
type Metrics struct {
	mu       sync.Mutex
	counters map[string]float64
	hists    map[string]*histogram
}

var durationBuckets = []float64{0.0005, 0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10}

type histogram struct {
	counts []uint64
	sum    float64
	count  uint64
}

// NewMetrics returns an empty registry.
func NewMetrics() *Metrics {
	return &Metrics{counters: map[string]float64{}, hists: map[string]*histogram{}}
}

// series builds "name{k="v",...}" from alternating label keys and values.
func series(name string, labels []string) string {
	if len(labels) < 2 {
		return name
	}
	pairs := make([]string, 0, len(labels)/2)
	for i := 0; i+1 < len(labels); i += 2 {
		v := strings.NewReplacer(`\`, `\\`, `"`, `\"`, "\n", `\n`).Replace(labels[i+1])
		pairs = append(pairs, fmt.Sprintf(`%s="%s"`, labels[i], v))
	}
	sort.Strings(pairs)
	return name + "{" + strings.Join(pairs, ",") + "}"
}

// Inc adds one to a counter.
func (m *Metrics) Inc(name string, labels ...string) {
	if m == nil {
		return
	}
	m.mu.Lock()
	m.counters[series(name, labels)]++
	m.mu.Unlock()
}

// Observe records a duration in seconds.
func (m *Metrics) Observe(name string, seconds float64, labels ...string) {
	if m == nil {
		return
	}
	key := series(name, labels)
	m.mu.Lock()
	h := m.hists[key]
	if h == nil {
		h = &histogram{counts: make([]uint64, len(durationBuckets))}
		m.hists[key] = h
	}
	for i, b := range durationBuckets {
		if seconds <= b {
			h.counts[i]++
		}
	}
	h.sum += seconds
	h.count++
	m.mu.Unlock()
}

// Counter reads a counter, for tests and reports.
func (m *Metrics) Counter(name string, labels ...string) float64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.counters[series(name, labels)]
}

// Counters returns a copy of every counter.
func (m *Metrics) Counters() map[string]float64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := make(map[string]float64, len(m.counters))
	for k, v := range m.counters {
		out[k] = v
	}
	return out
}

// Gauge is a point-in-time value supplied at scrape time.
type Gauge struct {
	Name   string
	Value  float64
	Labels []string
}

func metricName(s string) string {
	if i := strings.IndexByte(s, '{'); i >= 0 {
		return s[:i]
	}
	return s
}

// WritePrometheus renders counters, histograms and the supplied gauges.
func (m *Metrics) WritePrometheus(w io.Writer, gauges []Gauge) {
	m.mu.Lock()
	defer m.mu.Unlock()

	keys := make([]string, 0, len(m.counters))
	for k := range m.counters {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	last := ""
	for _, k := range keys {
		if n := metricName(k); n != last {
			fmt.Fprintf(w, "# TYPE %s counter\n", n)
			last = n
		}
		fmt.Fprintf(w, "%s %g\n", k, m.counters[k])
	}

	hkeys := make([]string, 0, len(m.hists))
	for k := range m.hists {
		hkeys = append(hkeys, k)
	}
	sort.Strings(hkeys)
	last = ""
	for _, k := range hkeys {
		name := metricName(k)
		if name != last {
			fmt.Fprintf(w, "# TYPE %s histogram\n", name)
			last = name
		}
		labels := strings.TrimSuffix(strings.TrimPrefix(strings.TrimPrefix(k, name), "{"), "}")
		with := func(extra string) string {
			switch {
			case labels == "" && extra == "":
				return ""
			case labels == "":
				return "{" + extra + "}"
			case extra == "":
				return "{" + labels + "}"
			}
			return "{" + labels + "," + extra + "}"
		}
		h := m.hists[k]
		for i, b := range durationBuckets {
			fmt.Fprintf(w, "%s_bucket%s %d\n", name, with(fmt.Sprintf(`le="%g"`, b)), h.counts[i])
		}
		fmt.Fprintf(w, "%s_bucket%s %d\n", name, with(`le="+Inf"`), h.count)
		fmt.Fprintf(w, "%s_sum%s %g\n", name, with(""), h.sum)
		fmt.Fprintf(w, "%s_count%s %d\n", name, with(""), h.count)
	}

	sort.SliceStable(gauges, func(i, j int) bool { return gauges[i].Name < gauges[j].Name })
	last = ""
	for _, g := range gauges {
		if g.Name != last {
			fmt.Fprintf(w, "# TYPE %s gauge\n", g.Name)
			last = g.Name
		}
		fmt.Fprintf(w, "%s %g\n", series(g.Name, g.Labels), g.Value)
	}
}
