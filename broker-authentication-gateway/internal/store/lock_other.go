//go:build !unix

package store

// lockDir is a no-op on platforms without flock. Running two gateway processes
// against one data directory is unsupported there; see docs/runbook.md.
func lockDir(string) (func(), error) { return func() {}, nil }
