// platformctl is the flagship's offline tooling: contract validation,
// canonical hashing, component-lock generation/verification and the
// integration registry report.
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/registry"
)

func usage() {
	fmt.Fprintln(os.Stderr, `usage: platformctl <command>
  validate <schema_version> [file]   validate a document (stdin by default)
  versions                           list canonical schema versions
  hash [file]                        platform.canon/v1 hash of a JSON document
  lock generate|verify               write or check component-lock.json against the sibling checkout
  registry [--json]                  integration registry (status per component, with evidence)`)
	os.Exit(2)
}

func input(args []string) []byte {
	var r io.Reader = os.Stdin
	if len(args) > 0 && args[0] != "-" {
		f, err := os.Open(args[0])
		if err != nil {
			fail(err)
		}
		defer f.Close()
		r = f
	}
	b, err := io.ReadAll(r)
	if err != nil {
		fail(err)
	}
	return b
}

func fail(err error) {
	fmt.Fprintln(os.Stderr, err)
	os.Exit(1)
}

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	switch os.Args[1] {
	case "validate":
		if len(os.Args) < 3 {
			usage()
		}
		if err := contracts.ValidateAs(os.Args[2], input(os.Args[3:])); err != nil {
			fail(err)
		}
		fmt.Println("ok")
	case "versions":
		vs, err := contracts.Versions()
		if err != nil {
			fail(err)
		}
		for _, v := range vs {
			fmt.Println(v)
		}
	case "hash":
		h, err := canon.Hash(input(os.Args[2:]))
		if err != nil {
			fail(err)
		}
		fmt.Println(h)
	case "lock":
		if len(os.Args) < 3 {
			usage()
		}
		root, err := registry.Root()
		if err != nil {
			fail(err)
		}
		switch os.Args[2] {
		case "generate":
			if err := registry.GenerateLock(root); err != nil {
				fail(err)
			}
			fmt.Println("component-lock.json written")
		case "verify":
			if err := registry.VerifyLock(root); err != nil {
				fail(err)
			}
			fmt.Println("component-lock.json matches the sibling checkout")
		default:
			usage()
		}
	case "registry":
		root, err := registry.Root()
		if err != nil {
			fail(err)
		}
		rep, err := registry.Load(root)
		if err != nil {
			fail(err)
		}
		if len(os.Args) > 2 && os.Args[2] == "--json" {
			enc := json.NewEncoder(os.Stdout)
			enc.SetIndent("", " ")
			_ = enc.Encode(rep)
			return
		}
		fmt.Print(rep.Table())
	default:
		usage()
	}
}
