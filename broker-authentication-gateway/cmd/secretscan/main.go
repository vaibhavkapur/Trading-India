// Command secretscan scans a directory tree for credential-shaped strings and
// runtime secret files. It exits 1 when it finds any.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/secretscan"
)

func main() {
	root := flag.String("root", ".", "directory to scan")
	asJSON := flag.Bool("json", false, "print findings as JSON")
	flag.Parse()

	findings, stats, err := secretscan.Scan(*root)
	if err != nil {
		fmt.Fprintln(os.Stderr, "secretscan:", err)
		os.Exit(2)
	}
	missing, err := secretscan.MissingIgnores(*root)
	if err != nil {
		fmt.Fprintln(os.Stderr, "secretscan: cannot read .gitignore:", err)
	}
	if *asJSON {
		enc := json.NewEncoder(os.Stdout)
		enc.SetIndent("", "  ")
		_ = enc.Encode(map[string]any{"findings": findings, "stats": stats, "missing_gitignore_patterns": missing})
	} else {
		for _, f := range findings {
			fmt.Printf("%s:%d: %s (%s)\n", f.Path, f.Line, f.Rule, f.Preview)
		}
		for _, m := range missing {
			fmt.Printf(".gitignore: missing pattern %s\n", m)
		}
		fmt.Printf("secretscan: %d files, %d bytes scanned, %d finding(s), %d missing ignore pattern(s)\n", stats.Files, stats.Bytes, len(findings), len(missing))
	}
	if len(findings) > 0 || len(missing) > 0 {
		os.Exit(1)
	}
}
