package bff

import (
	"os"
	"regexp"
	"sort"
	"strings"
	"testing"
)

// The published OpenAPI document and the route allowlist must describe the same surface.
func TestOpenAPIMatchesRouteTable(t *testing.T) {
	raw, err := os.ReadFile("../../contracts/openapi.yaml")
	if err != nil {
		t.Fatal(err)
	}
	var documented []string
	path := ""
	pathRx, methodRx := regexp.MustCompile(`^  (/api/v1/\S+):$`), regexp.MustCompile(`^    (get|post|delete):$`)
	for _, line := range strings.Split(string(raw), "\n") {
		if m := pathRx.FindStringSubmatch(line); m != nil {
			path = m[1]
		} else if m := methodRx.FindStringSubmatch(line); m != nil && path != "" {
			documented = append(documented, strings.ToUpper(m[1])+" "+path)
		}
	}
	implemented := []string{"POST /api/v1/session", "GET /api/v1/session", "DELETE /api/v1/session", "GET /api/v1/events"}
	for _, r := range routes {
		implemented = append(implemented, r.method+" "+r.pattern)
		if r.method != "GET" && !r.write {
			t.Errorf("%s %s is a mutation that does not require the CSRF token", r.method, r.pattern)
		}
		if strings.Contains(r.pattern, "live") || strings.Contains(r.pattern, "broker") {
			t.Errorf("route %s must not exist", r.pattern)
		}
	}
	sort.Strings(documented)
	sort.Strings(implemented)
	if strings.Join(documented, "\n") != strings.Join(implemented, "\n") {
		t.Fatalf("OpenAPI and the BFF route table differ.\n--- documented\n%s\n--- implemented\n%s", strings.Join(documented, "\n"), strings.Join(implemented, "\n"))
	}
}

func TestRateLimiterBucket(t *testing.T) {
	s := &Server{cfg: Config{RatePerSecond: 5}, buckets: map[string]*bucket{}}
	allowed := 0
	for i := 0; i < 50; i++ {
		if s.allow("k") {
			allowed++
		}
	}
	if allowed != 10 { // burst of 2x the per-second rate
		t.Fatalf("allowed %d", allowed)
	}
	if !s.allow("another-key") {
		t.Fatal("buckets are not per key")
	}
}
