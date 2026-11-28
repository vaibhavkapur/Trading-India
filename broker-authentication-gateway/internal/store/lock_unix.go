//go:build unix

package store

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

// lockDir takes an exclusive advisory lock on the data directory so that two
// gateway processes cannot write the same state and vault.
func lockDir(dir string) (func(), error) {
	fh, err := os.OpenFile(filepath.Join(dir, "LOCK"), os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		return nil, contract.Wrap(contract.CodeInternal, err, "store: cannot open lock file")
	}
	if err := syscall.Flock(int(fh.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		fh.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, contract.Errorf(contract.CodeConflict, "store: data directory is in use by another gateway process")
		}
		return nil, contract.Wrap(contract.CodeInternal, err, "store: cannot lock data directory")
	}
	return func() {
		_ = syscall.Flock(int(fh.Fd()), syscall.LOCK_UN)
		_ = fh.Close()
	}, nil
}
