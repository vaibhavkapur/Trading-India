// Package secretscan is a small, dependency-free secret scanner for this
// repository. It looks for credential-shaped strings and for runtime files
// (vaults, keys, .env) that must never be committed.
//
// It is deliberately narrow: it knows the shapes this project handles. It
// complements, and does not replace, a general scanner such as gitleaks,
// which `make lint` also runs when it is installed.
package secretscan

import (
	"bufio"
	"bytes"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// Finding is one suspected secret. The matched text is never included in
// full.
type Finding struct {
	Path    string `json:"path"`
	Line    int    `json:"line"`
	Rule    string `json:"rule"`
	Preview string `json:"preview"`
}

// Stats says how much was looked at.
type Stats struct {
	Files int   `json:"files_scanned"`
	Bytes int64 `json:"bytes_scanned"`
	// Skipped lists the directories that were not scanned.
	Skipped []string `json:"skipped_directories"`
}

type rule struct {
	name string
	re   *regexp.Regexp
	// group is the capture group holding the secret value, 0 for the match.
	group int
}

var rules = []rule{
	{"jwt", regexp.MustCompile(`eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}`), 0},
	{"private-key-block", regexp.MustCompile(`-----BEGIN [A-Z ]*PRIVATE KEY-----`), 0},
	{"bearer-token", regexp.MustCompile(`(?i)\bbearer\s+([A-Za-z0-9\-._~+/=]{24,})`), 1},
	{"kite-authorization", regexp.MustCompile(`(?i)\btoken\s+([A-Za-z0-9]{8,}:[A-Za-z0-9]{16,})`), 1},
	{"fixture-runtime-token", regexp.MustCompile(`\bfx(?:tok|ext)-[0-9a-f]{40}\b|\bfxcode-[0-9a-f]{24}\b`), 0},
	{"aws-access-key", regexp.MustCompile(`\bAKIA[0-9A-Z]{16}\b`), 0},
	{"github-token", regexp.MustCompile(`\bgh[pousr]_[A-Za-z0-9]{36,}\b`), 0},
	{"secret-assignment", regexp.MustCompile(`(?i)(?:secret|passphrase|password|passwd|access[_-]?token|admin[_-]?token|api[_-]?key|private[_-]?key)["']?\s*[:=]\s*["']?([A-Za-z0-9+/=_\-]{20,})`), 1},
}

// allowed reports whether a matched value is an obvious placeholder. Every
// synthetic credential in this repository is written to satisfy it.
func allowed(v string) bool {
	l := strings.ToLower(v)
	for _, marker := range []string{"synthetic", "example", "placeholder", "redacted", "fxapp-"} {
		if strings.Contains(l, marker) {
			return true
		}
	}
	// A run of one repeated character is not a secret.
	return strings.Trim(v, v[:1]) == ""
}

// forbiddenName reports whether a file is runtime data that must not be in
// the repository at all.
func forbiddenName(name string) string {
	switch {
	case name == ".env":
		return "env-file"
	case strings.HasPrefix(name, "vault-") && strings.HasSuffix(name, ".json"):
		return "vault-file"
	case strings.HasSuffix(name, ".key"), strings.HasSuffix(name, ".pem"):
		return "key-file"
	}
	return ""
}

// SkipDirs are never scanned: version control internals, the local data
// directory (git-ignored, holds only encrypted secrets) and build output.
var SkipDirs = []string{".git", ".authgw", "bin", "node_modules"}

func preview(v string) string {
	if len(v) <= 6 {
		return "***"
	}
	return v[:4] + "***"
}

// Scan walks root and returns findings sorted by path and line.
func Scan(root string) ([]Finding, Stats, error) {
	var out []Finding
	var st Stats
	err := filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(root, p)
		if d.IsDir() {
			for _, s := range SkipDirs {
				if d.Name() == s && rel != "." {
					st.Skipped = append(st.Skipped, rel)
					return filepath.SkipDir
				}
			}
			return nil
		}
		if !d.Type().IsRegular() {
			return nil
		}
		if r := forbiddenName(d.Name()); r != "" {
			out = append(out, Finding{Path: rel, Line: 0, Rule: r, Preview: "runtime file inside the repository tree"})
		}
		data, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		st.Files++
		st.Bytes += int64(len(data))
		if bytes.IndexByte(data[:min(len(data), 8000)], 0) >= 0 {
			return nil // binary
		}
		sc := bufio.NewScanner(bytes.NewReader(data))
		sc.Buffer(make([]byte, 1<<20), 32<<20)
		for line := 1; sc.Scan(); line++ {
			text := sc.Text()
			for _, r := range rules {
				for _, m := range r.re.FindAllStringSubmatch(text, -1) {
					v := m[r.group]
					if v == "" || allowed(v) {
						continue
					}
					out = append(out, Finding{Path: rel, Line: line, Rule: r.name, Preview: preview(v)})
				}
			}
		}
		return sc.Err()
	})
	return out, st, err
}

// RequiredIgnores are the patterns .gitignore must carry so that runtime
// secrets cannot be committed by accident.
var RequiredIgnores = []string{".authgw/", ".env", "*.key", "*.pem", "vault-*.json"}

// MissingIgnores returns the required patterns absent from root/.gitignore.
func MissingIgnores(root string) ([]string, error) {
	data, err := os.ReadFile(filepath.Join(root, ".gitignore"))
	if err != nil {
		return RequiredIgnores, err
	}
	have := map[string]bool{}
	for _, l := range strings.Split(string(data), "\n") {
		have[strings.TrimSpace(l)] = true
	}
	var missing []string
	for _, p := range RequiredIgnores {
		if !have[p] {
			missing = append(missing, p)
		}
	}
	return missing, nil
}
