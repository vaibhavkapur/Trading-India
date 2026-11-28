// Package detrand is a deterministic byte stream for fixtures and demos.
//
// It is NOT a source of security entropy. The gateway only accepts it in
// fixture mode, where every credential is synthetic, so that demo output and
// reports are reproducible from a documented seed.
package detrand

import (
	"crypto/sha256"
	"encoding/binary"
	"sync"
)

// Reader yields SHA-256(seed || counter) blocks.
type Reader struct {
	mu   sync.Mutex
	seed []byte
	ctr  uint64
	buf  []byte
}

// New returns a stream for the seed.
func New(seed string) *Reader { return &Reader{seed: []byte(seed)} }

// Read implements io.Reader and never fails.
func (r *Reader) Read(p []byte) (int, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	n := 0
	for n < len(p) {
		if len(r.buf) == 0 {
			var c [8]byte
			binary.BigEndian.PutUint64(c[:], r.ctr)
			r.ctr++
			sum := sha256.Sum256(append(append([]byte{}, r.seed...), c[:]...))
			r.buf = sum[:]
		}
		k := copy(p[n:], r.buf)
		r.buf = r.buf[k:]
		n += k
	}
	return n, nil
}
