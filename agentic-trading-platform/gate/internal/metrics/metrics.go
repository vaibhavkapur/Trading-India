// Package metrics is a small Prometheus-text registry with no dependencies.
// Label values must come from fixed vocabularies (codes, stages, outcomes):
// never account identifiers, proposal IDs or payload content.
package metrics

import (
	"fmt"
	"io"
	"sort"
	"strings"
	"sync"
)

var defaultBuckets = []float64{0.0001, 0.00025, 0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5}

type histogram struct {
	buckets []float64
	counts  []uint64
	sum     float64
	count   uint64
}

// Registry holds counters, gauges and histograms.
type Registry struct {
	mu       sync.Mutex
	help     map[string]string
	kind     map[string]string
	counters map[string]map[string]float64
	gauges   map[string]map[string]float64
	hists    map[string]map[string]*histogram
}

// New returns an empty registry.
func New() *Registry {
	return &Registry{
		help:     map[string]string{},
		kind:     map[string]string{},
		counters: map[string]map[string]float64{},
		gauges:   map[string]map[string]float64{},
		hists:    map[string]map[string]*histogram{},
	}
}

// Describe registers help text so a metric is exported even before its first
// sample.
func (r *Registry) Describe(name, kind, help string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.help[name], r.kind[name] = help, kind
}

func labelString(pairs []string) string {
	if len(pairs) == 0 {
		return ""
	}
	parts := make([]string, 0, len(pairs)/2)
	for i := 0; i+1 < len(pairs); i += 2 {
		v := strings.NewReplacer(`\`, `\\`, `"`, `\"`, "\n", `\n`).Replace(pairs[i+1])
		parts = append(parts, fmt.Sprintf(`%s="%s"`, pairs[i], v))
	}
	return "{" + strings.Join(parts, ",") + "}"
}

// Inc adds 1 to a counter. Labels are name/value pairs.
func (r *Registry) Inc(name string, labels ...string) { r.Add(name, 1, labels...) }

// Add adds v to a counter.
func (r *Registry) Add(name string, v float64, labels ...string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.counters[name] == nil {
		r.counters[name] = map[string]float64{}
	}
	r.counters[name][labelString(labels)] += v
}

// Set sets a gauge.
func (r *Registry) Set(name string, v float64, labels ...string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.gauges[name] == nil {
		r.gauges[name] = map[string]float64{}
	}
	r.gauges[name][labelString(labels)] = v
}

// Observe records v in a histogram.
func (r *Registry) Observe(name string, v float64, labels ...string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.hists[name] == nil {
		r.hists[name] = map[string]*histogram{}
	}
	key := labelString(labels)
	h := r.hists[name][key]
	if h == nil {
		h = &histogram{buckets: defaultBuckets, counts: make([]uint64, len(defaultBuckets))}
		r.hists[name][key] = h
	}
	for i, b := range h.buckets {
		if v <= b {
			h.counts[i]++
		}
	}
	h.sum += v
	h.count++
}

// Counter returns a counter's current value, for tests and reports.
func (r *Registry) Counter(name string, labels ...string) float64 {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.counters[name][labelString(labels)]
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

func withLabel(labels, extra string) string {
	if labels == "" {
		return "{" + extra + "}"
	}
	return labels[:len(labels)-1] + "," + extra + "}"
}

// Write renders the registry in Prometheus text exposition format.
func (r *Registry) Write(w io.Writer) {
	r.mu.Lock()
	defer r.mu.Unlock()
	names := map[string]bool{}
	for n := range r.help {
		names[n] = true
	}
	for n := range r.counters {
		names[n] = true
	}
	for n := range r.gauges {
		names[n] = true
	}
	for n := range r.hists {
		names[n] = true
	}
	for _, name := range sortedKeys(names) {
		if help, ok := r.help[name]; ok {
			fmt.Fprintf(w, "# HELP %s %s\n# TYPE %s %s\n", name, help, name, r.kind[name])
		}
		for _, labels := range sortedKeys(r.counters[name]) {
			fmt.Fprintf(w, "%s%s %g\n", name, labels, r.counters[name][labels])
		}
		for _, labels := range sortedKeys(r.gauges[name]) {
			fmt.Fprintf(w, "%s%s %g\n", name, labels, r.gauges[name][labels])
		}
		for _, labels := range sortedKeys(r.hists[name]) {
			h := r.hists[name][labels]
			for i, b := range h.buckets {
				fmt.Fprintf(w, "%s_bucket%s %d\n", name, withLabel(labels, fmt.Sprintf(`le="%g"`, b)), h.counts[i])
			}
			fmt.Fprintf(w, "%s_bucket%s %d\n", name, withLabel(labels, `le="+Inf"`), h.count)
			fmt.Fprintf(w, "%s_sum%s %g\n%s_count%s %d\n", name, labels, h.sum, name, labels, h.count)
		}
	}
}
