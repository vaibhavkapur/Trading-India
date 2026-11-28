// Command secretscan is the offline secret scan of this repository. It needs
// no network and no third-party code, so it runs in CI as it runs locally.
//
// It fails when the tree contains a credential file, a well-known token
// format, a private key, a high-entropy value assigned to a secret-looking
// name, or an .env.example that holds anything but names.
//
// Usage: secretscan [DIR]
package main

import (
	"bufio"
	"bytes"
	"fmt"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// Finding is one problem at one place. The matched value is never printed.
type Finding struct {
	Path string
	Line int
	Rule string
}

func (f Finding) String() string {
	if f.Line == 0 {
		return fmt.Sprintf("%s: %s", f.Path, f.Rule)
	}
	return fmt.Sprintf("%s:%d: %s", f.Path, f.Line, f.Rule)
}

// skipDirs are generated or foreign trees.
var skipDirs = map[string]bool{".git": true, "bin": true, ".cache": true, "node_modules": true}

// allowedPrefixes mark values that are public by construction: the mock's
// credentials and references to environment variables.
var allowedPrefixes = []string{"fixture-", "BROKERBENCH_", "${", "$(", "os.Getenv", "getenv"}

// envExampleValues are the only non-empty values .env.example may hold.
var envExampleValues = map[string]string{"TRADING_MODE": "fixture"}

type pattern struct {
	rule string
	re   *regexp.Regexp
}

var patterns = []pattern{
	{"private key block", regexp.MustCompile(`-----BEGIN [A-Z ]*PRIVATE KEY-----`)},
	{"JSON web token", regexp.MustCompile(`eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}`)},
	{"AWS access key id", regexp.MustCompile(`\b(AKIA|ASIA)[0-9A-Z]{16}\b`)},
	{"GitHub token", regexp.MustCompile(`\bgh[pousr]_[A-Za-z0-9]{36,}\b`)},
	{"Slack token", regexp.MustCompile(`\bxox[abprs]-[A-Za-z0-9-]{10,}\b`)},
}

var (
	assignment = regexp.MustCompile(`(?i)[a-z0-9_.-]*(api[_-]?key|secret|token|passwd|password|authorization|access[_-]?key|totp|pin)[a-z0-9_.-]*["']?\s*[:=]+\s*["']?([A-Za-z0-9+/=_.:\-]{16,})`)
	bearer     = regexp.MustCompile(`(?i)\b(bearer|token)\s+([A-Za-z0-9+/=_.:\-]{24,})`)
	longValue  = regexp.MustCompile(`[A-Za-z0-9+/=_\-]{32,}`)
	envLine    = regexp.MustCompile(`^([A-Z][A-Z0-9_]*)=(.*)$`)
)

// entropy is the Shannon entropy of s in bits per character.
func entropy(s string) float64 {
	if s == "" {
		return 0
	}
	var counts [256]int
	for i := 0; i < len(s); i++ {
		counts[s[i]]++
	}
	var h float64
	for _, c := range counts {
		if c > 0 {
			p := float64(c) / float64(len(s))
			h -= p * math.Log2(p)
		}
	}
	return h
}

func classes(s string) (digits, lower, upper int) {
	for _, r := range s {
		switch {
		case r >= '0' && r <= '9':
			digits++
		case r >= 'a' && r <= 'z':
			lower++
		case r >= 'A' && r <= 'Z':
			upper++
		}
	}
	return
}

func allowed(v string) bool {
	for _, p := range allowedPrefixes {
		if strings.HasPrefix(v, p) {
			return true
		}
	}
	return false
}

// looksRandom reports whether v resembles generated key material rather
// than an identifier or a word.
func looksRandom(v string, minEntropy float64) bool {
	d, l, u := classes(v)
	return d >= 2 && l+u >= 4 && entropy(v) >= minEntropy
}

func scanLine(line string) []string {
	var rules []string
	for _, p := range patterns {
		if p.re.MatchString(line) {
			rules = append(rules, p.rule)
		}
	}
	for _, m := range assignment.FindAllStringSubmatch(line, -1) {
		if v := m[2]; !allowed(v) && looksRandom(v, 3.5) {
			rules = append(rules, "value assigned to a secret-looking name")
		}
	}
	for _, m := range bearer.FindAllStringSubmatch(line, -1) {
		if v := m[2]; !allowed(v) && looksRandom(v, 3.5) {
			rules = append(rules, "literal authorization value")
		}
	}
	for _, v := range longValue.FindAllString(line, -1) {
		d, l, u := classes(v)
		if !allowed(v) && d >= 3 && l >= 3 && u >= 3 && entropy(v) >= 4.5 {
			rules = append(rules, "high-entropy string")
		}
	}
	return rules
}

func forbiddenName(name string) string {
	lower := strings.ToLower(name)
	switch {
	case lower == ".env.example":
		return ""
	case lower == ".env" || strings.HasPrefix(lower, ".env."):
		return "environment file (only .env.example may be kept)"
	case strings.HasSuffix(lower, ".pem"), strings.HasSuffix(lower, ".key"), strings.HasSuffix(lower, ".p12"), strings.HasSuffix(lower, ".pfx"),
		strings.HasPrefix(lower, "id_rsa"), strings.HasPrefix(lower, "id_ed25519"):
		return "key material file"
	}
	return ""
}

func scanEnvExample(path string, raw []byte) []Finding {
	var out []Finding
	sc := bufio.NewScanner(bytes.NewReader(raw))
	for n := 1; sc.Scan(); n++ {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		m := envLine.FindStringSubmatch(line)
		if m == nil {
			out = append(out, Finding{path, n, ".env.example line is not NAME="})
			continue
		}
		if want, ok := envExampleValues[m[1]]; m[2] != "" && !(ok && m[2] == want) {
			out = append(out, Finding{path, n, ".env.example must hold names only"})
		}
	}
	return out
}

// Scan walks root and returns every finding, sorted.
func Scan(root string) ([]Finding, error) {
	var out []Finding
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(root, path)
		if d.IsDir() {
			if skipDirs[d.Name()] && rel != "." {
				return filepath.SkipDir
			}
			return nil
		}
		if !d.Type().IsRegular() {
			return nil
		}
		if rule := forbiddenName(d.Name()); rule != "" {
			out = append(out, Finding{rel, 0, rule})
			return nil
		}
		// go.sum holds module hashes, which are public and look random.
		if d.Name() == "go.sum" {
			return nil
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		if info.Size() > 8<<20 {
			return nil
		}
		raw, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		if bytes.IndexByte(raw[:min(len(raw), 8000)], 0) >= 0 {
			return nil // binary
		}
		if d.Name() == ".env.example" {
			out = append(out, scanEnvExample(rel, raw)...)
		}
		sc := bufio.NewScanner(bytes.NewReader(raw))
		sc.Buffer(make([]byte, 0, 64<<10), 8<<20)
		for n := 1; sc.Scan(); n++ {
			for _, rule := range scanLine(sc.Text()) {
				out = append(out, Finding{rel, n, rule})
			}
		}
		return sc.Err()
	})
	sort.Slice(out, func(i, j int) bool {
		if out[i].Path != out[j].Path {
			return out[i].Path < out[j].Path
		}
		return out[i].Line < out[j].Line
	})
	return out, err
}

func main() {
	root := "."
	if len(os.Args) > 1 {
		root = os.Args[1]
	}
	findings, err := Scan(root)
	if err != nil {
		fmt.Fprintln(os.Stderr, "secretscan:", err)
		os.Exit(2)
	}
	for _, f := range findings {
		fmt.Fprintln(os.Stderr, f)
	}
	if len(findings) > 0 {
		fmt.Fprintf(os.Stderr, "secretscan: %d finding(s)\n", len(findings))
		os.Exit(1)
	}
	fmt.Println("secretscan: no findings")
}
